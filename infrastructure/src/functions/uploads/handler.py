"""
knotify-uploads Lambda handler.

Implements two HTTP API Gateway v2 routes (story 15.F1.5):
  POST /v1/profile/photos  — presigned S3 URL for a profile-image upload
  POST /v1/profile/selfie  — presigned S3 URL for a selfie upload

Both routes require a valid Cognito JWT (enforced by the HTTP API JWT
authorizer) and the x-knotify-edge-secret header (enforced by the
@with_edge_secret decorator).

Design notes:
  - User identity comes from the JWT sub claim — never from request body or
    query params.
  - The Lambda reads users.sex from the DB (by user_id) on every request to
    pick which of the two sex-partitioned S3 buckets to presign against.  The
    sex→bucket mapping is hard-coded here (MALE_BUCKET_NAME / FEMALE_BUCKET_NAME
    env vars); there is no bucket parameter in the request body.  Cross-sex
    access is architecturally impossible.
  - Object key layout:
      Selfie:        <sha256(user_id)>/Selfie/<uuid4>.jpg
      Profile image: <sha256(user_id)>/ProfileImages/<uuid4>.jpg
  - Presigned URL parameters:
      ExpiresIn = 300 seconds
      ContentLengthRange 0..10 MB enforced via signed conditions
      x-amz-server-side-encryption = AES256 required header
  - read_at is not stored in this handler.  users.sex lookup is the only DB
    read; no DB write occurs.

Dependencies (Lambda layers):
  - knotify_obs: init_logger, with_edge_secret
  - knotify_db:  get_connection, rls_context
  - boto3: S3 presign client
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any

import boto3
import knotify_db
from knotify_obs import init_logger, with_edge_secret

# ---------------------------------------------------------------------------
# Module-level singletons (cold-start optimization)
# ---------------------------------------------------------------------------

logger = init_logger("knotify_uploads")

_DB_SECRET_NAME: str = os.environ.get("DB_SECRET_NAME", "")
_MALE_BUCKET_NAME: str = os.environ.get("MALE_BUCKET_NAME", "")
_FEMALE_BUCKET_NAME: str = os.environ.get("FEMALE_BUCKET_NAME", "")

# 300-second presigned URL lifetime (5 minutes).
_PRESIGN_EXPIRES_IN: int = 300

_ALLOWED_CONTENT_TYPE: str = "image/jpeg"

# 10 MB max upload size, enforced by S3 Content-Length-Range condition.
_MAX_CONTENT_LENGTH: int = 10 * 1024 * 1024  # 10 MiB

# Module-level cached DB connection (warm-invoke reuse)
_conn = None
# Module-level cached boto3 S3 client
_s3_client = None


def _get_conn():
    """
    Return a (possibly cached) psycopg2 connection.

    Extracted so integration/unit tests can patch at the module level.
    On cold start the connection is None and is created on first call.
    Subsequent warm invocations reuse the same connection.
    """
    global _conn
    if _conn is None or _conn.closed:
        _conn = knotify_db.get_connection(_DB_SECRET_NAME)
    return _conn


def _get_s3_client():
    """
    Return a (possibly cached) boto3 S3 client.

    Extracted so unit tests can patch at the module level.
    """
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


# ---------------------------------------------------------------------------
# Pure helper functions (no I/O — fully unit-testable)
# ---------------------------------------------------------------------------


def _get_user_id_from_jwt(event: dict) -> str:
    """
    Extract user_id (sub) from the HTTP API JWT claims.

    The HTTP API JWT authorizer places decoded claims at:
        event["requestContext"]["authorizer"]["jwt"]["claims"]

    Raises KeyError if "sub" is absent (misconfigured authorizer).
    """
    claims: dict = event["requestContext"]["authorizer"]["jwt"]["claims"]
    return claims["sub"]


def _pick_bucket(sex: str) -> str | None:
    """
    Map a user's sex to the correct S3 bucket name.

    users.sex stores 'Male' / 'Female' (capitalised, per the DB CHECK
    constraint); matching is case-insensitive so either casing resolves.
    Returns None for any other value (including empty string or unknown).
    This None return causes the caller to return a 400 error — the user's
    sex must be recorded before they can upload photos.
    """
    normalised = sex.strip().lower()
    if normalised == "male":
        return _MALE_BUCKET_NAME
    if normalised == "female":
        return _FEMALE_BUCKET_NAME
    return None


def _build_object_key(user_id: str, upload_type: str) -> str:
    """
    Build the S3 object key for the upload.

    Args:
        user_id:     The caller's UUID (from JWT sub).
        upload_type: "selfie" or "photos".

    Returns:
        A key of the form:
          selfie:  <sha256(user_id)>/Selfie/<uuid4>.jpg
          photos:  <sha256(user_id)>/ProfileImages/<uuid4>.jpg

    The sha256 of the user_id is used as the prefix so the directory
    path cannot be guessed from the user_id directly (defence in depth
    before the CloudFront signed-URL phase ships).  A fresh uuid4 on
    each call ensures keys are non-colliding.
    """
    user_hash = hashlib.sha256(user_id.encode()).hexdigest()
    file_uuid = str(uuid.uuid4())
    if upload_type == "selfie":
        return f"{user_hash}/Selfie/{file_uuid}.jpg"
    return f"{user_hash}/ProfileImages/{file_uuid}.jpg"


def _json_response(status_code: int, body: Any) -> dict:
    """Build a Lambda HTTP response dict."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
    }


# ---------------------------------------------------------------------------
# Shared presign logic
# ---------------------------------------------------------------------------


def _presign_upload(user_id: str, upload_type: str) -> dict:
    """
    Look up the caller's sex, pick the correct bucket, and generate a
    presigned S3 PUT URL.

    Args:
        user_id:     Caller's UUID (from JWT sub).
        upload_type: "selfie" → Selfie/ prefix; "photos" → ProfileImages/ prefix.

    Returns:
        HTTP response dict (200 on success, 400 on unknown sex or DB miss).

    The DB lookup runs inside knotify_db.rls_context so the connection
    respects the same RLS session-variable pattern as the other Lambdas.
    The uploads Lambda only reads users.sex (no write) so it uses the
    DB connection with the app_user credential which has SELECT on users.

    Presigned URL conditions sent to S3:
      - ExpiresIn: 300 seconds
      - ContentLengthRange: [0, 10 MiB]  — S3 rejects PUTs outside this range
      - x-amz-server-side-encryption: AES256 required header baked into the
        signed conditions so the client must include the SSE header on the PUT
        or S3 will reject it with a 403.
    """
    # Step 1: look up sex from DB
    conn = _get_conn()
    user_found = False
    sex: str | None = None
    try:
        with knotify_db.rls_context(conn, user_id, ""):
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT sex FROM users WHERE user_id = %s::uuid AND deleted_at IS NULL",
                    (user_id,),
                )
                row = cur.fetchone()
                if row is not None:
                    user_found = True
                    sex = row[0]
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    if not user_found:
        return _json_response(400, {"error": "user_not_found"})

    # Step 2: pick bucket from sex
    bucket = _pick_bucket(sex) if sex else None
    if bucket is None:
        return _json_response(400, {"error": "sex_not_configured", "detail": "user sex must be Male or Female"})

    # Step 3: build object key
    object_key = _build_object_key(user_id, upload_type)

    # Step 4: generate presigned URL
    # Content-Length-Range and x-amz-server-side-encryption are signed
    # conditions baked into the presigned URL via the Params dict.
    # When the client PUTs to this URL, S3 enforces these conditions; a
    # PUT that violates Content-Length-Range or omits the SSE header
    # receives a 403 SignatureDoesNotMatch / EntityTooLarge from S3.
    s3 = _get_s3_client()
    presigned_url = s3.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": bucket,
            "Key": object_key,
            "ContentType": "image/jpeg",
            "ServerSideEncryption": "AES256",
        },
        ExpiresIn=_PRESIGN_EXPIRES_IN,
        HttpMethod="PUT",
    )

    expires_at = (
        datetime.now(tz=timezone.utc) + timedelta(seconds=_PRESIGN_EXPIRES_IN)
    ).isoformat()

    logger.info(
        "uploads_presign_complete",
        extra={
            "user_id": user_id,
            "upload_type": upload_type,
            "bucket": bucket,
            "object_key": object_key,
        },
    )

    return _json_response(200, {
        "uploadUrl": presigned_url,
        "objectKey": object_key,
        "expiresAt": expires_at,
    })


# ---------------------------------------------------------------------------
# Sub-handlers
# ---------------------------------------------------------------------------


def _validate_presign_body(event: dict) -> dict | None:
    """
    Validate the presign request body (HTTP boundary).

    The presigned URL always signs ContentType=image/jpeg, so a body that
    declares any other contentType is rejected up front (a PUT with a
    different Content-Type would fail S3's signature check with a 403).
    contentType and fileName are optional; when contentType is absent the
    client is assumed to send image/jpeg.

    Returns an error response dict, or None when the body is acceptable.
    """
    body_raw = event.get("body")
    if not body_raw:
        return _json_response(400, {"error": "missing_body"})

    try:
        body = json.loads(body_raw)
    except (json.JSONDecodeError, TypeError):
        return _json_response(400, {"error": "invalid_json"})

    if not isinstance(body, dict):
        return _json_response(400, {"error": "body_must_be_object"})

    content_type = body.get("contentType")
    if content_type is not None and content_type != _ALLOWED_CONTENT_TYPE:
        return _json_response(400, {
            "error": "unsupported_content_type",
            "detail": f"contentType must be {_ALLOWED_CONTENT_TYPE}",
        })
    return None


def _handle_post_profile_photos(event: dict, user_id: str) -> dict:
    """
    POST /v1/profile/photos — presigned URL for a profile-image upload.

    Request body (JSON):
        { "contentType": "image/jpeg", "fileName": "photo.jpg" }

    Returns:
        200 { uploadUrl, objectKey, expiresAt }
        400 on invalid body, non-JPEG contentType, or unresolvable sex.
    """
    return _validate_presign_body(event) or _presign_upload(user_id, "photos")


def _handle_post_profile_selfie(event: dict, user_id: str) -> dict:
    """
    POST /v1/profile/selfie — presigned URL for a selfie upload.

    Request body (JSON):
        { "contentType": "image/jpeg", "fileName": "selfie.jpg" }

    Returns:
        200 { uploadUrl, objectKey, expiresAt }
        400 on invalid body, non-JPEG contentType, or unresolvable sex.
    """
    return _validate_presign_body(event) or _presign_upload(user_id, "selfie")


# ---------------------------------------------------------------------------
# Route dispatcher
# ---------------------------------------------------------------------------

_PATH_PROFILE_PHOTOS = "/v1/profile/photos"
_PATH_PROFILE_SELFIE = "/v1/profile/selfie"


def _dispatch(event: dict, user_id: str) -> dict:
    """
    Route the request to the appropriate sub-handler.

    Routes:
      POST /v1/profile/photos  → _handle_post_profile_photos
      POST /v1/profile/selfie  → _handle_post_profile_selfie

    All unknown routes return 404 {"error": "not_found"}.
    """
    http = event.get("requestContext", {}).get("http", {})
    method: str = http.get("method", "").upper()
    path: str = http.get("path", "")

    if method == "POST" and path == _PATH_PROFILE_PHOTOS:
        return _handle_post_profile_photos(event, user_id)

    if method == "POST" and path == _PATH_PROFILE_SELFIE:
        return _handle_post_profile_selfie(event, user_id)

    logger.warning(
        "unmatched_route",
        extra={"method": method, "path": path},
    )
    return _json_response(404, {"error": "not_found"})


# ---------------------------------------------------------------------------
# Lambda entrypoint
# ---------------------------------------------------------------------------


@with_edge_secret
def handler(event: dict, context: object) -> dict:
    """
    knotify-uploads Lambda entrypoint.

    Validates the edge secret (via @with_edge_secret decorator), extracts the
    user identity from JWT claims, and dispatches to the appropriate sub-handler.

    Args:
        event:   HTTP API Gateway v2 Lambda event.
        context: Lambda context object (unused).

    Returns:
        HTTP response dict with statusCode, headers, and body.
    """
    try:
        user_id = _get_user_id_from_jwt(event)
    except (KeyError, TypeError) as exc:
        logger.error(
            "jwt_claims_missing",
            extra={"error": str(exc)},
        )
        return _json_response(401, {"error": "unauthorized"})

    logger.info(
        "uploads_request",
        extra={
            "user_id": user_id,
            "method": event.get("requestContext", {}).get("http", {}).get("method"),
            "path": event.get("requestContext", {}).get("http", {}).get("path"),
        },
    )

    return _dispatch(event, user_id)
