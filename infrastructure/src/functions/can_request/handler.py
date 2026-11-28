"""
knotify-can_request Lambda handler.

Implements one HTTP API Gateway v2 route:
  GET /v1/users/{userId}/can-request

Preflight check the frontend calls before sending a friend request.
Returns a structured decision so the UI can explain to the caller why
a friend request is not possible without leaking private details.

Auth: Cognito JWT required. `caller = jwt.sub`. `recipient = {userId}` path param.

Response shapes:
  { "can_request": true }
  { "can_request": false, "reason": "blocked" }
  { "can_request": false, "reason": "criteria_not_met" }
  { "can_request": false, "reason": "already_friends" }
  { "can_request": false, "reason": "request_pending" }

Check ladder (first match wins; later checks skipped):
  1. blocked        — a block row exists between caller and recipient in
                      EITHER direction (uses is_blocked() from knotify_obs).
  2. criteria_not_met — recipient has inbound_profession_filter_enabled = TRUE
                        AND caller's professional_category NOT IN recipient's
                        inbound_profession_filter_values.
  3. already_friends  — a friendships row exists for the canonical pair.
  4. request_pending  — a pending friend_requests row exists in EITHER direction
                        (caller→recipient OR recipient→caller).
  5. can_request: true — none of the above.

Design notes:
  - User identity comes solely from the JWT sub claim. The {userId} path
    parameter identifies the recipient. Neither caller nor recipient identity
    is taken from the request body.
  - Caller cannot query themselves (caller_id == recipient_id → 400).
  - No detail about WHICH profession failed or WHICH filter matched is
    returned — only the opaque reason code. This prevents the caller from
    learning about the recipient's private filter configuration.
  - All DB reads are issued inside a single rls_context transaction so the
    RLS GUCs are set correctly and the reads are consistent.
  - The module-level _conn is reused across warm invocations (cold-start
    friendly). rls_context() manages transaction lifetime.

Dependencies (Lambda layers):
  - knotify_obs: init_logger, with_edge_secret, is_blocked, require_profile_complete
  - knotify_db:  get_connection, rls_context
"""

from __future__ import annotations

import json
import os
from typing import Any

import knotify_db
from knotify_obs import init_logger, is_blocked, require_profile_complete, with_edge_secret

# ---------------------------------------------------------------------------
# Module-level singletons (cold-start optimization)
# ---------------------------------------------------------------------------

logger = init_logger("knotify_can_request")

_DB_SECRET_NAME: str = os.environ.get("DB_SECRET_NAME", "")

_conn = None


def _get_conn():
    """
    Return a (possibly cached) psycopg2 connection.

    Extracted so integration / unit tests can patch at the module level.
    On cold start the connection is None and is created on first call.
    Subsequent warm invocations reuse the same connection.
    """
    global _conn
    if _conn is None or _conn.closed:
        _conn = knotify_db.get_connection(_DB_SECRET_NAME)
    return _conn


# ---------------------------------------------------------------------------
# SQL for the check ladder
# ---------------------------------------------------------------------------

# Step 2: fetch recipient's inbound profession filter settings and caller's profession.
# Returns one row: (inbound_profession_filter_enabled, inbound_profession_filter_values,
#                   caller_professional_category)
# NULL caller profession is treated as "no profession set" (never in any list).
_SQL_FILTER_AND_PROFESSION = """
SELECT
    r.inbound_profession_filter_enabled,
    r.inbound_profession_filter_values,
    c.professional_category
FROM users r
JOIN users c ON c.user_id = %s::uuid
WHERE r.user_id = %s::uuid
"""

# Step 3: check if a friendship row exists (canonical pair ordering).
_SQL_CHECK_FRIENDSHIP = """
SELECT 1 FROM friendships
WHERE (user_a = %s::uuid AND user_b = %s::uuid)
   OR (user_a = %s::uuid AND user_b = %s::uuid)
LIMIT 1
"""

# Step 4: check for a pending friend_requests row in EITHER direction.
_SQL_CHECK_PENDING_REQUEST = """
SELECT 1 FROM friend_requests
WHERE status = 'pending'
  AND (
        (from_user_id = %s::uuid AND to_user_id = %s::uuid)
     OR (from_user_id = %s::uuid AND to_user_id = %s::uuid)
      )
LIMIT 1
"""


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _get_user_id_and_sex(event: dict) -> tuple[str, str]:
    """Extract (user_id, user_sex) from the JWT claims in the HTTP API event."""
    claims: dict = event["requestContext"]["authorizer"]["jwt"]["claims"]
    user_id: str = claims["sub"]
    user_sex: str = claims.get("custom:user_sex", "")
    return user_id, user_sex


def _json_response(status_code: int, body: Any) -> dict:
    """Build a Lambda HTTP response dict."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _can_request_true() -> dict:
    return _json_response(200, {"can_request": True})


def _can_request_false(reason: str) -> dict:
    return _json_response(200, {"can_request": False, "reason": reason})


# ---------------------------------------------------------------------------
# Sub-handler
# ---------------------------------------------------------------------------


def _handle_can_request(event: dict, caller_id: str, caller_sex: str) -> dict:
    """
    GET /v1/users/{userId}/can-request

    Runs the five-step check ladder against the database and returns the
    first failing reason or can_request: true.
    """
    path_params: dict = event.get("pathParameters") or {}
    recipient_id: str = path_params.get("userId", "").strip()

    if not recipient_id:
        return _json_response(400, {"error": "userId_required"})

    if caller_id == recipient_id:
        return _json_response(400, {"error": "cannot_query_self"})

    conn = _get_conn()

    # Step 1: blocked (either direction) — handled outside the transaction
    # because is_blocked does its own cursor/query and does NOT require SET LOCAL
    # GUCs (blocks table has no RLS in this project — migration 0019 disabled it).
    try:
        blocked = is_blocked(conn, caller_id, recipient_id)
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    if blocked:
        return _can_request_false("blocked")

    # Steps 2–4 are issued inside a single rls_context transaction.
    try:
        with knotify_db.rls_context(conn, caller_id, caller_sex):
            with conn.cursor() as cur:
                # Step 2: criteria check — recipient filter + caller profession
                cur.execute(_SQL_FILTER_AND_PROFESSION, (caller_id, recipient_id))
                filter_row = cur.fetchone()

                if filter_row is not None:
                    inbound_enabled, inbound_values, caller_profession = filter_row
                    if inbound_enabled:
                        # inbound_values is a Postgres TEXT[] — psycopg2 returns a Python list.
                        # An empty allowlist blocks everyone (enabled=True, values=[]).
                        allowed: list = inbound_values if inbound_values is not None else []
                        if caller_profession not in allowed:
                            return _can_request_false("criteria_not_met")

                # Step 3: already friends
                cur.execute(
                    _SQL_CHECK_FRIENDSHIP,
                    (caller_id, recipient_id, recipient_id, caller_id),
                )
                if cur.fetchone() is not None:
                    return _can_request_false("already_friends")

                # Step 4: pending request in either direction
                cur.execute(
                    _SQL_CHECK_PENDING_REQUEST,
                    (caller_id, recipient_id, recipient_id, caller_id),
                )
                if cur.fetchone() is not None:
                    return _can_request_false("request_pending")

    except Exception:
        conn.close()
        _conn = None
        raise

    # Step 5: none of the conditions matched
    return _can_request_true()


# ---------------------------------------------------------------------------
# Route dispatcher
# ---------------------------------------------------------------------------

_PATH_SUFFIX = "/can-request"


def _dispatch(event: dict, caller_id: str, caller_sex: str) -> dict:
    """Route the request to the appropriate sub-handler."""
    http = event.get("requestContext", {}).get("http", {})
    method: str = http.get("method", "").upper()
    path: str = http.get("path", "")

    if method == "GET" and path.endswith(_PATH_SUFFIX):
        return _handle_can_request(event, caller_id, caller_sex)

    logger.warning(
        "unmatched_route",
        extra={"method": method, "path": path},
    )
    return _json_response(404, {"error": "not_found"})


# ---------------------------------------------------------------------------
# Lambda entrypoint
# ---------------------------------------------------------------------------


@with_edge_secret
@require_profile_complete
def handler(event: dict, context: object) -> dict:
    """
    knotify-can_request Lambda entrypoint.

    Validates the edge secret (via @with_edge_secret), checks that the caller's
    profile is complete (via @require_profile_complete), extracts user identity
    from JWT claims, and runs the five-step can-request check ladder.

    Args:
        event:   HTTP API Gateway v2 Lambda event.
        context: Lambda context object (unused).

    Returns:
        HTTP response dict with statusCode, headers, and body.
    """
    try:
        caller_id, caller_sex = _get_user_id_and_sex(event)
    except (KeyError, TypeError) as exc:
        logger.error(
            "jwt_claims_missing",
            extra={"error": str(exc)},
        )
        return _json_response(401, {"error": "unauthorized"})

    logger.info(
        "can_request_check",
        extra={
            "caller_id": caller_id,
            "path": event.get("requestContext", {}).get("http", {}).get("path"),
        },
    )

    return _dispatch(event, caller_id, caller_sex)
