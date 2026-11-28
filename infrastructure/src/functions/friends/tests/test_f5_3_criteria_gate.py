"""
Unit tests for story 15.F5.3 — POST /v1/friend-requests inbound-profession
filter defense-in-depth.

Acceptance criteria (all four integration-test scenarios as unit tests):
  F5.3-1  Sender's profession IN recipient's inbound list → 201 (normal create).
  F5.3-2  Sender's profession NOT in recipient's inbound list → 403 criteria_not_met.
  F5.3-3  Recipient has inbound_profession_filter_enabled = FALSE → any profession
           passes (201), regardless of inbound_profession_filter_values.
  F5.3-4  Recipient has enabled=TRUE but empty inbound_profession_filter_values
           → 403 criteria_not_met (all professions blocked — defensive edge case).

Check-ladder order validated by an additional test:
  F5.3-5  User is blocked AND fails criteria → 403 "blocked" wins (not "criteria_not_met"),
           confirming the block check runs before the profession filter.

The check introduced by this story sits BETWEEN the block check (F4.2) and the
existing already-friends / reverse-pending / insert steps.

The DB query added for this story is:
  SELECT inbound_profession_filter_enabled,
         inbound_profession_filter_values,
         professional_category
  FROM users AS recipient
  JOIN users AS sender ON TRUE
  WHERE recipient.user_id = %s::uuid
    AND sender.user_id    = %s::uuid

(Both rows in one round-trip; parameters are (recipient_id, sender_id).)

Run:
    pytest infrastructure/src/functions/friends/tests/test_f5_3_criteria_gate.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from unittest.mock import MagicMock, call, patch

import pytest

# ---------------------------------------------------------------------------
# Module import helper (same pattern as test_f4_2_block_gate.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)


def _import_handler():
    """Import the friends handler module with a unique name to avoid caching."""
    spec = importlib.util.spec_from_file_location(
        "friends_handler_f5_3_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_EDGE_SECRET = "test-edge-secret-f5-3"
_SENDER_ID = str(uuid.uuid4())
_RECIPIENT_ID = str(uuid.uuid4())

_ENV_DEFAULTS = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test-secret",
}

_DOCTOR_PROFESSION = "Medicine — Doctor (MBBS / MD / MS / DM)"
_ENGINEER_PROFESSION = "Engineering — Software / IT"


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


def _make_conn_with_criteria_row(
    filter_enabled: bool,
    filter_values: list,
    sender_profession: str,
    new_req_id: str | None = None,
):
    """
    Build a mock psycopg2 connection whose cursor.fetchone() side_effect
    is pre-wired for the full _handle_post_friend_requests sequence when
    is_blocked() returns False:

      Call 1 (criteria query):   (filter_enabled, filter_values_arr, sender_profession)
      Call 2 (already_friends):  None                   → not yet friends
      Call 3 (reverse_pending):  None                   → no reverse pending
      Call 4 (INSERT RETURNING): new request row        → success (skipped on 403)
      Call 5 (first_name):       ("TestUser",)          → success (skipped on 403)

    For the 403-path tests calls 4 and 5 are never reached; side_effect
    StopIteration is harmless in those cases.
    """
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur

    _new_req_id = new_req_id or str(uuid.uuid4())

    cur.fetchone.side_effect = [
        # Call 1: criteria query row (filter_enabled, filter_values, sender_profession)
        (filter_enabled, filter_values, sender_profession),
        # Call 2: already_friends → None
        None,
        # Call 3: reverse_pending → None
        None,
        # Call 4: INSERT RETURNING
        (_new_req_id, _SENDER_ID, _RECIPIENT_ID, "pending", "2026-01-01"),
        # Call 5: first_name lookup
        ("TestSender",),
    ]
    cur.description = [
        ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
    ]
    return conn, cur


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestF53CriteriaGate:
    """
    POST /v1/friend-requests inbound-profession filter gate — story 15.F5.3.

    The criteria check sits after the block check and before the
    already_friends / reverse_pending checks.
    """

    def test_f5_3_1_sender_profession_in_list_returns_201(self):
        """
        F5.3-1: Sender's profession is in the recipient's inbound allowlist
        and enabled=TRUE → 201 (normal create).
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=True,
            filter_values=[_DOCTOR_PROFESSION],
            sender_profession=_DOCTOR_PROFESSION,
        )
        event = _make_post_friend_request_event()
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
            f"F5.3-1: Expected 201 when sender profession matches; "
            f"got {response['statusCode']}; body={response['body']!r}"
        )

    def test_f5_3_2_sender_profession_not_in_list_returns_403_criteria_not_met(self):
        """
        F5.3-2: Sender's profession is NOT in the recipient's inbound allowlist
        and enabled=TRUE → 403 {"code": "criteria_not_met", "message": ""}.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=True,
            filter_values=[_DOCTOR_PROFESSION],
            sender_profession=_ENGINEER_PROFESSION,
        )
        event = _make_post_friend_request_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403, (
            f"F5.3-2: Expected 403 when profession not in list; "
            f"got {response['statusCode']}; body={response['body']!r}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "criteria_not_met", (
            f"F5.3-2: Expected code='criteria_not_met'; got {body!r}"
        )
        assert body.get("message") == "", (
            f"F5.3-2: Expected message='' (opaque); got {body!r}"
        )

    def test_f5_3_2_no_insert_when_criteria_not_met(self):
        """
        When criteria_not_met, the handler must NOT issue any INSERT into
        friend_requests.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=True,
            filter_values=[_DOCTOR_PROFESSION],
            sender_profession=_ENGINEER_PROFESSION,
        )
        event = _make_post_friend_request_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "INSERT INTO friend_requests" not in all_sql, (
            "No INSERT must be issued when criteria_not_met"
        )

    def test_f5_3_3_filter_disabled_any_profession_returns_201(self):
        """
        F5.3-3: Recipient has inbound_profession_filter_enabled = FALSE.
        Any profession must pass regardless of inbound_profession_filter_values.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=False,
            filter_values=[_DOCTOR_PROFESSION],  # non-empty but disabled
            sender_profession=_ENGINEER_PROFESSION,
        )
        event = _make_post_friend_request_event()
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
            f"F5.3-3: Expected 201 when filter disabled; "
            f"got {response['statusCode']}; body={response['body']!r}"
        )

    def test_f5_3_4_filter_enabled_empty_values_returns_403(self):
        """
        F5.3-4: Recipient has enabled=TRUE and inbound_profession_filter_values=[].
        Any sender profession must return 403 criteria_not_met (all professions blocked).
        This is the defensive edge case — the PATCH endpoint allows enabled=true with
        empty values; the backend must block all senders in that configuration.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=True,
            filter_values=[],  # empty list
            sender_profession=_DOCTOR_PROFESSION,
        )
        event = _make_post_friend_request_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403, (
            f"F5.3-4: Expected 403 when filter enabled but list is empty; "
            f"got {response['statusCode']}; body={response['body']!r}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "criteria_not_met", (
            f"F5.3-4: Expected code='criteria_not_met' with empty list; got {body!r}"
        )

    def test_f5_3_5_blocked_takes_priority_over_criteria(self):
        """
        F5.3-5: Check-ladder order — if a user is blocked, 403 'blocked' must
        be returned BEFORE the criteria check runs. This confirms the block
        check still executes first in the ladder.
        """
        mod = _import_handler()
        # Provide a conn with a criteria row in case the handler queries it,
        # but is_blocked=True should mean we never reach that query.
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=True,
            filter_values=[_DOCTOR_PROFESSION],
            sender_profession=_ENGINEER_PROFESSION,  # would fail criteria
        )
        event = _make_post_friend_request_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403, (
            f"F5.3-5: Expected 403; got {response['statusCode']}; body={response['body']!r}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "blocked", (
            f"F5.3-5: Expected code='blocked' (not 'criteria_not_met'); got {body!r}"
        )

    def test_f5_3_2_response_body_uses_code_not_error_key(self):
        """
        The 403 criteria_not_met response body must use 'code' (consistent with
        the 'blocked' response from F4.2) and must NOT contain an 'error' key.
        """
        mod = _import_handler()
        conn, cur = _make_conn_with_criteria_row(
            filter_enabled=True,
            filter_values=[_DOCTOR_PROFESSION],
            sender_profession=_ENGINEER_PROFESSION,
        )
        event = _make_post_friend_request_event()

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert "error" not in body, (
            f"Response body must NOT contain 'error' key; got {body!r}"
        )
        assert "code" in body, (
            f"Response body must contain 'code' key; got {body!r}"
        )
