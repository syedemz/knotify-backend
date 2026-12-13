"""
Story 15.F2.2 — knotify-notifications Lambda unit tests.

Tests cover:
  - GET /v1/notifications?limit=N   : DynamoDB Query with ScanIndexForward=False,
                                      limit clamped to [1, 50], correct response shape.
  - POST /v1/notifications/mark-all-read : queries unread via UnreadIndex GSI,
                                           UpdateItem on each unread row,
                                           returns {marked: <count>}, idempotent.

External dependencies (boto3 DynamoDB client) are always mocked — no AWS credentials
required. Each test imports the handler module fresh to avoid module-level singleton
state leaking between tests.

Run:
    pytest infrastructure/src/functions/notifications/tests/test_handler_unit.py -v
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest

# ---------------------------------------------------------------------------
# Module import helper
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)


def _import_handler():
    """Import the notifications handler module fresh on every call."""
    spec = importlib.util.spec_from_file_location(
        "notifications_handler_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Event builders
# ---------------------------------------------------------------------------

_USER_ID = str(uuid.uuid4())
_ENV_DEFAULTS = {
    "TABLE_NOTIFICATIONS": "Notifications",
}


def _make_get_event(*, limit: str | None = None, user_sub: str = _USER_ID) -> dict:
    """Build an HTTP API GW v2 event for GET /v1/notifications."""
    event: dict = {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/notifications"},
            "authorizer": {
                "jwt": {"claims": {"sub": user_sub}},
            },
        },
    }
    if limit is not None:
        event["queryStringParameters"] = {"limit": limit}
    return event


def _make_mark_read_event(*, user_sub: str = _USER_ID) -> dict:
    """Build an HTTP API GW v2 event for POST /v1/notifications/mark-all-read."""
    return {
        "requestContext": {
            "http": {
                "method": "POST",
                "path": "/v1/notifications/mark-all-read",
            },
            "authorizer": {
                "jwt": {"claims": {"sub": user_sub}},
            },
        },
        "body": None,
    }


# ---------------------------------------------------------------------------
# DynamoDB stub helpers
# ---------------------------------------------------------------------------

_SK_PREFIX = "2026-01-01T00:00:00.000Z#"


def _make_notification_item(
    *,
    user_id: str = _USER_ID,
    index: int = 0,
    with_read_at: bool = False,
    notification_id: str | None = None,
) -> dict:
    """Build a DynamoDB item dict in the wire format returned by boto3."""
    n_id = notification_id or str(uuid.uuid4())
    sk = f"2026-01-01T00:{index:02d}:00.000Z#{n_id}"
    item: dict = {
        "user_id":                    {"S": user_id},
        "created_at_notification_id": {"S": sk},
        "notification_id":            {"S": n_id},
        "type":                       {"S": "friend_request_received"},
        "payload":                    {"S": json.dumps({"from_user_id": "u1"})},
    }
    if with_read_at:
        item["read_at"] = {"S": "2026-01-02T00:00:00.000000+00:00"}
    return item


def _dynamo_query_response(items: list[dict], last_key: dict | None = None) -> dict:
    """Wrap items in a boto3-style Query response dict."""
    resp: dict = {"Items": items, "Count": len(items)}
    if last_key is not None:
        resp["LastEvaluatedKey"] = last_key
    return resp


@pytest.fixture(autouse=True)
def _no_real_database():
    """Actor enrichment must never reach a real Postgres in unit tests."""
    import knotify_db

    with patch.object(knotify_db, "get_connection", side_effect=RuntimeError("no db in unit tests")):
        yield


def _make_stored_item(
    *,
    notification_id: str = "n-1",
    notif_type: str = "friend_request_received",
    sender_user_id: str | None = "sender-1",
    sender_name: str | None = "Emad",
    payload: dict | None = None,
) -> dict:
    """Build a Notifications row the way the friends Lambda stores it."""
    item = _make_notification_item(notification_id=notification_id)
    item["type"] = {"S": notif_type}
    item["payload"] = {
        "S": json.dumps(
            payload
            if payload is not None
            else {"request_id": "r1", "from_user_id": "sender-1", "from_first_name": "Emad"}
        )
    }
    if sender_user_id is not None:
        item["sender_user_id"] = {"S": sender_user_id}
    if sender_name is not None:
        item["sender_name"] = {"S": sender_name}
    return item


_DISPLAY_PHOTO = {"kind": "photo", "photo_id": "p1", "blurred": True, "urls": {"thumb": "t", "card": "c"}}


@pytest.fixture(autouse=True)
def resolver_calls():
    """Replace the visibility resolver; record how the handler called it.

    The decision itself is covered by the resolver's own tests
    (layers/observability/tests/test_photo_visibility.py); here only the call
    contract is asserted: one batch, tier per actor.
    """
    from knotify_obs import photo_visibility

    calls: list[dict] = []

    def fake(cur, owner_ids, viewer_id, tier, **_kwargs):
        calls.append({"owner_ids": list(owner_ids), "viewer_id": viewer_id, "tier": tier})
        return {oid: {"display_photo": dict(_DISPLAY_PHOTO)} for oid in owner_ids}

    with patch.object(photo_visibility, "resolve_display_photos", side_effect=fake):
        yield calls


def _conn_returning(rows: list[tuple], friend_ids: tuple = ()) -> MagicMock:
    """psycopg2-style connection mock: the users query yields `rows`, the
    friendships query yields `friend_ids`."""
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    last_sql: list[str] = [""]

    def execute(sql, *args, **kwargs):
        last_sql[0] = str(sql)

    cur.execute.side_effect = execute
    cur.fetchall.side_effect = lambda: (
        [(fid,) for fid in friend_ids] if "friendships" in last_sql[0] else rows
    )
    return conn


def _get_with(mod, items: list[dict], conn: MagicMock | Exception, *, sex: str = "Male"):
    dynamo = MagicMock()
    dynamo.query.return_value = _dynamo_query_response(items)
    event = _make_get_event()
    event["requestContext"]["authorizer"]["jwt"]["claims"]["custom:user_sex"] = sex
    with (
        patch.object(mod, "_get_dynamo", return_value=dynamo),
        patch.object(
            mod,
            "_get_conn",
            **({"side_effect": conn} if isinstance(conn, Exception) else {"return_value": conn}),
        ),
        patch.dict(os.environ, _ENV_DEFAULTS),
    ):
        return mod.handler(event, None)


class TestGetNotificationsActorEnrichment:
    """GET /v1/notifications adds actor_* and room_id fields per row."""

    def test_given_stored_sender_then_actor_fields_come_from_users_table(self):
        mod = _import_handler()
        conn = _conn_returning([("sender-1", "Emad Fresh")])

        response = _get_with(mod, [_make_stored_item()], conn)

        row = json.loads(response["body"])[0]
        assert row["actor_user_id"] == "sender-1"
        assert row["actor_first_name"] == "Emad Fresh"
        assert row["actor_display_photo"] == _DISPLAY_PHOTO
        assert "actor_photo_url" not in row
        assert row["room_id"] is None
        for legacy in ("notification_id", "type", "payload", "read_at", "created_at"):
            assert legacy in row

    def test_given_many_rows_then_actor_lookup_is_one_deduplicated_query(self):
        mod = _import_handler()
        conn = _conn_returning([("sender-1", "A"), ("sender-2", "B")])
        items = [
            _make_stored_item(notification_id="n1", sender_user_id="sender-1"),
            _make_stored_item(notification_id="n2", sender_user_id="sender-1"),
            _make_stored_item(notification_id="n3", sender_user_id="sender-2"),
        ]

        _get_with(mod, items, conn)

        cur = conn.cursor.return_value.__enter__.return_value
        selects = [c for c in cur.execute.call_args_list if "FROM users" in str(c.args[0])]
        assert not any("photo_url" in str(c.args[0]) for c in cur.execute.call_args_list)
        assert len(selects) == 1
        sql, params = selects[0].args
        assert "deleted_at IS NULL" in sql and "= ANY(%s::uuid[])" in sql
        assert sorted(params[0]) == ["sender-1", "sender-2"]

    def test_given_lookup_runs_then_rls_context_uses_caller_identity(self):
        mod = _import_handler()
        conn = _conn_returning([])

        _get_with(mod, [_make_stored_item()], conn, sex="Female")

        cur = conn.cursor.return_value.__enter__.return_value
        set_locals = [c.args for c in cur.execute.call_args_list if "SET LOCAL" in str(c.args[0])]
        assert any(a[1] == (_USER_ID,) for a in set_locals)
        assert any(a[1] == ("Female",) for a in set_locals)

    def test_given_actor_not_in_users_then_falls_back_to_stored_sender_name(self):
        mod = _import_handler()
        conn = _conn_returning([])

        response = _get_with(mod, [_make_stored_item(sender_name="Emad")], conn)

        row = json.loads(response["body"])[0]
        assert row["actor_first_name"] == "Emad"
        assert row["actor_display_photo"] == {"kind": "default"}

    def test_given_no_sender_attrs_then_falls_back_to_payload_fields(self):
        mod = _import_handler()
        conn = _conn_returning([])
        item = _make_stored_item(sender_user_id=None, sender_name=None)

        response = _get_with(mod, [item], conn)

        row = json.loads(response["body"])[0]
        assert row["actor_user_id"] == "sender-1"
        assert row["actor_first_name"] == "Emad"

    def test_given_payload_room_id_then_room_id_is_returned(self):
        mod = _import_handler()
        conn = _conn_returning([])
        item = _make_stored_item(payload={"from_user_id": "sender-1", "room_id": "room-9"})

        response = _get_with(mod, [item], conn)

        assert json.loads(response["body"])[0]["room_id"] == "room-9"

    def test_given_database_failure_then_rows_degrade_instead_of_500(self):
        mod = _import_handler()
        conn = MagicMock()
        conn.cursor.side_effect = RuntimeError("db down")

        response = _get_with(mod, [_make_stored_item()], conn)

        assert response["statusCode"] == 200
        row = json.loads(response["body"])[0]
        assert row["actor_first_name"] == "Emad"
        assert row["actor_display_photo"] == {"kind": "default"}

    def test_given_connection_cannot_be_opened_then_rows_degrade(self):
        mod = _import_handler()

        response = _get_with(mod, [_make_stored_item()], RuntimeError("cannot connect"))

        assert response["statusCode"] == 200

    def test_given_empty_table_then_database_is_not_touched(self):
        mod = _import_handler()
        conn = _conn_returning([])

        _get_with(mod, [], conn)

        conn.cursor.assert_not_called()


# ---------------------------------------------------------------------------
# Area A: GET /v1/notifications — DynamoDB Query behaviour
# ---------------------------------------------------------------------------


class TestGetNotificationsQuery:
    """Unit tests for the DynamoDB Query issued by GET /v1/notifications."""

    def test_given_get_request_then_query_uses_scan_index_forward_false(self):
        """
        GET /v1/notifications must issue a DynamoDB Query with
        ScanIndexForward=False so rows are returned newest-first.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_get_event(), None)

        assert response["statusCode"] == 200
        dynamo.query.assert_called_once()
        _, kwargs = dynamo.query.call_args
        assert kwargs.get("ScanIndexForward") is False, (
            "Query must use ScanIndexForward=False for newest-first ordering"
        )

    def test_given_get_request_then_query_uses_caller_user_id_as_partition_key(self):
        """
        GET /v1/notifications must Query with the caller's user_id (from JWT sub)
        as the partition key — never from the request body or query params.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(user_sub=_USER_ID), None)

        _, kwargs = dynamo.query.call_args
        # ExpressionAttributeValues must contain a value whose S equals the user_id
        expr_vals: dict = kwargs.get("ExpressionAttributeValues", {})
        user_id_values = [v.get("S") for v in expr_vals.values()]
        assert _USER_ID in user_id_values, (
            f"Query ExpressionAttributeValues must include the caller user_id {_USER_ID!r}; "
            f"got {user_id_values!r}"
        )

    def test_given_get_request_then_query_targets_notifications_table(self):
        """
        GET /v1/notifications must Query against the TABLE_NOTIFICATIONS env var value.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, {"TABLE_NOTIFICATIONS": "MyNotificationsTable"}),
        ):
            mod.handler(_make_get_event(), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("TableName") == "MyNotificationsTable"

    def test_given_no_limit_param_then_query_uses_default_10(self):
        """
        GET /v1/notifications with no ?limit= query param must default to Limit=10.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 10

    def test_given_limit_5_then_query_uses_limit_5(self):
        """
        GET /v1/notifications?limit=5 must pass Limit=5 to DynamoDB Query.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="5"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 5


# ---------------------------------------------------------------------------
# Area B: GET /v1/notifications — limit clamping
# ---------------------------------------------------------------------------


class TestGetNotificationsLimitClamping:
    """Unit tests for the [1, 50] limit clamping on GET /v1/notifications."""

    def test_given_limit_zero_then_clamped_to_1(self):
        """
        limit=0 must be clamped to 1 (lower bound).
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="0"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 1, (
            f"limit=0 must clamp to 1; DynamoDB Limit was {kwargs.get('Limit')!r}"
        )

    def test_given_limit_negative_then_clamped_to_1(self):
        """
        Negative limit must be clamped to 1 (lower bound).
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="-5"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 1

    def test_given_limit_100_then_clamped_to_50(self):
        """
        limit=100 must be clamped to 50 (upper bound).
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="100"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 50, (
            f"limit=100 must clamp to 50; DynamoDB Limit was {kwargs.get('Limit')!r}"
        )

    def test_given_limit_50_then_not_clamped(self):
        """
        limit=50 is exactly the upper bound — must not be clamped.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="50"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 50

    def test_given_limit_1_then_not_clamped(self):
        """
        limit=1 is exactly the lower bound — must not be clamped.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="1"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 1

    def test_given_non_integer_limit_then_default_used(self):
        """
        A non-integer limit string must fall back to the default of 10.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_get_event(limit="abc"), None)

        _, kwargs = dynamo.query.call_args
        assert kwargs.get("Limit") == 10


# ---------------------------------------------------------------------------
# Area C: GET /v1/notifications — response shape
# ---------------------------------------------------------------------------


class TestGetNotificationsResponseShape:
    """Unit tests for the JSON response shape of GET /v1/notifications."""

    def test_given_empty_table_then_returns_empty_list(self):
        """
        GET /v1/notifications with no rows must return 200 with an empty list body.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_get_event(), None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == [], f"Expected empty list, got {body!r}"

    def test_given_rows_then_response_contains_expected_fields(self):
        """
        Each notification in the response must contain the fields:
        notification_id, type, payload, read_at, created_at.
        """
        n_id = str(uuid.uuid4())
        item = _make_notification_item(notification_id=n_id, index=0)

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([item])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_get_event(), None)

        body = json.loads(response["body"])
        assert len(body) == 1
        notif = body[0]
        for field in ("notification_id", "type", "payload", "read_at", "created_at"):
            assert field in notif, (
                f"Response notification must contain '{field}'; got keys: {sorted(notif.keys())!r}"
            )

    def test_given_unread_row_then_read_at_is_null(self):
        """
        A notification without a read_at DynamoDB attribute must return read_at: null.
        """
        item = _make_notification_item(with_read_at=False)

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([item])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_get_event(), None)

        body = json.loads(response["body"])
        assert body[0]["read_at"] is None

    def test_given_read_row_then_read_at_is_populated(self):
        """
        A notification with a read_at DynamoDB attribute must return that value.
        """
        item = _make_notification_item(with_read_at=True)

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([item])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_get_event(), None)

        body = json.loads(response["body"])
        assert body[0]["read_at"] is not None


# ---------------------------------------------------------------------------
# Area D: POST /v1/notifications/mark-all-read — behaviour
# ---------------------------------------------------------------------------


class TestMarkAllRead:
    """Unit tests for POST /v1/notifications/mark-all-read."""

    def test_given_no_unread_rows_then_returns_marked_zero(self):
        """
        When there are no unread rows, mark-all-read must return {marked: 0}.
        """
        mod = _import_handler()
        dynamo = MagicMock()
        # UnreadIndex GSI query returns no items
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_mark_read_event(), None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"marked": 0}, f"Expected {{marked:0}}, got {body!r}"
        dynamo.update_item.assert_not_called()

    def test_given_three_unread_rows_then_update_item_called_three_times(self):
        """
        When there are 3 unread rows, UpdateItem must be called once per row.
        """
        items = [_make_notification_item(index=i) for i in range(3)]

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response(items)
        dynamo.update_item.return_value = {}

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_mark_read_event(), None)

        assert response["statusCode"] == 200
        assert dynamo.update_item.call_count == 3

    def test_given_three_unread_rows_then_returns_marked_three(self):
        """
        When there are 3 unread rows, mark-all-read must return {marked: 3}.
        """
        items = [_make_notification_item(index=i) for i in range(3)]

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response(items)
        dynamo.update_item.return_value = {}

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(_make_mark_read_event(), None)

        body = json.loads(response["body"])
        assert body == {"marked": 3}

    def test_given_unread_rows_then_update_item_sets_read_at(self):
        """
        Each UpdateItem call must write a read_at attribute (non-empty ISO string).
        """
        item = _make_notification_item(index=0)

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([item])
        dynamo.update_item.return_value = {}

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_mark_read_event(), None)

        _, kwargs = dynamo.update_item.call_args
        # ExpressionAttributeValues must include a read_at value
        expr_vals: dict = kwargs.get("ExpressionAttributeValues", {})
        read_at_values = [v.get("S") for v in expr_vals.values() if v.get("S")]
        assert any(read_at_values), (
            "UpdateItem ExpressionAttributeValues must contain a read_at string value"
        )

    def test_given_unread_rows_then_update_item_uses_caller_user_id_and_sk(self):
        """
        Each UpdateItem Key must use the row's user_id (PK) and
        created_at_notification_id (SK) — the table's primary key.
        """
        n_id = str(uuid.uuid4())
        item = _make_notification_item(index=0, notification_id=n_id)
        expected_sk = item["created_at_notification_id"]["S"]

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([item])
        dynamo.update_item.return_value = {}

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_mark_read_event(), None)

        _, kwargs = dynamo.update_item.call_args
        key: dict = kwargs.get("Key", {})
        assert key.get("user_id", {}).get("S") == _USER_ID, (
            f"UpdateItem Key.user_id must equal the caller user_id; got {key!r}"
        )
        assert key.get("created_at_notification_id", {}).get("S") == expected_sk, (
            f"UpdateItem Key.created_at_notification_id must match the row SK; got {key!r}"
        )

    def test_given_mark_all_read_then_query_uses_caller_user_id(self):
        """
        The UnreadIndex GSI Query for mark-all-read must use the caller's
        user_id from the JWT sub claim — never from the request body.
        """
        other_user = str(uuid.uuid4())

        mod = _import_handler()
        dynamo = MagicMock()
        dynamo.query.return_value = _dynamo_query_response([])

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(_make_mark_read_event(user_sub=_USER_ID), None)

        _, kwargs = dynamo.query.call_args
        expr_vals: dict = kwargs.get("ExpressionAttributeValues", {})
        user_id_values = [v.get("S") for v in expr_vals.values()]
        assert _USER_ID in user_id_values
        assert other_user not in user_id_values


# ---------------------------------------------------------------------------
# Area E: JWT extraction / routing safety
# ---------------------------------------------------------------------------


class TestJwtAndRouting:
    """Unit tests for JWT extraction and route dispatching."""

    def test_given_missing_jwt_claims_then_returns_401(self):
        """
        A request missing JWT claims entirely must return 401 unauthorized.
        """
        mod = _import_handler()
        dynamo = MagicMock()

        bad_event = {
            "requestContext": {
                "http": {"method": "GET", "path": "/v1/notifications"},
                # no authorizer key
            }
        }

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(bad_event, None)

        assert response["statusCode"] == 401

    def test_given_unknown_route_then_returns_404(self):
        """
        An unrecognised route must return 404 not_found.
        """
        mod = _import_handler()
        dynamo = MagicMock()

        event = {
            "requestContext": {
                "http": {"method": "DELETE", "path": "/v1/notifications/123"},
                "authorizer": {"jwt": {"claims": {"sub": _USER_ID}}},
            }
        }

        with (
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 404


class TestActorDisplayPhotoTier:
    """Tier is chosen per actor, server side, in one batch (story 16.F2.7)."""

    def test_given_friend_and_stranger_then_friend_tier_only_for_the_friend(self, resolver_calls):
        from knotify_obs.photo_visibility import Tier

        mod = _import_handler()
        conn = _conn_returning(
            [("sender-1", "A"), ("sender-2", "B")], friend_ids=("sender-1",)
        )
        items = [
            _make_stored_item(notification_id="n1", sender_user_id="sender-1"),
            _make_stored_item(notification_id="n2", sender_user_id="sender-2"),
        ]

        response = _get_with(mod, items, conn)

        assert response["statusCode"] == 200
        assert len(resolver_calls) == 1
        call = resolver_calls[0]
        assert call["viewer_id"] == _USER_ID
        assert call["tier"] == {"sender-1": Tier.FRIEND, "sender-2": Tier.PUBLIC}
        assert sorted(call["owner_ids"]) == ["sender-1", "sender-2"]

    def test_given_friendship_lookup_then_one_batch_query_over_all_actors(self):
        mod = _import_handler()
        conn = _conn_returning([("sender-1", "A"), ("sender-2", "B")])
        items = [
            _make_stored_item(notification_id="n1", sender_user_id="sender-1"),
            _make_stored_item(notification_id="n2", sender_user_id="sender-2"),
            _make_stored_item(notification_id="n3", sender_user_id="sender-2"),
        ]

        _get_with(mod, items, conn)

        cur = conn.cursor.return_value.__enter__.return_value
        friend_queries = [c for c in cur.execute.call_args_list if "friendships" in str(c.args[0])]
        assert len(friend_queries) == 1
        assert sorted(friend_queries[0].args[1]["actors"]) == ["sender-1", "sender-2"]
        assert friend_queries[0].args[1]["me"] == _USER_ID

    def test_given_response_then_no_raw_photo_fields(self):
        mod = _import_handler()
        conn = _conn_returning([("sender-1", "A")])

        response = _get_with(mod, [_make_stored_item()], conn)

        body = response["body"]
        for forbidden in ("photo_url", "ProfileImages", "MainProfilePic", "Selfie", "gallery"):
            assert forbidden not in body
