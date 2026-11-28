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
