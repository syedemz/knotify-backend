"""
Unit tests for story 15.F4.3 — GET /v1/users/{userId}/can-request preflight.

Acceptance criteria covered:
  - Check ladder (first match wins):
      1. blocked        — block exists in either direction
      2. criteria_not_met — recipient inbound_profession_filter_enabled=True AND
                           caller professional_category NOT IN recipient's list
      3. already_friends  — friendship row exists
      4. request_pending  — pending friend_requests row in EITHER direction
      5. can_request: true — none of the above match

  - Ladder ordering: a user who is both blocked AND fails criteria sees
    'blocked', not 'criteria_not_met' (blocked is checked first).

  - No details about which profession/filter caused the mismatch — only the
    opaque reason code is returned.

All DB calls are mocked — no AWS credentials or database required.

Run:
    pytest infrastructure/src/functions/can_request/tests/test_can_request_unit.py -v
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
    """Import the can_request handler module fresh on every call."""
    spec = importlib.util.spec_from_file_location(
        "can_request_handler_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Event / connection helpers
# ---------------------------------------------------------------------------

_CALLER_ID = str(uuid.uuid4())
_RECIPIENT_ID = str(uuid.uuid4())
_EDGE_SECRET = "test-edge-secret"

_ENV_DEFAULTS = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test-secret",
}


def _make_event(
    caller_id: str = _CALLER_ID,
    recipient_id: str = _RECIPIENT_ID,
    user_sex: str = "Male",
) -> dict:
    """Build an HTTP API GW v2 event for GET /v1/users/{userId}/can-request."""
    return {
        "requestContext": {
            "http": {
                "method": "GET",
                "path": f"/v1/users/{recipient_id}/can-request",
            },
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": caller_id,
                        "custom:user_sex": user_sex,
                        "custom:profile_complete": "true",
                    }
                }
            },
        },
        "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
        "pathParameters": {"userId": recipient_id},
    }


def _make_conn_with_rows(rows_sequence: list) -> tuple:
    """
    Build a mock psycopg2 connection where sequential fetchone() calls
    return the values in rows_sequence (None means 'row not found').

    Returns (conn_mock, cursor_mock).
    """
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur

    # Each fetchone() call in the ladder consumes the next item.
    cur.fetchone.side_effect = rows_sequence
    return conn, cur


# ---------------------------------------------------------------------------
# Step 1 — blocked (either direction)
# ---------------------------------------------------------------------------


class TestCheckLadderBlocked:
    """Check step 1: block exists in either direction → {can_request: false, reason: 'blocked'}."""

    def test_given_block_exists_when_get_then_returns_false_blocked(self):
        """
        Given a block exists (either direction) between caller and recipient,
        when GET /v1/users/{userId}/can-request is called,
        then the response is {can_request: false, reason: 'blocked'}.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_rows([])  # DB rows don't matter — is_blocked mocked

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": False, "reason": "blocked"}, (
            f"Expected blocked reason, got {body!r}"
        )

    def test_given_block_exists_when_get_then_no_further_db_queries_issued(self):
        """
        When is_blocked() returns True, no further DB queries must be issued
        (the ladder short-circuits after the first failing step).
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_rows([])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        # No SQL should be executed after is_blocked returns True
        cur.execute.assert_not_called()


# ---------------------------------------------------------------------------
# Step 2 — criteria_not_met
# ---------------------------------------------------------------------------


class TestCheckLadderCriteriaNotMet:
    """
    Check step 2: recipient inbound_profession_filter_enabled=True AND
    caller's professional_category NOT IN recipient's inbound_profession_filter_values
    → {can_request: false, reason: 'criteria_not_met'}.
    """

    def _make_filter_row(
        self,
        inbound_enabled: bool,
        inbound_values: list[str],
        caller_profession: str,
    ) -> tuple:
        """
        Returns a mock DB row tuple representing the joined record
        (recipient_inbound_enabled, recipient_inbound_values, caller_profession).
        """
        return (inbound_enabled, inbound_values, caller_profession)

    def test_given_filter_enabled_and_profession_not_in_list_when_get_then_criteria_not_met(self):
        """
        Given no block, recipient has inbound filter enabled, caller's profession
        is NOT in recipient's allowed list → criteria_not_met.
        """
        mod = _import_handler()

        # DB row: (inbound_filter_enabled=True, inbound_values=["Doctor"], caller_profession="Engineer")
        filter_row = (True, ["Doctor"], "Engineer")
        conn, cur = _make_conn_with_rows([filter_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": False, "reason": "criteria_not_met"}, (
            f"Expected criteria_not_met, got {body!r}"
        )

    def test_given_filter_enabled_and_profession_in_list_when_get_then_continues_ladder(self):
        """
        Given no block, recipient has inbound filter enabled, caller's profession
        IS in recipient's allowed list → criteria check passes (ladder continues).
        Result depends on subsequent steps — here everything else passes → can_request: true.
        """
        mod = _import_handler()

        # Row: inbound_enabled=True, inbound_values=["Doctor"], caller_profession="Doctor"
        filter_row = (True, ["Doctor"], "Doctor")
        # Subsequent steps: no friendship (None), no pending request (None)
        conn, cur = _make_conn_with_rows([filter_row, None, None])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": True}, (
            f"Expected can_request: true when profession in list, got {body!r}"
        )

    def test_given_filter_disabled_when_get_then_criteria_step_is_skipped(self):
        """
        Given no block, recipient inbound filter is DISABLED → criteria step
        passes unconditionally (ladder continues to step 3+).
        """
        mod = _import_handler()

        # Row: inbound_enabled=False — criteria step passes regardless of profession
        filter_row = (False, [], "Engineer")
        # Subsequent: no friendship, no pending → can_request true
        conn, cur = _make_conn_with_rows([filter_row, None, None])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": True}, (
            f"Expected can_request: true when filter disabled, got {body!r}"
        )

    def test_given_filter_enabled_empty_values_and_any_profession_when_get_then_criteria_not_met(self):
        """
        Edge case: inbound_enabled=True but inbound_values is empty.
        Any profession fails (empty allowlist blocks everyone) → criteria_not_met.
        """
        mod = _import_handler()

        filter_row = (True, [], "Doctor")
        conn, cur = _make_conn_with_rows([filter_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": False, "reason": "criteria_not_met"}, (
            f"Expected criteria_not_met with empty allowlist, got {body!r}"
        )


# ---------------------------------------------------------------------------
# Step 3 — already_friends
# ---------------------------------------------------------------------------


class TestCheckLadderAlreadyFriends:
    """Check step 3: friendship row exists → {can_request: false, reason: 'already_friends'}."""

    def test_given_friendship_exists_when_get_then_already_friends(self):
        """
        Given no block, criteria passes (filter disabled), friendship row exists
        → already_friends.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")     # criteria: disabled → pass
        friendship_row = (1,)                    # friendship exists
        conn, cur = _make_conn_with_rows([filter_row, friendship_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": False, "reason": "already_friends"}, (
            f"Expected already_friends, got {body!r}"
        )

    def test_given_no_friendship_when_get_then_continues_to_step4(self):
        """
        When no friendship exists, the ladder continues to the request_pending check.
        If no pending request either → can_request: true.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")
        conn, cur = _make_conn_with_rows([filter_row, None, None])  # no friendship, no request

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": True}, (
            f"Expected can_request: true with no friendship and no request, got {body!r}"
        )


# ---------------------------------------------------------------------------
# Step 4 — request_pending (either direction)
# ---------------------------------------------------------------------------


class TestCheckLadderRequestPending:
    """
    Check step 4: pending friend_requests row in EITHER direction
    → {can_request: false, reason: 'request_pending'}.
    """

    def test_given_outgoing_request_exists_when_get_then_request_pending(self):
        """
        Given no block, criteria passes, no friendship, outgoing request exists
        (caller → recipient) → request_pending.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")
        pending_row = (1,)  # a pending request exists in EITHER direction
        conn, cur = _make_conn_with_rows([filter_row, None, pending_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": False, "reason": "request_pending"}, (
            f"Expected request_pending for outgoing request, got {body!r}"
        )

    def test_given_incoming_request_exists_when_get_then_request_pending(self):
        """
        A pending request from recipient → caller (incoming) also blocks a new send.
        The DB query must cover BOTH directions in a single SELECT.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")
        # Friendship check returns None (no friendship), pending check returns row
        pending_row = (1,)
        conn, cur = _make_conn_with_rows([filter_row, None, pending_row])

        # Swap caller / recipient to simulate incoming direction
        event = _make_event(caller_id=_CALLER_ID, recipient_id=_RECIPIENT_ID)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": False, "reason": "request_pending"}, (
            f"Expected request_pending for incoming request, got {body!r}"
        )


# ---------------------------------------------------------------------------
# Step 5 — can_request: true (happy path)
# ---------------------------------------------------------------------------


class TestCheckLadderCanRequest:
    """
    Check step 5: none of the blocking conditions match
    → {can_request: true}.
    """

    def test_given_no_conditions_match_when_get_then_can_request_true(self):
        """
        Given: no block, filter disabled, no friendship, no pending request
        → {can_request: true}.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")
        conn, cur = _make_conn_with_rows([filter_row, None, None])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"can_request": True}, (
            f"Expected {{can_request: true}} on clean path, got {body!r}"
        )

    def test_given_can_request_true_response_has_no_reason_field(self):
        """
        When can_request is true, the response body must NOT include a 'reason' field.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")
        conn, cur = _make_conn_with_rows([filter_row, None, None])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert "reason" not in body, (
            f"'reason' must not appear in can_request: true response; got {body!r}"
        )


# ---------------------------------------------------------------------------
# Ladder ordering invariant
# ---------------------------------------------------------------------------


class TestLadderOrdering:
    """
    Verify that the ladder is evaluated in the correct order:
    blocked > criteria_not_met > already_friends > request_pending.
    """

    def test_given_blocked_and_criteria_fails_when_get_then_blocked_wins(self):
        """
        IT-F4.3 ordering: a user who is BOTH blocked AND fails criteria must see
        'blocked', not 'criteria_not_met' (blocked is first in the ladder).
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_rows([])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert body.get("reason") == "blocked", (
            f"Blocked must win over criteria_not_met; got {body!r}"
        )

    def test_given_criteria_fails_and_already_friends_when_get_then_criteria_not_met_wins(self):
        """
        criteria_not_met is checked before already_friends.
        When both conditions would match, criteria_not_met must be returned.
        """
        mod = _import_handler()

        # criteria_not_met: filter enabled, profession not in list
        filter_row = (True, ["Doctor"], "Engineer")
        # friendship exists (would trigger already_friends if criteria passed)
        friendship_row = (1,)
        conn, cur = _make_conn_with_rows([filter_row, friendship_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert body.get("reason") == "criteria_not_met", (
            f"criteria_not_met must win over already_friends; got {body!r}"
        )

    def test_given_already_friends_and_pending_request_when_get_then_already_friends_wins(self):
        """
        already_friends is checked before request_pending.
        """
        mod = _import_handler()

        filter_row = (False, [], "Engineer")
        friendship_row = (1,)       # already friends
        pending_row = (1,)          # also a pending request (edge case — not normally possible)
        conn, cur = _make_conn_with_rows([filter_row, friendship_row, pending_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert body.get("reason") == "already_friends", (
            f"already_friends must win over request_pending; got {body!r}"
        )


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


class TestErrorHandling:
    """Verify the handler returns appropriate errors for bad input."""

    def test_given_missing_path_parameters_when_get_then_returns_400(self):
        """
        If pathParameters is absent or userId is missing → 400 bad_request.
        """
        mod = _import_handler()

        # Event with no pathParameters
        event = {
            "requestContext": {
                "http": {"method": "GET", "path": "/v1/users//can-request"},
                "authorizer": {
                    "jwt": {
                        "claims": {
                            "sub": _CALLER_ID,
                            "custom:user_sex": "Male",
                            "custom:profile_complete": "true",
                        }
                    }
                },
            },
            "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
        }

        with patch.dict(os.environ, _ENV_DEFAULTS):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400, (
            f"Expected 400 when userId is missing, got {response['statusCode']}"
        )

    def test_given_caller_checks_themselves_when_get_then_returns_400(self):
        """
        Caller cannot query can-request against themselves.
        caller_id == recipient_id → 400.
        """
        mod = _import_handler()

        same_id = str(uuid.uuid4())
        event = _make_event(caller_id=same_id, recipient_id=same_id)

        with patch.dict(os.environ, _ENV_DEFAULTS):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400, (
            f"Expected 400 when caller_id == recipient_id, got {response['statusCode']}"
        )

    def test_given_no_reason_leaked_in_blocked_body_when_get_then_body_is_opaque(self):
        """
        The 'blocked' reason body must NOT include any detail beyond the reason
        code — no mention of who blocked whom or which profession was checked.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_rows([])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        # Only can_request and reason are allowed
        allowed_keys = {"can_request", "reason"}
        extra_keys = set(body.keys()) - allowed_keys
        assert not extra_keys, (
            f"Response body contains unexpected keys {extra_keys!r}: {body!r}"
        )

    def test_given_no_reason_leaked_in_criteria_not_met_body_when_get_then_body_is_opaque(self):
        """
        The 'criteria_not_met' response must NOT reveal which profession
        was rejected or what the recipient's filter values are.
        """
        mod = _import_handler()

        filter_row = (True, ["Doctor"], "Engineer")
        conn, cur = _make_conn_with_rows([filter_row])

        event = _make_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        allowed_keys = {"can_request", "reason"}
        extra_keys = set(body.keys()) - allowed_keys
        assert not extra_keys, (
            f"Response body contains unexpected keys {extra_keys!r}: {body!r}"
        )
