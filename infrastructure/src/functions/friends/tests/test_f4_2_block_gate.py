"""
Unit tests for story 15.F4.2 — POST /v1/friend-requests block gate.

Acceptance criteria:
  - If blocks(blocker=recipient, blocked=sender) exists → 403 {"code": "blocked", "message": ""}
  - If blocks(blocker=sender, blocked=recipient) exists → 403 {"code": "blocked", "message": ""}
  - Non-blocked → 201 (normal create)

The error body is deliberately opaque — empty message string, only the code field.

Run:
    pytest infrastructure/src/functions/friends/tests/test_f4_2_block_gate.py -v
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
import uuid
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Module import helper
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)


def _import_handler():
    """Import the friends handler module fresh on every call."""
    spec = importlib.util.spec_from_file_location(
        "friends_handler_f4_2_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Event builder
# ---------------------------------------------------------------------------

_EDGE_SECRET = "test-edge-secret"
_SENDER_ID = str(uuid.uuid4())
_RECIPIENT_ID = str(uuid.uuid4())

_ENV_DEFAULTS = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test-secret",
}


def _make_post_friend_request_event(
    sender: str = _SENDER_ID,
    recipient: str = _RECIPIENT_ID,
    user_sex: str = "Male",
) -> dict:
    return {
        "requestContext": {
            "http": {"method": "POST", "path": "/v1/friend-requests"},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": sender,
                        "custom:user_sex": user_sex,
                        "custom:profile_complete": "true",
                    }
                }
            },
        },
        "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
        "body": json.dumps({"toUserId": recipient}),
    }


def _make_conn(fetchone_return=None):
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchone.return_value = fetchone_return
    cur.fetchall.return_value = []
    cur.description = []
    return conn, cur


# ---------------------------------------------------------------------------
# Tests for story 15.F4.2
# ---------------------------------------------------------------------------


class TestF42BlockGate:
    """
    POST /v1/friend-requests block gate — story 15.F4.2.

    Both directions of a block must result in HTTP 403 with
    {"code": "blocked", "message": ""}.  The opaque body is intentional —
    no identity leak about which direction caused the block.
    """

    def test_given_recipient_blocked_sender_when_post_then_returns_403_code_blocked(self):
        """
        IT-F4.2-1: blocks(blocker=recipient, blocked=sender) exists.
        Sender's POST must return 403 {"code": "blocked", "message": ""}.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_post_friend_request_event(
            sender=_SENDER_ID, recipient=_RECIPIENT_ID
        )

        # is_blocked checks BOTH directions in one call and returns True when
        # any block exists (including recipient→sender).
        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403, (
            f"Expected 403 when blocked, got {response['statusCode']}; "
            f"body={response['body']!r}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "blocked", (
            f"Expected body.code == 'blocked', got {body!r}"
        )
        assert body.get("message") == "", (
            f"Expected body.message == '' (opaque, no identity leak), got {body!r}"
        )

    def test_given_sender_blocked_recipient_when_post_then_returns_403_code_blocked(self):
        """
        IT-F4.2-2: blocks(blocker=sender, blocked=recipient) exists.
        Sender's POST must still return 403 {"code": "blocked", "message": ""}.

        is_blocked() already checks both directions in one SELECT; the same
        return value covers this direction too.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_post_friend_request_event(
            sender=_SENDER_ID, recipient=_RECIPIENT_ID
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body.get("code") == "blocked"
        assert body.get("message") == ""

    def test_given_blocked_pair_when_post_then_no_insert_executed(self):
        """
        When is_blocked() returns True, the handler must NOT issue any INSERT
        into friend_requests — the check must short-circuit before the INSERT.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_post_friend_request_event(
            sender=_SENDER_ID, recipient=_RECIPIENT_ID
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "INSERT INTO friend_requests" not in all_sql, (
            "No INSERT must be issued when is_blocked() returns True"
        )

    def test_given_non_blocked_pair_when_post_then_returns_201(self):
        """
        IT-F4.2-3: No block in either direction — normal create must return 201.

        After story 15.F5.3, the handler calls fetchone 5 times sequentially:
          (0) criteria query    → (False, [], None) — filter disabled, passes through
          (1) already_friends check → None (not friends)
          (2) reverse_pending check → None (no reverse)
          (3) INSERT RETURNING → new row
          (4) first_name lookup → ("TestUser",)
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        new_req_id = str(uuid.uuid4())
        cur.fetchone.side_effect = [
            (False, [], None),                                 # (0) criteria: disabled
            None,                                              # (1) already_friends: not found
            None,                                              # (2) reverse_pending: not found
            (new_req_id, _SENDER_ID, _RECIPIENT_ID, "pending", "2026-01-01"),  # (3) INSERT RETURNING
            ("TestUser",),                                     # (4) first_name lookup
        ]
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_post_friend_request_event(
            sender=_SENDER_ID, recipient=_RECIPIENT_ID
        )

        dynamo_mock = MagicMock()
        dynamo_mock.put_item.return_value = {}

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.object(mod, "_get_dynamo", return_value=dynamo_mock),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 201, (
            f"Expected 201 when not blocked, got {response['statusCode']}; "
            f"body={response['body']!r}"
        )

    def test_given_blocked_pair_response_body_has_no_error_key(self):
        """
        The 403 response body must use 'code' (not 'error') to avoid leaking
        the old blocked sentinel shape to the frontend.

        Story 15.F4.2 deliberately changes the shape from the old phase-6
        409 {"error":"blocked"} to 403 {"code":"blocked","message":""}.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_post_friend_request_event(
            sender=_SENDER_ID, recipient=_RECIPIENT_ID
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert "error" not in body, (
            f"Response body must NOT contain 'error' key (old shape); got {body!r}"
        )
        assert "code" in body, (
            f"Response body must contain 'code' key (new shape); got {body!r}"
        )
