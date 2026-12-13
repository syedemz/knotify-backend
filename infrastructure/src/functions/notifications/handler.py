"""
knotify-notifications Lambda handler.

Implements two HTTP API Gateway v2 routes for the notifications bell dropdown:

  GET /v1/notifications?limit=10
    Returns the caller's latest `limit` notifications ordered by
    created_at DESC (newest first).  `limit` is clamped server-side
    to [1, 50].  Reads from the existing DynamoDB Notifications table
    (PK: user_id, SK: created_at_notification_id) using
    ScanIndexForward=False.

    Response shape: list of
      {
        "notification_id": str,
        "type": str,
        "payload": any,  # decoded from JSON string stored in DynamoDB
        "read_at": str | null,
        "created_at": str,
        "actor_user_id": str | null,     # sender_user_id, else payload.from_user_id
        "actor_first_name": str | null,  # users.first_name, else stored sender_name /
                                         # payload.from_first_name
        "actor_display_photo": object,   # photo_visibility display_photo; FRIEND
                                         # tier for current friends, PUBLIC for
                                         # everyone else; {"kind":"default"} when
                                         # unknown. No photo_url / S3 key.
        "room_id": str | null,           # payload.room_id when present
      }

    Actor profile fields are enriched with ONE batched Postgres lookup per
    request.  If that lookup fails the rows degrade to the stored sender
    name and the default picture — the endpoint never 500s because of enrichment.

  POST /v1/notifications/mark-all-read
    Bulk-sets read_at = now() on every unread row for the caller.
    Unread rows are located via the UnreadIndex GSI (hash_key: user_id,
    range_key: notification_id — sparse index; only rows that have NOT
    been marked read carry the notification_id attribute, and therefore
    appear in this GSI).  Each matched row is updated with a single
    UpdateItem.  Returns {"marked": <count>}.

Design notes:
  - read_at is NOT a table-level key attribute (DynamoDB is schemaless
    at the non-key level).  UpdateItem can add it to existing rows on
    the fly; no migration is needed.
  - User identity comes from the JWT sub claim only — never from the
    request body or query parameters.  The JWT authorizer is enforced
    by API Gateway before this Lambda is invoked.
  - _get_dynamo() isolates the boto3 import so unit tests can patch
    it without an AWS environment.
  - Module-level _dynamo singleton is reused across warm invocations
    (cold-start optimisation).

Dependencies (Lambda layers):
  - knotify_obs: init_logger
  - knotify_db:  get_connection, rls_context (actor enrichment)
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import knotify_db
from knotify_obs import init_logger, photo_visibility

# ---------------------------------------------------------------------------
# Module-level singletons
# ---------------------------------------------------------------------------

logger = init_logger("knotify_notifications")

_UNREAD_INDEX: str = "UnreadIndex"


def _table_notifications() -> str:
    """Return the Notifications table name, read from env each call.

    Reading at call time (not module-load time) lets tests override
    TABLE_NOTIFICATIONS via os.environ patching without having to
    reload the module.
    """
    return os.environ.get("TABLE_NOTIFICATIONS", "Notifications")

_LIMIT_DEFAULT: int = 10
_LIMIT_MIN: int = 1
_LIMIT_MAX: int = 50

_DB_SECRET_NAME: str = os.environ.get("DB_SECRET_NAME", "")

_SELECT_ACTORS_SQL = """
SELECT user_id::text, first_name
FROM users
WHERE user_id = ANY(%s::uuid[]) AND deleted_at IS NULL
"""

# Which of the actors are current friends of the caller (one batch query).
# friendships stores each pair once with user_a < user_b; unfriending deletes the row.
_SELECT_FRIEND_ACTORS_SQL = """
SELECT CASE WHEN user_a = %(me)s::uuid THEN user_b ELSE user_a END::text
FROM friendships
WHERE (user_a = %(me)s::uuid AND user_b = ANY(%(actors)s::uuid[]))
   OR (user_b = %(me)s::uuid AND user_a = ANY(%(actors)s::uuid[]))
"""

_dynamo = None
_conn = None


def _get_conn():
    """Return a (possibly cached) psycopg2 connection."""
    global _conn
    if _conn is None or _conn.closed:
        _conn = knotify_db.get_connection(_DB_SECRET_NAME)
    return _conn


def _get_dynamo():
    """Return a (possibly cached) boto3 DynamoDB client."""
    global _dynamo
    if _dynamo is None:
        import boto3  # deferred — not available in local test environments
        _dynamo = boto3.client("dynamodb")
    return _dynamo


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _get_user_id(event: dict) -> str:
    """Extract the caller's user_id from the JWT sub claim."""
    claims: dict = event["requestContext"]["authorizer"]["jwt"]["claims"]
    return claims["sub"]


def _get_user_sex(event: dict) -> str:
    """Extract the caller's sex claim for the RLS context ("" when absent)."""
    claims: dict = event["requestContext"]["authorizer"]["jwt"]["claims"]
    return claims.get("custom:user_sex", "")


def _json_response(status_code: int, body: Any) -> dict:
    """Build a Lambda HTTP response dict."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _now_iso8601() -> str:
    """Return the current UTC time as an ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _clamp_limit(raw: str | None) -> int:
    """
    Parse and clamp the ?limit= query parameter to [_LIMIT_MIN, _LIMIT_MAX].

    Returns _LIMIT_DEFAULT when raw is absent or non-integer.
    """
    if raw is None:
        return _LIMIT_DEFAULT
    try:
        value = int(raw)
    except (ValueError, TypeError):
        return _LIMIT_DEFAULT
    return max(_LIMIT_MIN, min(_LIMIT_MAX, value))


def _unmarshal_item(item: dict) -> dict:
    """
    Convert a single DynamoDB wire-format item into a plain notification dict.

    DynamoDB returns attributes as {"S": "..."}, {"N": "..."}, etc.
    This handler only uses string ("S") attributes.

    created_at is extracted from the SK prefix: the SK is
    "<iso-timestamp>#<ulid>" so splitting on "#" and taking the first
    part gives the ISO timestamp.

    payload is stored as a JSON string and is decoded here.
    read_at is optional — absent means the notification is unread; the
    response carries null for read_at in that case.
    """
    sk: str = item.get("created_at_notification_id", {}).get("S", "")
    # SK format: "2024-01-15T12:34:56.789Z#<notification_id>"
    created_at = sk.split("#")[0] if "#" in sk else sk

    payload_raw: str = item.get("payload", {}).get("S", "{}")
    try:
        payload = json.loads(payload_raw)
    except (json.JSONDecodeError, TypeError):
        payload = payload_raw

    payload_fields = payload if isinstance(payload, dict) else {}

    return {
        "notification_id":  item.get("notification_id", {}).get("S"),
        "type":             item.get("type", {}).get("S"),
        "payload":          payload,
        "read_at":          item.get("read_at", {}).get("S"),
        "created_at":       created_at,
        "actor_user_id":    item.get("sender_user_id", {}).get("S")
                            or payload_fields.get("from_user_id"),
        "actor_first_name": item.get("sender_name", {}).get("S")
                            or payload_fields.get("from_first_name"),
        "actor_display_photo": dict(photo_visibility.DEFAULT_DISPLAY_PHOTO),
        "room_id":          payload_fields.get("room_id"),
    }


def _fetch_actor_profiles(
    actor_ids: list[str], user_id: str, user_sex: str
) -> dict[str, tuple]:
    """Batch-load (first_name, display_photo) for the actors, keyed by user_id.

    Runs under the caller's RLS context (same as the blocks Lambda). The tier is
    chosen per actor by the server: FRIEND for current friends of the caller,
    PUBLIC for everyone else (story 16.F2.7). The photo decision itself is made
    only by knotify_obs.photo_visibility.
    """
    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            with conn.cursor() as cur:
                cur.execute(_SELECT_ACTORS_SQL, (actor_ids,))
                rows = cur.fetchall()
                cur.execute(
                    _SELECT_FRIEND_ACTORS_SQL, {"me": user_id, "actors": actor_ids}
                )
                friend_ids = {row[0] for row in cur.fetchall()}
                tiers = {
                    actor_id: (
                        photo_visibility.Tier.FRIEND
                        if actor_id in friend_ids
                        else photo_visibility.Tier.PUBLIC
                    )
                    for actor_id in actor_ids
                }
                photos = photo_visibility.resolve_display_photos(
                    cur, actor_ids, user_id, tiers
                )
    except Exception:
        global _conn
        conn.close()
        _conn = None
        raise
    return {
        row[0]: (row[1], photos.get(row[0], {}).get("display_photo")) for row in rows
    }


def _enrich_with_actor_profiles(
    notifications: list[dict], user_id: str, user_sex: str
) -> None:
    """Overlay current users.first_name / display_photo onto the rows, in place.

    Enrichment is best-effort: on any failure the rows keep the stored
    sender name and the default picture.
    """
    actor_ids = sorted({n["actor_user_id"] for n in notifications if n["actor_user_id"]})
    if not actor_ids:
        return
    try:
        profiles = _fetch_actor_profiles(actor_ids, user_id, user_sex)
    except Exception as exc:
        logger.error(
            "actor_enrichment_failed",
            extra={"user_id": user_id, "error": str(exc)},
        )
        return
    for notification in notifications:
        profile = profiles.get(notification["actor_user_id"])
        if profile is not None:
            first_name, display_photo = profile
            notification["actor_first_name"] = first_name or notification["actor_first_name"]
            if display_photo is not None:
                # Only display_photo is used here; a gallery is never returned.
                notification["actor_display_photo"] = display_photo


# ---------------------------------------------------------------------------
# Sub-handlers
# ---------------------------------------------------------------------------


def _handle_get_notifications(event: dict) -> dict:
    """
    GET /v1/notifications?limit=N

    Queries the Notifications table by user_id (PK) with
    ScanIndexForward=False to return the newest rows first.
    Limit is clamped to [1, 50] before being forwarded to DynamoDB.

    Returns 200 with a JSON array of notification objects.
    """
    user_id: str = _get_user_id(event)
    query_params: dict = event.get("queryStringParameters") or {}
    limit: int = _clamp_limit(query_params.get("limit"))

    response = _get_dynamo().query(
        TableName=_table_notifications(),
        KeyConditionExpression="user_id = :uid",
        ExpressionAttributeValues={":uid": {"S": user_id}},
        ScanIndexForward=False,
        Limit=limit,
    )

    items: list[dict] = response.get("Items", [])
    notifications = [_unmarshal_item(item) for item in items]
    _enrich_with_actor_profiles(notifications, user_id, _get_user_sex(event))

    logger.info(
        "get_notifications",
        extra={"user_id": user_id, "limit": limit, "count": len(notifications)},
    )
    return _json_response(200, notifications)


def _handle_mark_all_read(event: dict) -> dict:
    """
    POST /v1/notifications/mark-all-read

    Sets read_at = now() on every unread row for the caller.

    "Unread" is defined as rows present in the UnreadIndex GSI
    (hash_key: user_id, range_key: notification_id).  The GSI is
    application-enforced sparse: writers set notification_id only when
    creating a row (unread); a row is considered read once read_at is
    set.  This handler writes read_at via UpdateItem.

    Note: We do NOT remove notification_id from the item when setting
    read_at, because the dense write path (friends Lambda, chat) does
    not currently remove it.  Future reads via GET /v1/notifications
    return read_at directly from the item, so the GSI sparsity
    invariant is not critical for correctness here.

    Returns 200 {"marked": <count>}.
    """
    user_id: str = _get_user_id(event)
    now: str = _now_iso8601()

    # Query unread rows via the sparse UnreadIndex GSI.
    # Paginate to handle users with more than 100 unread notifications.
    unread_items: list[dict] = []
    table = _table_notifications()
    kwargs: dict = {
        "TableName":                 table,
        "IndexName":                 _UNREAD_INDEX,
        "KeyConditionExpression":    "user_id = :uid",
        "ExpressionAttributeValues": {":uid": {"S": user_id}},
    }
    while True:
        resp = _get_dynamo().query(**kwargs)
        unread_items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key

    # Update each unread row individually.  The row count is bounded by
    # the user's notification history (TTL = 90 days); for typical users
    # this is a small number.  UpdateItem is preferred over BatchWriteItem
    # because UpdateItem supports conditional expressions and attribute
    # updates without overwriting the entire item.
    marked: int = 0
    for item in unread_items:
        pk: str = item["user_id"]["S"]
        sk: str = item["created_at_notification_id"]["S"]
        _get_dynamo().update_item(
            TableName=table,
            Key={
                "user_id":                    {"S": pk},
                "created_at_notification_id": {"S": sk},
            },
            UpdateExpression="SET read_at = :ra",
            ExpressionAttributeValues={":ra": {"S": now}},
        )
        marked += 1

    logger.info(
        "mark_all_read",
        extra={"user_id": user_id, "marked": marked},
    )
    return _json_response(200, {"marked": marked})


# ---------------------------------------------------------------------------
# Route dispatcher
# ---------------------------------------------------------------------------


def _dispatch(event: dict) -> dict:
    """Route the request to the appropriate sub-handler."""
    http = event.get("requestContext", {}).get("http", {})
    method: str = http.get("method", "").upper()
    path: str = http.get("path", "")

    if method == "GET" and path == "/v1/notifications":
        return _handle_get_notifications(event)

    if method == "POST" and path == "/v1/notifications/mark-all-read":
        return _handle_mark_all_read(event)

    logger.warning(
        "unmatched_route",
        extra={"method": method, "path": path},
    )
    return _json_response(404, {"error": "not_found"})


# ---------------------------------------------------------------------------
# Lambda entrypoint
# ---------------------------------------------------------------------------


def handler(event: dict, context: object) -> dict:
    """
    knotify-notifications Lambda entrypoint.

    JWT authorizer is enforced by the HTTP API Gateway Cognito authorizer
    (all requests without a valid JWT are rejected at the API level before
    this Lambda is invoked).  The user_id is derived from the JWT sub claim.

    Args:
        event:   HTTP API Gateway v2 Lambda event.
        context: Lambda context object (unused).

    Returns:
        HTTP response dict with statusCode, headers, and body.
    """
    try:
        user_id = _get_user_id(event)
    except (KeyError, TypeError) as exc:
        logger.error(
            "jwt_claims_missing",
            extra={"error": str(exc)},
        )
        return _json_response(401, {"error": "unauthorized"})

    logger.info(
        "notifications_request",
        extra={
            "user_id": user_id,
            "method": event.get("requestContext", {}).get("http", {}).get("method"),
            "path":   event.get("requestContext", {}).get("http", {}).get("path"),
        },
    )

    return _dispatch(event)
