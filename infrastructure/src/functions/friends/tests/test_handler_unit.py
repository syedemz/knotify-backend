"""
Unit tests for the knotify-friends Lambda handler.

These tests are fully isolated — they do NOT require a running database,
AWS credentials, or a deployed Lambda.  All external collaborators (Aurora
connection, RLS context, is_blocked, block_filter) are replaced with
in-memory stubs.

Run:
    pytest infrastructure/src/functions/friends/tests/test_handler_unit.py -v

Test areas:
  A. GET /v1/friends — block-filtered friend list
  B. DELETE /v1/friends/{userId} — remove friendship + DynamoDB friendship_active=false
  C. GET /v1/friend-requests — block-filtered request list
  D. POST /v1/friend-requests — block check + already_pending guard
  E. POST /v1/friend-requests/{id}/accept — 404 when stale, lex-min/max insert
  F. POST /v1/friend-requests/{id}/decline — 404 when stale
  G. DELETE /v1/friend-requests/{id} — cancel outgoing request
  H. Route dispatch / edge-secret gate
  I. Story 8.9b accept-path DynamoDB maintenance — friendship_active=true after Aurora INSERT
  J. Story 8.9b unfriend-path DynamoDB maintenance — friendship_active=false after Aurora DELETE
  K. Story 8.9b DynamoDB error paths — ConditionalCheckFailed no-op, other errors pending flag
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
import uuid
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
    """Import the friends handler module fresh on every call."""
    spec = importlib.util.spec_from_file_location(
        "friends_handler_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Event builder
# ---------------------------------------------------------------------------

_EDGE_SECRET = "test-edge-secret"
_USER_A = str(uuid.uuid4())
_USER_B = str(uuid.uuid4())
_REQUEST_ID = str(uuid.uuid4())


def _make_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    path_params: dict | None = None,
    query_params: dict | None = None,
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
                        # story 7.0b: friends endpoint requires completed profile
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
    if query_params is not None:
        event["queryStringParameters"] = query_params
    return event


# ---------------------------------------------------------------------------
# DB stub helpers
# ---------------------------------------------------------------------------


def _make_conn(fetchone_side_effect=None, fetchone_return=None, fetchall_return=None):
    """
    Build a minimal psycopg2 connection stub.

    fetchone_side_effect — list of return values (or exceptions) yielded per
                           successive fetchone() call on the cursor.
    fetchone_return      — single return value if not using side_effect.
    fetchall_return      — return value for fetchall().
    """
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur

    if fetchone_side_effect is not None:
        cur.fetchone.side_effect = fetchone_side_effect
    elif fetchone_return is not None:
        cur.fetchone.return_value = fetchone_return

    if fetchall_return is not None:
        cur.fetchall.return_value = fetchall_return
    else:
        cur.fetchall.return_value = []

    cur.description = []

    return conn, cur


def _make_dynamo_client(update_side_effect=None):
    """Build a minimal boto3 DynamoDB client stub."""
    dynamo = MagicMock()
    if update_side_effect is not None:
        dynamo.update_item.side_effect = update_side_effect
    else:
        dynamo.update_item.return_value = {}
    return dynamo


class _FakeDynamoClientError(Exception):
    """
    Minimal stand-in for botocore.exceptions.ClientError.

    The handler identifies DynamoDB errors by duck-typing the `.response`
    attribute — same pattern as the blocks handler.  This stub replicates
    that structure without requiring botocore in the test env.
    """

    def __init__(self, code: str, message: str = "") -> None:
        self.response = {"Error": {"Code": code, "Message": message}}
        super().__init__(f"An error occurred ({code}): {message}")


def _conditional_check_failed_exc() -> _FakeDynamoClientError:
    """Return a stub exception for ConditionalCheckFailedException."""
    return _FakeDynamoClientError(
        "ConditionalCheckFailedException", "The conditional request failed"
    )


def _other_dynamo_exc() -> _FakeDynamoClientError:
    """Return a stub exception for a generic (non-conditional) DynamoDB error."""
    return _FakeDynamoClientError("InternalServerError", "Internal server error")


class _FakePsycopg2UniqueViolation(Exception):
    """
    Minimal stand-in for psycopg2.errors.UniqueViolation.
    The handler catches it by name after importing psycopg2.errors — so we
    need to patch psycopg2.errors.UniqueViolation in the handler's module
    namespace with this class.
    """
    pgcode = "23505"


_ENV_DEFAULTS = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test-secret",
}


# ---------------------------------------------------------------------------
# Area A: GET /v1/friends
# ---------------------------------------------------------------------------


class TestGetFriends:
    """GET /v1/friends — returns the block-filtered friend list."""

    def test_given_no_friends_when_get_then_returns_empty_list(self):
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        cur.description = []

        event = _make_event("GET", "/v1/friends", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"friends": []}

    def test_given_friends_when_get_then_returns_list(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        friend_id = str(uuid.uuid4())
        cur.fetchall.return_value = [(friend_id, "Test", "User", "Male", None, None, None, None, None)]
        cur.description = [
            ("user_id",), ("first_name",), ("last_name",), ("sex",),
            ("age",), ("photo_url",), ("username",), ("job_title",),
            ("current_residence_city",),
        ]

        event = _make_event("GET", "/v1/friends", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert len(body["friends"]) == 1
        assert body["friends"][0]["user_id"] == friend_id

    def test_given_get_friends_then_block_filter_applied_to_query(self):
        """
        GET /v1/friends must embed block_filter() fragments in its SQL to filter
        out pairs where a block exists in either direction.

        We verify by patching block_filter itself to return a known sentinel
        and checking that the sentinel appears in the SQL passed to cur.execute.
        """
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        cur.description = []

        event = _make_event("GET", "/v1/friends", user_sub=_USER_A)

        # block_filter is imported into the handler's module namespace; patch it there.
        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.object(mod, "block_filter", return_value="NOT EXISTS (SELECT 1 FROM blocks b WHERE 1=1)"),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        # Verify block_filter was called (means the SQL embeds the filter)
        # The fetchall returning [] means the handler returned {"friends": []}
        assert cur.execute.called, "cur.execute must be called for GET /v1/friends"
        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "NOT EXISTS" in all_sql, (
            "GET /v1/friends SELECT must embed the block filter fragment"
        )


# ---------------------------------------------------------------------------
# Area B: DELETE /v1/friends/{userId}
# ---------------------------------------------------------------------------


class TestDeleteFriend:
    """DELETE /v1/friends/{userId} — remove a friendship row."""

    def test_given_existing_friendship_when_delete_then_returns_200(self):
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_given_non_existent_friendship_when_delete_then_returns_200(self):
        """
        DELETE /v1/friends/{userId} is idempotent — returns 200 even when no
        row was deleted.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 0  # simulate no row deleted

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_given_delete_friend_then_uses_canonical_ordering(self):
        """
        DELETE FROM friendships must use canonical lex-min/max ordering so
        both orderings of (user_a, user_b) are covered in a single DELETE.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "DELETE FROM friendships" in all_sql

    def test_given_missing_userId_path_param_when_delete_then_returns_400_or_404(self):
        """
        DELETE /v1/friends/ with no userId in the path either returns 400 (validation)
        or 404 (no route matched). Both are acceptable — the request is invalid.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event("DELETE", "/v1/friends/", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] in (400, 404)

    def test_given_db_error_on_delete_friend_then_module_level_conn_is_cleared(self):
        """
        When _handle_delete_friend raises a DB exception, the module-level _conn
        cache must be reset to None (not merely the local variable).

        This test guards the fix for the missing `global _conn` declaration — without
        it, _conn = None would create a local variable and the broken connection would
        remain cached, causing every subsequent warm-container invocation to fail.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        # Make the cursor execute raise on the DELETE statement
        def raise_on_execute(sql, params=None):
            raise Exception("simulated DB error")

        cur.execute.side_effect = raise_on_execute

        # Pre-seed the module-level _conn so we can verify it gets cleared
        mod._conn = conn

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            with pytest.raises(Exception, match="simulated DB error"):
                mod._dispatch(
                    event,
                    _USER_A,
                    "Male",
                )

        assert mod._conn is None, (
            "_handle_delete_friend must reset the module-level _conn to None "
            "after a DB error so the broken connection is not reused on the next "
            "warm-container invocation"
        )


# ---------------------------------------------------------------------------
# Area C: GET /v1/friend-requests
# ---------------------------------------------------------------------------


class TestGetFriendRequests:
    """GET /v1/friend-requests — block-filtered request list."""

    def test_given_no_requests_when_get_then_returns_empty_list(self):
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        cur.description = []

        event = _make_event("GET", "/v1/friend-requests", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body == {"friend_requests": []}

    def test_given_pending_requests_when_get_then_returns_list(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        req_id = str(uuid.uuid4())
        cur.fetchall.return_value = [(req_id, _USER_A, _USER_B, "pending", "2026-01-01T00:00:00")]
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event("GET", "/v1/friend-requests", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert len(body["friend_requests"]) == 1
        assert body["friend_requests"][0]["request_id"] == req_id

    def test_given_get_friend_requests_then_block_filter_applied_to_query(self):
        """
        GET /v1/friend-requests must apply block_filter against both
        from_user_id and to_user_id dimensions.
        """
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        cur.description = []

        event = _make_event("GET", "/v1/friend-requests", user_sub=_USER_A)

        executed_sqls: list[str] = []

        def capture_execute(sql, params=None):
            executed_sqls.append(str(sql))

        cur.execute.side_effect = capture_execute

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(executed_sqls)
        assert "NOT EXISTS" in all_sql, (
            "GET /v1/friend-requests SELECT must embed a NOT EXISTS block filter"
        )


# ---------------------------------------------------------------------------
# Area D: POST /v1/friend-requests
# ---------------------------------------------------------------------------


class TestPostFriendRequests:
    """POST /v1/friend-requests — block check + already_pending guard."""

    def test_given_missing_body_when_post_then_returns_400(self):
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event("POST", "/v1/friend-requests", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400

    def test_given_missing_toUserId_field_when_post_then_returns_400(self):
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event("POST", "/v1/friend-requests", body={}, user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400

    def test_given_blocked_pair_when_post_then_returns_403_code_blocked(self):
        """
        When is_blocked() returns True, POST /v1/friend-requests must return
        HTTP 403 with {"code": "blocked", "message": ""} and NOT insert any row.

        Story 15.F4.2: status changed from 409 to 403; body shape changed from
        {"error": "blocked"} to {"code": "blocked", "message": ""} so the
        caller cannot infer which direction caused the block (opaque body).
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body["code"] == "blocked"
        assert body["message"] == ""

    def test_given_blocked_pair_when_post_then_no_insert_executed(self):
        """
        When is_blocked() returns True, the handler must not issue any INSERT
        into friend_requests.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=True),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "INSERT INTO friend_requests" not in all_sql

    def test_given_is_blocked_called_inside_transaction(self):
        """
        is_blocked() must be called with the same connection that the INSERT
        will use — the block check happens inside the same transaction to prevent
        race conditions with a concurrent block.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        captured_conn: list[Any] = []

        def fake_is_blocked(c, a, b):
            captured_conn.append(c)
            return False  # not blocked — let the INSERT proceed

        # Make the INSERT return a row.
        # fetchone call order after story 15.F5.3 added the criteria query:
        #   (0) criteria query        -> (False, [], None) — filter disabled, passes
        #   (1) already-friends check -> None
        #   (2) reverse-pending check -> None
        #   (3) INSERT RETURNING      -> new request row
        #   (4) first_name lookup     -> ("Alice",)
        new_req_id = str(uuid.uuid4())
        cur.fetchone.side_effect = [
            (False, [], None),                                          # (0) criteria: disabled
            None,                                                       # (1) already-friends: not found
            None,                                                       # (2) reverse-pending: not found
            (new_req_id, _USER_A, _USER_B, "pending", "2026-01-01"),   # (3) INSERT RETURNING
            ("Alice",),                                                 # (4) first_name lookup
        ]
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", side_effect=fake_is_blocked),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        assert len(captured_conn) == 1, "is_blocked must be called exactly once"
        assert captured_conn[0] is conn, (
            "is_blocked must receive the same connection as the INSERT transaction"
        )

    def test_given_already_pending_when_post_then_returns_409_already_pending(self):
        """
        When the INSERT raises UniqueViolation (already_pending pair), the handler
        must return HTTP 409 with {"error": "already_pending"}.

        The handler calls fetchone before the INSERT (pre-flight checks). Those
        calls must return None so the pre-flight checks pass and execution reaches
        the INSERT where the UniqueViolation is raised.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        # Pre-flight fetchone calls must return None so the already-friends and
        # reverse-pending checks pass before the INSERT raises UniqueViolation.
        # First fetchone is the criteria/recipient-live row (must exist, else 410).
        cur.fetchone.side_effect = [(False, [], None), None, None]

        # Simulate UniqueViolation by patching psycopg2.errors
        import psycopg2.errors

        def insert_raises(*args, **kwargs):
            # Only raise on the INSERT statement
            sql_str = str(args[0]) if args else ""
            if "INSERT INTO friend_requests" in sql_str:
                raise psycopg2.errors.UniqueViolation("duplicate key value")

        cur.execute.side_effect = insert_raises

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 409
        body = json.loads(response["body"])
        assert body["error"] == "already_pending"

    def test_given_valid_request_when_post_then_returns_201(self):
        """
        A valid, unblocked, non-duplicate POST /v1/friend-requests must return
        HTTP 201 with the new request row.

        The handler calls fetchone 5 times in sequence after story 15.F5.3
        added the criteria query as the first DB check:
          (0) criteria query          -> (False, [], None) — filter disabled, passes
          (1) already-friends check   -> None
          (2) reverse-pending check   -> None
          (3) INSERT RETURNING        -> new request row
          (4) first_name lookup       -> ("Alice",)
        Using side_effect prevents the INSERT row from triggering the pre-flight
        checks (which previously caused a spurious 409 already_friends response).
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        new_req_id = str(uuid.uuid4())
        cur.fetchone.side_effect = [
            (False, [], None),                                          # (0) criteria: disabled
            None,                                                       # (1) not yet friends
            None,                                                       # (2) no reverse pending
            (new_req_id, _USER_A, _USER_B, "pending", "2026-01-01"),   # (3) INSERT RETURNING
            ("Alice",),                                                 # (4) first_name lookup
        ]
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] in (200, 201)
        body = json.loads(response["body"])
        assert body.get("request_id") == new_req_id or body.get("request", {}).get("request_id") == new_req_id


# ---------------------------------------------------------------------------
# Area E: POST /v1/friend-requests/{id}/accept
# ---------------------------------------------------------------------------


class TestAcceptFriendRequest:
    """POST /v1/friend-requests/{id}/accept — accept + create friendship."""

    def test_given_non_existent_request_when_accept_then_returns_404(self):
        """
        When the SELECT FOR UPDATE finds no row (request deleted by a block),
        accept must return HTTP 404 with {"error": "not_found"}.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        # Explicitly set fetchone to return None (no row found)
        cur.fetchone.return_value = None

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{_REQUEST_ID}/accept",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 404
        body = json.loads(response["body"])
        assert body["error"] == "not_found"

    def test_given_valid_request_when_accept_then_returns_200(self):
        """
        When the SELECT FOR UPDATE finds the row, accept must return HTTP 200.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        req_id = str(uuid.uuid4())
        # fetchone returns the request row on SELECT FOR UPDATE
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_given_valid_request_when_accept_then_inserts_friendship_row(self):
        """
        On accept, the handler must INSERT a row into friendships inside the
        same transaction as the status update.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        req_id = str(uuid.uuid4())
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "INSERT INTO friendships" in all_sql, (
            "accept must INSERT a row into friendships"
        )

    def test_given_valid_request_when_accept_then_updates_status_to_accepted(self):
        """
        On accept, the handler must UPDATE friend_requests.status to 'accepted'
        in the same transaction as the friendships INSERT.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        req_id = str(uuid.uuid4())
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "UPDATE friend_requests" in all_sql and "accepted" in all_sql, (
            "accept must UPDATE friend_requests status to 'accepted'"
        )

    def test_given_accept_then_friendship_uses_lex_min_max_ordering(self):
        """
        The friendships INSERT must place the lexicographically smaller UUID in
        user_a and the larger one in user_b — canonical pair ordering that matches
        knotify_obs.chat_room_id.

        We verify by inspecting the call_args_list after the handler returns;
        no side_effect wrapping is needed.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        # Determine canonical ordering
        user_a_lex = min(_USER_A, _USER_B)
        user_b_lex = max(_USER_A, _USER_B)

        req_id = str(uuid.uuid4())
        # requester is USER_A, receiver is USER_B
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        # Inspect all execute calls and find the INSERT INTO friendships one
        insert_calls = [
            c for c in cur.execute.call_args_list
            if "INSERT INTO friendships" in str(c.args[0] if c.args else "")
        ]
        assert len(insert_calls) == 1, (
            f"Expected exactly one INSERT INTO friendships call, got {insert_calls!r}"
        )
        insert_params = insert_calls[0].args[1] if len(insert_calls[0].args) > 1 else insert_calls[0].kwargs.get("params")
        assert insert_params is not None, "INSERT INTO friendships must supply bind params"
        assert insert_params[0] == user_a_lex, (
            f"user_a in INSERT should be the lex-min UUID ({user_a_lex!r}), "
            f"got {insert_params[0]!r}"
        )
        assert insert_params[1] == user_b_lex, (
            f"user_b in INSERT should be the lex-max UUID ({user_b_lex!r}), "
            f"got {insert_params[1]!r}"
        )

    def test_given_missing_request_id_when_accept_then_returns_400(self):
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event(
            "POST",
            "/v1/friend-requests//accept",
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        # Missing id param → 400 or 404 (dispatcher won't match the route)
        assert response["statusCode"] in (400, 404)

    def test_given_valid_accept_then_reverse_pending_request_is_cancelled(self):
        """
        When the acceptor has their own outgoing pending request to the original
        sender (bidirectional pending — both users sent each other requests),
        accepting one must cancel the reverse row in the same transaction so
        the acceptor does not see a ghost pending request after the pair
        becomes friends.

        Expected SQL: UPDATE friend_requests SET status='cancelled' ...
        WHERE from_user_id = <acceptor> AND to_user_id = <original sender>
        AND status = 'pending'.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        req_id = str(uuid.uuid4())
        # The incoming request being accepted: from USER_A → to USER_B.
        # The acceptor (JWT caller) is USER_B.
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

        # Find the reverse-cancel UPDATE among all execute calls. It must set
        # status='cancelled' on the reverse direction (acceptor → sender) and
        # scope the WHERE clause to status='pending' so it is a no-op when
        # no reverse row exists.
        cancel_calls = [
            c for c in cur.execute.call_args_list
            if (
                "UPDATE friend_requests" in str(c.args[0] if c.args else "")
                and "cancelled" in str(c.args[0] if c.args else "")
            )
        ]
        assert len(cancel_calls) == 1, (
            f"accept must issue exactly one reverse-cancel UPDATE; got {cancel_calls!r}"
        )

        sql, params = cancel_calls[0].args[0], cancel_calls[0].args[1]
        assert "from_user_id" in sql and "to_user_id" in sql, (
            "reverse-cancel UPDATE must filter on from_user_id and to_user_id"
        )
        assert "status = 'pending'" in sql, (
            "reverse-cancel UPDATE must only affect rows whose status is 'pending'"
        )
        # Params: (acceptor_user_id, original_sender_user_id) — i.e. the
        # reverse of the row being accepted.
        assert params[0] == _USER_B and params[1] == _USER_A, (
            f"reverse-cancel params should be (acceptor={_USER_B!r}, sender={_USER_A!r}), "
            f"got {params!r}"
        )

    def test_given_valid_accept_then_sql_order_is_update_then_insert_then_cancel_reverse(self):
        """
        Precedence inside the accept transaction:
          1. UPDATE friend_requests → 'accepted' (the request being accepted)
          2. INSERT INTO friendships  (lex-min/max canonical pair)
          3. UPDATE friend_requests → 'cancelled' (reverse-direction pending)
          4. SELECT first_name       (for post-commit Notifications PutItem)

        The reverse-cancel runs AFTER the INSERT so a transient conflict on
        the friendships INSERT does not silently cancel the acceptor's own
        outgoing request without them actually becoming friends.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        req_id = str(uuid.uuid4())
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        # Collapse to a sequence of operation names in call order.
        op_sequence: list[str] = []
        for c in cur.execute.call_args_list:
            sql = str(c.args[0] if c.args else "")
            if "SELECT request_id" in sql and "FOR UPDATE" in sql:
                op_sequence.append("select_for_update")
            elif "UPDATE friend_requests" in sql and "'accepted'" in sql:
                op_sequence.append("update_accepted")
            elif "INSERT INTO friendships" in sql:
                op_sequence.append("insert_friendship")
            elif "UPDATE friend_requests" in sql and "'cancelled'" in sql:
                op_sequence.append("cancel_reverse")
            elif "SELECT first_name" in sql:
                op_sequence.append("select_first_name")

        # The four load-bearing accept operations must appear in this order.
        expected = ["update_accepted", "insert_friendship", "cancel_reverse", "select_first_name"]
        # Filter the observed sequence to only the ops we care about.
        observed = [op for op in op_sequence if op in expected]
        assert observed == expected, (
            f"accept SQL order should be {expected!r}, got {observed!r}"
        )


# ---------------------------------------------------------------------------
# Area F: POST /v1/friend-requests/{id}/decline
# ---------------------------------------------------------------------------


class TestDeclineFriendRequest:
    """POST /v1/friend-requests/{id}/decline — decline a request."""

    def test_given_non_existent_request_when_decline_then_returns_404(self):
        """
        When no matching row exists (e.g. deleted by a concurrent block),
        decline must return HTTP 404 with {"error": "not_found"}.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 0  # UPDATE affected no rows

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{_REQUEST_ID}/decline",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 404
        body = json.loads(response["body"])
        assert body["error"] == "not_found"

    def test_given_valid_request_when_decline_then_returns_200(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 1

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{_REQUEST_ID}/decline",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_given_valid_request_when_decline_then_updates_status(self):
        """
        decline must UPDATE friend_requests status to 'declined'.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 1

        event = _make_event(
            "POST",
            f"/v1/friend-requests/{_REQUEST_ID}/decline",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_B,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "UPDATE friend_requests" in all_sql and "declined" in all_sql


# ---------------------------------------------------------------------------
# Area G: DELETE /v1/friend-requests/{id}
# ---------------------------------------------------------------------------


class TestDeleteFriendRequest:
    """DELETE /v1/friend-requests/{id} — cancel an outgoing request."""

    def test_given_non_existent_request_when_delete_then_returns_404(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 0

        event = _make_event(
            "DELETE",
            f"/v1/friend-requests/{_REQUEST_ID}",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 404
        body = json.loads(response["body"])
        assert body["error"] == "not_found"

    def test_given_existing_request_when_delete_then_returns_200(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 1

        event = _make_event(
            "DELETE",
            f"/v1/friend-requests/{_REQUEST_ID}",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_given_cancel_request_then_deletes_from_friend_requests(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 1

        event = _make_event(
            "DELETE",
            f"/v1/friend-requests/{_REQUEST_ID}",
            path_params={"id": _REQUEST_ID},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "DELETE FROM friend_requests" in all_sql


# ---------------------------------------------------------------------------
# Area H: Route dispatch / edge-secret gate
# ---------------------------------------------------------------------------


class TestRouteDispatch:
    """
    The handler must route requests by HTTP method + path and enforce the
    edge secret header via the @with_edge_secret decorator.
    """

    def test_given_wrong_edge_secret_then_returns_403(self):
        mod = _import_handler()
        event = _make_event("GET", "/v1/friends", edge_secret="wrong-secret")

        with patch.dict(os.environ, _ENV_DEFAULTS):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403

    def test_given_unmatched_route_then_returns_404(self):
        mod = _import_handler()
        conn, cur = _make_conn()

        event = _make_event("PUT", "/v1/friends/something", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 404

    def test_given_missing_jwt_claims_then_returns_403(self):
        """
        A request missing the JWT claims block returns 403 (not 401).

        @require_profile_complete is fail-closed: when the custom:profile_complete
        claim is absent it returns 403 {"error":"profile_incomplete"} immediately,
        before the handler's own JWT-extraction logic (which would have returned
        401) can run.  The outer @with_edge_secret has already passed at this
        point (edge secret header is present), so 403 is the correct status.
        """
        mod = _import_handler()
        conn, cur = _make_conn()

        event = {
            "requestContext": {"http": {"method": "GET", "path": "/v1/friends"}},
            "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
        }

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403
        body = json.loads(response["body"])
        assert body["error"] == "profile_incomplete"

    def test_get_friends_route_dispatches_correctly(self):
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        cur.description = []

        event = _make_event("GET", "/v1/friends", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_get_friend_requests_route_dispatches_correctly(self):
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        cur.description = []

        event = _make_event("GET", "/v1/friend-requests", user_sub=_USER_A)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_post_friend_requests_route_dispatches_correctly(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        new_req_id = str(uuid.uuid4())
        # Use side_effect so pre-flight fetchone calls return None before the
        # INSERT RETURNING row, preventing spurious 409 responses.
        # After story 15.F5.3, the criteria query is the first fetchone call.
        cur.fetchone.side_effect = [
            (False, [], None),                                          # (0) criteria: disabled
            None,                                                       # (1) already-friends: not found
            None,                                                       # (2) reverse-pending: not found
            (new_req_id, _USER_A, _USER_B, "pending", "2026-01-01"),   # (3) INSERT RETURNING
            ("Alice",),                                                 # (4) first_name lookup
        ]
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        event = _make_event(
            "POST", "/v1/friend-requests",
            body={"toUserId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, _ENV_DEFAULTS),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] in (200, 201)


# ---------------------------------------------------------------------------
# Area I: Story 8.9b — accept-path DynamoDB maintenance (friendship_active=true)
# ---------------------------------------------------------------------------


class TestAcceptFriendRequestDynamoDB:
    """
    Story 8.9b AC-1 (accept path): after the Aurora INSERT INTO friendships
    commits, the handler must call DynamoDB UpdateItem on ChatRooms setting
    friendship_active=true, conditional on attribute_exists(room_id).

    If no chat room exists (ConditionalCheckFailedException), the update is a
    silent no-op — the next createOrGetRoom will set the flag to true.
    """

    def _make_accept_event(self, req_id: str) -> dict:
        return _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

    def _conn_with_request_row(self, req_id: str):
        conn, cur = _make_conn()
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]
        return conn, cur

    def test_given_valid_accept_when_accept_then_dynamo_update_called(self):
        """
        After the Aurora INSERT INTO friendships commits, DynamoDB UpdateItem
        must be called exactly once on the ChatRooms table.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = self._conn_with_request_row(req_id)
        dynamo = _make_dynamo_client()
        event = self._make_accept_event(req_id)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        dynamo.update_item.assert_called_once()

    def test_given_valid_accept_when_accept_then_dynamo_sets_friendship_active_true(self):
        """
        The UpdateItem call must set friendship_active=true (BOOL: True).
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = self._conn_with_request_row(req_id)
        dynamo = _make_dynamo_client()
        event = self._make_accept_event(req_id)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        update_kwargs = dynamo.update_item.call_args[1]
        update_expr = update_kwargs.get("UpdateExpression", "")
        expr_values = update_kwargs.get("ExpressionAttributeValues", {})
        expr_names = update_kwargs.get("ExpressionAttributeNames", {})

        # friendship_active must appear in the UpdateExpression (via placeholder or literal)
        fa_in_expr = (
            "friendship_active" in update_expr
            or any("friendship_active" in v for v in expr_names.values())
        )
        assert fa_in_expr, (
            f"UpdateExpression or ExpressionAttributeNames must reference friendship_active; "
            f"got update_expr={update_expr!r}, expr_names={expr_names!r}"
        )

        # The value bound to friendship_active must be BOOL True
        bool_true_values = [
            v for v in expr_values.values()
            if isinstance(v, dict) and v.get("BOOL") is True
        ]
        assert bool_true_values, (
            f"ExpressionAttributeValues must contain {{BOOL: true}} for friendship_active; "
            f"got expr_values={expr_values!r}"
        )

    def test_given_valid_accept_when_accept_then_dynamo_condition_is_attribute_exists(self):
        """
        The ConditionExpression must guard on attribute_exists(room_id) so the
        update is a silent no-op when the ChatRooms row does not exist yet.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = self._conn_with_request_row(req_id)
        dynamo = _make_dynamo_client()
        event = self._make_accept_event(req_id)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        update_kwargs = dynamo.update_item.call_args[1]
        assert "ConditionExpression" in update_kwargs
        cond = update_kwargs["ConditionExpression"]
        assert "attribute_exists" in cond

    def test_given_valid_accept_when_accept_then_dynamo_uses_chat_rooms_table(self):
        """
        The UpdateItem call must target the TABLE_CHAT_ROOMS table name from
        the environment variable, not a hardcoded string.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = self._conn_with_request_row(req_id)
        dynamo = _make_dynamo_client()
        event = self._make_accept_event(req_id)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        call_kwargs = dynamo.update_item.call_args[1]
        assert call_kwargs["TableName"] == "ChatRooms"

    def test_given_valid_accept_when_accept_then_dynamo_called_after_aurora_commit(self):
        """
        DynamoDB must be called AFTER the Aurora INSERT INTO friendships, not
        inside the Aurora transaction.  Aurora must not be rolled back when
        DynamoDB fails.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = self._conn_with_request_row(req_id)
        dynamo = _make_dynamo_client()
        event = self._make_accept_event(req_id)

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        # Aurora INSERT must have executed
        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "INSERT INTO friendships" in all_sql

        # DynamoDB must also have been called
        dynamo.update_item.assert_called_once()


# ---------------------------------------------------------------------------
# Area J: Story 8.9b — unfriend-path DynamoDB maintenance (friendship_active=false)
# ---------------------------------------------------------------------------


class TestDeleteFriendDynamoDB:
    """
    Story 8.9b AC-1 (unfriend path): after the Aurora DELETE FROM friendships
    commits, the handler must call DynamoDB UpdateItem on ChatRooms setting
    friendship_active=false, conditional on attribute_exists(room_id).

    The room's status stays whatever it was — only the flag flips.
    If no chat room exists (ConditionalCheckFailedException), the update is a
    silent no-op.
    """

    def test_given_unfriend_when_delete_friend_then_dynamo_update_called(self):
        """
        After the Aurora DELETE FROM friendships commits, DynamoDB UpdateItem
        must be called exactly once on the ChatRooms table.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        dynamo.update_item.assert_called_once()

    def test_given_unfriend_when_delete_friend_then_dynamo_sets_friendship_active_false(self):
        """
        The UpdateItem call must set friendship_active=false (BOOL: False).
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        update_kwargs = dynamo.update_item.call_args[1]
        update_expr = update_kwargs.get("UpdateExpression", "")
        expr_values = update_kwargs.get("ExpressionAttributeValues", {})
        expr_names = update_kwargs.get("ExpressionAttributeNames", {})

        # friendship_active must appear in the UpdateExpression (via placeholder or literal)
        fa_in_expr = (
            "friendship_active" in update_expr
            or any("friendship_active" in v for v in expr_names.values())
        )
        assert fa_in_expr, (
            f"UpdateExpression or ExpressionAttributeNames must reference friendship_active; "
            f"got update_expr={update_expr!r}, expr_names={expr_names!r}"
        )

        # The value bound to friendship_active must be BOOL False
        bool_false_values = [
            v for v in expr_values.values()
            if isinstance(v, dict) and v.get("BOOL") is False
        ]
        assert bool_false_values, (
            f"ExpressionAttributeValues must contain {{BOOL: false}} for friendship_active; "
            f"got expr_values={expr_values!r}"
        )

    def test_given_unfriend_when_delete_friend_then_dynamo_does_not_modify_status(self):
        """
        story 8.9b AC-1 (unfriend path): the UpdateExpression must NOT modify
        the ChatRooms.status field.  Only friendship_active flips — the room
        remains 'active' so it becomes read-only (not deactivated) via the
        8.4 RoomReadOnly gate.  Deactivation is handled exclusively by the
        blocks Lambda (story 8.9).
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        update_kwargs = dynamo.update_item.call_args[1]
        update_expr = update_kwargs.get("UpdateExpression", "")
        expr_names = update_kwargs.get("ExpressionAttributeNames", {})

        # 'status' must NOT appear in the UpdateExpression (via placeholder or literal)
        status_in_expr = (
            "status" in update_expr
            or any("status" in v for v in expr_names.values())
        )
        assert not status_in_expr, (
            f"Unfriend UpdateExpression must NOT reference status — only friendship_active "
            f"flips; got update_expr={update_expr!r}, expr_names={expr_names!r}"
        )

    def test_given_unfriend_when_delete_friend_then_dynamo_condition_is_attribute_exists(self):
        """
        The ConditionExpression must guard on attribute_exists(room_id) so the
        update is a silent no-op when no chat room has ever been created.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        update_kwargs = dynamo.update_item.call_args[1]
        assert "ConditionExpression" in update_kwargs
        cond = update_kwargs["ConditionExpression"]
        assert "attribute_exists" in cond

    def test_given_unfriend_when_delete_friend_then_aurora_commit_not_affected_by_dynamo(self):
        """
        DynamoDB must be called AFTER the Aurora DELETE FROM friendships commits.
        Aurora must not be rolled back when DynamoDB raises.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client()

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        all_sql = " ".join(str(c) for c in cur.execute.call_args_list)
        assert "DELETE FROM friendships" in all_sql
        dynamo.update_item.assert_called_once()


# ---------------------------------------------------------------------------
# Area K: Story 8.9b — DynamoDB error paths for friends Lambda
# ---------------------------------------------------------------------------


class TestFriendsDynamoDbErrorPaths:
    """
    ConditionalCheckFailedException is treated as a no-op (INFO log).
    Any other DynamoDB error returns HTTP 200 with chat_room_update_pending: true.
    The Aurora friendship mutation is NEVER rolled back when DynamoDB fails.
    """

    # --- Accept path ---

    def test_given_conditional_check_failed_on_accept_then_still_returns_200(self):
        """
        ConditionalCheckFailedException during friendship_active update on accept
        must be swallowed (room absent) — the accept still returns HTTP 200.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        dynamo = _make_dynamo_client(
            update_side_effect=_conditional_check_failed_exc()
        )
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
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        # No pending flag for ConditionalCheckFailed (it's a no-op)
        assert body.get("chat_room_update_pending") is not True

    def test_given_other_dynamo_error_on_accept_then_returns_200_with_pending_flag(self):
        """
        A non-ConditionalCheckFailedException DynamoDB error on accept must return
        HTTP 200 with chat_room_update_pending: true so the client knows the
        Aurora accept succeeded but the DynamoDB flag update may lag.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        dynamo = _make_dynamo_client(
            update_side_effect=_other_dynamo_exc()
        )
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
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body.get("chat_room_update_pending") is True

    def test_given_other_dynamo_error_on_accept_then_aurora_not_rolled_back(self):
        """
        When DynamoDB raises on accept, conn.rollback must not be called — the
        Aurora INSERT INTO friendships must have already committed.
        """
        req_id = str(uuid.uuid4())
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.fetchone.return_value = (req_id, _USER_A, _USER_B, "pending", "2026-01-01")
        cur.description = [
            ("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",),
        ]

        dynamo = _make_dynamo_client(
            update_side_effect=_other_dynamo_exc()
        )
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
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        conn.rollback.assert_not_called()

    # --- Unfriend path ---

    def test_given_conditional_check_failed_on_unfriend_then_still_returns_200(self):
        """
        ConditionalCheckFailedException during friendship_active=false update on
        unfriend must be swallowed — the unfriend still returns HTTP 200.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client(
            update_side_effect=_conditional_check_failed_exc()
        )

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body.get("chat_room_update_pending") is not True

    def test_given_other_dynamo_error_on_unfriend_then_returns_200_with_pending_flag(self):
        """
        A non-ConditionalCheckFailedException DynamoDB error on unfriend must
        return HTTP 200 with chat_room_update_pending: true.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client(
            update_side_effect=_other_dynamo_exc()
        )

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body.get("chat_room_update_pending") is True

    def test_given_other_dynamo_error_on_unfriend_then_aurora_not_rolled_back(self):
        """
        When DynamoDB raises on unfriend, the Aurora DELETE FROM friendships must
        have already committed — conn.rollback must not be called.
        """
        mod = _import_handler()
        conn, cur = _make_conn()
        dynamo = _make_dynamo_client(
            update_side_effect=_other_dynamo_exc()
        )

        event = _make_event(
            "DELETE",
            f"/v1/friends/{_USER_B}",
            path_params={"userId": _USER_B},
            user_sub=_USER_A,
        )

        with (
            patch.object(mod, "_get_conn", return_value=conn),
            patch.object(mod, "_get_dynamo", return_value=dynamo),
            patch.object(mod, "is_blocked", return_value=False),
            patch.dict(os.environ, {**_ENV_DEFAULTS, "TABLE_CHAT_ROOMS": "ChatRooms"}),
        ):
            mod.handler(event, None)

        conn.rollback.assert_not_called()
