"""
Story 15.F2.1 — DynamoDB Notifications payload shape contract-lock tests.

The PRD spec requires:
  friend_request_received payload: { from_user_id, from_first_name, request_id }
  friend_request_accepted  payload: { from_user_id, from_first_name, room_id }

These tests assert the exact JSON keys stored in the DynamoDB Notifications
table's `payload` attribute so that a future refactor cannot accidentally break
the downstream notifications_publisher Lambda, which reads from_first_name and
room_id from the payload dict.

Run:
    pytest infrastructure/src/functions/friends/tests/test_notifications_payload_contract.py -v
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import uuid
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Module import helper (same pattern as test_handler_unit.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)


def _import_handler():
    """Import the friends handler module fresh on every call."""
    spec = importlib.util.spec_from_file_location(
        "friends_handler_notif_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Test-scoped constants
# ---------------------------------------------------------------------------

_EDGE_SECRET = "test-edge-secret"
_USER_A = str(uuid.uuid4())
_USER_B = str(uuid.uuid4())

_ENV_DEFAULTS = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test-secret",
}


# ---------------------------------------------------------------------------
# Event builder
# ---------------------------------------------------------------------------


def _make_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    path_params: dict | None = None,
    user_sub: str = _USER_A,
    user_sex: str = "Male",
    edge_secret: str = _EDGE_SECRET,
) -> dict:
    event: dict = {
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": user_sub,
                        "custom:user_sex": user_sex,
                        "custom:profile_complete": "true",
                    }
                }
            },
        },
        "headers": {"x-knotify-edge-secret": edge_secret},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    if path_params is not None:
        event["pathParameters"] = path_params
    return event


# ---------------------------------------------------------------------------
# psycopg2 connection stubs
# ---------------------------------------------------------------------------


def _make_post_conn_with_request_row(req_id: str, first_name: str = "Alice"):
    """
    Build a psycopg2 connection stub suitable for POST /v1/friend-requests.

    The handler calls fetchone in this sequence inside the same rls_context
    (after story 15.F5.3 added the criteria query as the first DB check):
      0. _SELECT_CRITERIA_SQL        -- (False, [], None)  (filter disabled, passes)
      1. _SELECT_FRIENDSHIP_SQL      -- None  (not yet friends)
      2. _SELECT_REVERSE_PENDING     -- None  (no reverse pending)
      3. _INSERT_FRIEND_REQUEST_SQL  -- (req_id, USER_A, USER_B, 'pending', ts)
      4. _SELECT_USER_FIRST_NAME_SQL -- (first_name,)

    Using side_effect as a list lets each successive fetchone() call return
    the next value, preventing a single return_value from triggering the
    already-friends or reverse-pending checks (which would cause 409).
    """
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchall.return_value = []

    cur.fetchone.side_effect = [
        (False, [], None),                                          # (0) criteria: disabled
        None,                                                       # (1) already-friends: not found
        None,                                                       # (2) reverse-pending: not found
        (req_id, _USER_A, _USER_B, "pending", "2026-01-01T00:00:00Z"),  # (3) INSERT RETURNING
        (first_name,),                                              # (4) first_name lookup
    ]
    cur.description = [
        ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
    ]
    return conn, cur


def _make_accept_conn_with_request_row(req_id: str, first_name: str = "Bob"):
    """
    Build a psycopg2 connection stub suitable for POST /v1/friend-requests/:id/accept.

    The handler calls fetchone in this sequence:
      1. _SELECT_REQUEST_FOR_UPDATE_SQL -- (req_id, USER_A, USER_B, 'pending', ts)
      2. _SELECT_USER_IS_LIVE_SQL       -- (1,)  (sender is not soft-deleted)
      3. _SELECT_USER_FIRST_NAME_SQL    -- (first_name,)
    """
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchall.return_value = []

    cur.fetchone.side_effect = [
        (req_id, _USER_A, _USER_B, "pending", "2026-01-01T00:00:00Z"),  # SELECT FOR UPDATE
        (1,),                                                             # sender is live
        (first_name,),                                                    # first_name lookup
    ]
    cur.description = [
        ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
    ]
    return conn, cur


# ---------------------------------------------------------------------------
# Area L: Contract-lock tests — friend_request_received payload shape
# ---------------------------------------------------------------------------


class TestFriendRequestReceivedPayloadShape:
    """
    Contract-lock tests for the friend_request_received Notifications row.

    PRD 15.F2.1 required payload: { from_user_id, from_first_name, request_id }
    """

    def test_given_friend_request_sent_then_notifications_payload_contains_from_first_name(self):
        """
        POST /v1/friend-requests: the DynamoDB PutItem payload JSON must contain
        from_first_name set to the requester first name.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_post_conn_with_request_row(req_id, first_name="Alice")
        dynamo = MagicMock()
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_NOTIFICATIONS": "Notifications"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] in (200, 201), (
            f"Expected 201 from POST /v1/friend-requests, "
            f"got {response['statusCode']}: {response['body']}"
        )
        dynamo.put_item.assert_called_once()
        item = dynamo.put_item.call_args[1]["Item"]

        payload_raw = item.get("payload", {}).get("S", "")
        assert payload_raw, "DynamoDB PutItem Item.payload.S must be non-empty"

        payload = json.loads(payload_raw)
        assert "from_first_name" in payload, (
            f"friend_request_received payload must contain 'from_first_name'; "
            f"got keys: {sorted(payload.keys())!r}"
        )
        assert payload["from_first_name"] == "Alice", (
            f"from_first_name must equal the requester first name 'Alice'; "
            f"got {payload['from_first_name']!r}"
        )

    def test_given_friend_request_sent_then_notifications_payload_contains_request_id(self):
        """
        POST /v1/friend-requests: the DynamoDB PutItem payload JSON must contain
        request_id.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_post_conn_with_request_row(req_id, first_name="Alice")
        dynamo = MagicMock()
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_NOTIFICATIONS": "Notifications"}),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        payload_raw = item.get("payload", {}).get("S", "")
        payload = json.loads(payload_raw)
        assert "request_id" in payload, (
            f"friend_request_received payload must contain 'request_id'; "
            f"got keys: {sorted(payload.keys())!r}"
        )

    def test_given_friend_request_sent_then_notifications_payload_contains_from_user_id(self):
        """
        POST /v1/friend-requests: the DynamoDB PutItem payload JSON must contain
        from_user_id.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_post_conn_with_request_row(req_id, first_name="Alice")
        dynamo = MagicMock()
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_NOTIFICATIONS": "Notifications"}),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        payload_raw = item.get("payload", {}).get("S", "")
        payload = json.loads(payload_raw)
        assert "from_user_id" in payload, (
            f"friend_request_received payload must contain 'from_user_id'; "
            f"got keys: {sorted(payload.keys())!r}"
        )

    def test_given_friend_request_sent_then_notifications_row_type_is_friend_request_received(self):
        """
        POST /v1/friend-requests: DynamoDB PutItem must set type='friend_request_received'
        (contract-lock: type string must match what notifications_publisher routes to
        publishNotification).
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_post_conn_with_request_row(req_id)
        dynamo = MagicMock()
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_NOTIFICATIONS": "Notifications"}),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        assert item.get("type", {}).get("S") == "friend_request_received", (
            f"Notifications PutItem type must be 'friend_request_received'; "
            f"got {item.get('type')!r}"
        )

    def test_given_friend_request_sent_then_notifications_row_addressed_to_recipient(self):
        """
        POST /v1/friend-requests: the Notifications row user_id PK must be the
        RECIPIENT (toUserId), not the sender.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_post_conn_with_request_row(req_id)
        dynamo = MagicMock()
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_NOTIFICATIONS": "Notifications"}),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        assert item.get("user_id", {}).get("S") == _USER_B, (
            f"Notifications PutItem user_id must be recipient ({_USER_B!r}); "
            f"got {item.get('user_id')!r}"
        )


# ---------------------------------------------------------------------------
# Area L: Contract-lock tests — friend_request_accepted payload shape
# ---------------------------------------------------------------------------


class TestFriendRequestAcceptedPayloadShape:
    """
    Contract-lock tests for the friend_request_accepted Notifications row.

    PRD 15.F2.1 required payload: { from_user_id, from_first_name, room_id }
    """

    def test_given_friend_request_accepted_then_notifications_payload_contains_from_first_name(self):
        """
        POST /v1/friend-requests/:id/accept: the DynamoDB PutItem payload JSON must
        contain from_first_name set to the acceptor first name.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_accept_conn_with_request_row(req_id, first_name="Bob")
        dynamo = MagicMock()
        dynamo.update_item.return_value = {}  # friendship_active update
        dynamo.put_item.return_value = {}     # Notifications PutItem

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {
                **_ENV_DEFAULTS,
                "TABLE_CHAT_ROOMS": "ChatRooms",
                "TABLE_NOTIFICATIONS": "Notifications",
            }),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200, (
            f"Expected 200 from accept, got {response['statusCode']}: {response['body']}"
        )
        dynamo.put_item.assert_called_once()
        item = dynamo.put_item.call_args[1]["Item"]

        payload_raw = item.get("payload", {}).get("S", "")
        assert payload_raw, "DynamoDB PutItem Item.payload.S must be non-empty"

        payload = json.loads(payload_raw)
        assert "from_first_name" in payload, (
            f"friend_request_accepted payload must contain 'from_first_name'; "
            f"got keys: {sorted(payload.keys())!r}"
        )
        assert payload["from_first_name"] == "Bob", (
            f"from_first_name must equal the acceptor first name 'Bob'; "
            f"got {payload['from_first_name']!r}"
        )

    def test_given_friend_request_accepted_then_notifications_payload_contains_room_id(self):
        """
        POST /v1/friend-requests/:id/accept: the DynamoDB PutItem payload JSON must
        contain room_id (the chat room ID for this friendship pair).

        The room_id is derived using chat_room_id(from_user_id, to_user_id) —
        the same deterministic hash used by the phase-8 chat module.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_accept_conn_with_request_row(req_id, first_name="Bob")
        dynamo = MagicMock()
        dynamo.update_item.return_value = {}
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {
                **_ENV_DEFAULTS,
                "TABLE_CHAT_ROOMS": "ChatRooms",
                "TABLE_NOTIFICATIONS": "Notifications",
            }),
        ):
            mod.handler(event, None)

        dynamo.put_item.assert_called_once()
        item = dynamo.put_item.call_args[1]["Item"]

        payload_raw = item.get("payload", {}).get("S", "")
        payload = json.loads(payload_raw)
        assert "room_id" in payload, (
            f"friend_request_accepted payload must contain 'room_id'; "
            f"got keys: {sorted(payload.keys())!r}"
        )
        assert isinstance(payload["room_id"], str) and payload["room_id"], (
            f"room_id must be a non-empty string; got {payload['room_id']!r}"
        )

    def test_given_friend_request_accepted_then_notifications_payload_contains_from_user_id(self):
        """
        POST /v1/friend-requests/:id/accept: the DynamoDB PutItem payload JSON must
        contain from_user_id (the acceptor user ID).
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_accept_conn_with_request_row(req_id, first_name="Bob")
        dynamo = MagicMock()
        dynamo.update_item.return_value = {}
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {
                **_ENV_DEFAULTS,
                "TABLE_CHAT_ROOMS": "ChatRooms",
                "TABLE_NOTIFICATIONS": "Notifications",
            }),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        payload_raw = item.get("payload", {}).get("S", "")
        payload = json.loads(payload_raw)
        assert "from_user_id" in payload, (
            f"friend_request_accepted payload must contain 'from_user_id'; "
            f"got keys: {sorted(payload.keys())!r}"
        )

    def test_given_friend_request_accepted_then_notifications_row_type_is_friend_request_accepted(self):
        """
        POST /v1/friend-requests/:id/accept: DynamoDB PutItem must set
        type='friend_request_accepted' (contract-lock: must match what
        notifications_publisher routes to _publishFriendRequestUpdated).
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_accept_conn_with_request_row(req_id)
        dynamo = MagicMock()
        dynamo.update_item.return_value = {}
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {
                **_ENV_DEFAULTS,
                "TABLE_CHAT_ROOMS": "ChatRooms",
                "TABLE_NOTIFICATIONS": "Notifications",
            }),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        assert item.get("type", {}).get("S") == "friend_request_accepted", (
            f"Notifications PutItem type must be 'friend_request_accepted'; "
            f"got {item.get('type')!r}"
        )

    def test_given_friend_request_accepted_then_notifications_row_addressed_to_original_sender(self):
        """
        POST /v1/friend-requests/:id/accept: the Notifications row user_id PK must
        be the ORIGINAL SENDER (from_user_id = USER_A), not the acceptor (USER_B).
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_accept_conn_with_request_row(req_id)
        dynamo = MagicMock()
        dynamo.update_item.return_value = {}
        dynamo.put_item.return_value = {}

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {
                **_ENV_DEFAULTS,
                "TABLE_CHAT_ROOMS": "ChatRooms",
                "TABLE_NOTIFICATIONS": "Notifications",
            }),
        ):
            mod.handler(event, None)

        item = dynamo.put_item.call_args[1]["Item"]
        assert item.get("user_id", {}).get("S") == _USER_A, (
            f"Notifications PutItem user_id must be original sender ({_USER_A!r}); "
            f"got {item.get('user_id')!r}"
        )
