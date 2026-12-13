"""
knotify-photos Lambda handler (story 16.F2.3): the profile photo gallery.

HTTP API routes (all JWT-authed, all behind the edge secret):

  POST   /v1/profile/gallery                     presign an upload (201)
  GET    /v1/profile/gallery                     list own ready photos
  DELETE /v1/profile/gallery                     delete every photo (204)
  POST   /v1/profile/gallery/{photoId}/complete  start processing (202)
  GET    /v1/profile/gallery/{photoId}           status of one photo
  DELETE /v1/profile/gallery/{photoId}           delete one photo (204)
  PUT    /v1/profile/gallery/{photoId}/main      make it the main photo
  GET    /v1/profile/photo-settings              privacy toggles + avatar (story 16.F2.4)
  PATCH  /v1/profile/photo-settings              change any of them

The same Lambda also runs the processing itself: `complete` invokes it
asynchronously with `{"action": "process_photo", ...}` (an HTTP API request
cannot wait, it is cut off after 30 s). That event never comes from API
Gateway and skips the edge-secret check; only principals with
lambda:InvokeFunction on this function can send it. The profile Lambda sends
the same event, with a `source_key`, to import legacy JPEG uploads (story
16.F2.4); the key is already ownership-checked there.

Design notes:
  - Identity comes from the JWT `sub`, never from the request.
  - One transaction per request, started with a lock on the caller's `users`
    row. Two requests of one user therefore run one after the other, which is
    what makes the 6-photo limit and the main-photo switch race-free.
  - The bucket comes from `users.sex` (same rule as the uploads Lambda).
  - A photo id that is not the caller's answers 404, same as an unknown id.
  - Clear URLs are returned to the owner only; privacy tiers for other
    viewers belong to story 16.F2.6.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
import knotify_db
import photo_processing as processing
import photo_repository as repository
import photo_settings as settings_rules
import photo_storage as storage
from knotify_obs import init_logger, sign_photo_url, with_edge_secret
from knotify_obs.reference_enums import (
    ALLOWED_AVATAR_KEYS_FEMALE,
    ALLOWED_AVATAR_KEYS_MALE,
)

logger = init_logger("knotify_photos")

_DB_SECRET_NAME: str = os.environ.get("DB_SECRET_NAME", "")
_MALE_BUCKET_NAME: str = os.environ.get("MALE_BUCKET_NAME", "")
_FEMALE_BUCKET_NAME: str = os.environ.get("FEMALE_BUCKET_NAME", "")
_PHOTOS_FUNCTION_NAME: str = os.environ.get("PHOTOS_FUNCTION_NAME", "")

_PRESIGN_EXPIRES_IN = 300
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_UPLOAD_CONTENT_TYPE = "image/jpeg"

_PROCESS_ACTION = "process_photo"

_SETTINGS_PATH = "/v1/profile/photo-settings"

_GALLERY_PATH = re.compile(
    r"^/v1/profile/gallery(?:/(?P<photo_id>[^/]+)(?P<suffix>/complete|/main)?)?$"
)

_conn = None
_s3_client = None
_lambda_client = None


class ApiError(Exception):
    """Raised inside a transaction to roll it back and answer with an error."""

    def __init__(self, status_code: int, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.body = {"error": error, **extra}


# ---------------------------------------------------------------------------
# Collaborators (module-level so tests can replace them)
# ---------------------------------------------------------------------------


def _get_conn():
    global _conn
    if _conn is None or _conn.closed:
        _conn = knotify_db.get_connection(_DB_SECRET_NAME)
    return _conn


def _get_s3_client():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def _get_lambda_client():
    global _lambda_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


@contextmanager
def _transaction(user_id: str):
    """Yield a cursor in a transaction scoped to `user_id`; commit on exit.

    An ApiError rolls the transaction back but leaves the connection usable.
    Any other error also drops the cached connection.
    """
    global _conn
    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, ""), conn.cursor() as cur:
            yield cur
    except ApiError:
        raise
    except Exception:
        conn.close()
        _conn = None
        raise


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


def _json_response(status_code: int, body: Any = None) -> dict:
    response: dict = {"statusCode": status_code, "headers": {"Content-Type": "application/json"}}
    if body is not None:
        response["body"] = json.dumps(body, default=str)
    return response


def _bucket_for(sex: str | None) -> tuple[str, str]:
    """Return (bucket name, CloudFront owner) for a stored sex, or raise 400."""
    normalised = (sex or "").strip().lower()
    if normalised == "male":
        return _MALE_BUCKET_NAME, "male"
    if normalised == "female":
        return _FEMALE_BUCKET_NAME, "female"
    raise ApiError(400, "sex_not_configured", detail="user sex must be Male or Female")


def _parse_photo_id(raw: str) -> str:
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        raise ApiError(404, "not_found") from None


def _photo_view(photo: repository.PhotoRow, hashed_user: str, owner: str) -> dict:
    prefix = storage.photo_prefix(hashed_user, photo.photo_id)
    return {
        "photoId": photo.photo_id,
        "isMain": photo.is_main,
        "createdAt": photo.created_at.isoformat(),
        "urls": {
            size: sign_photo_url(storage.variant_key(prefix, f"clear_{size}"), owner)
            for size in ("thumb", "card", "full")
        },
    }


def _require_user(cur, user_id: str, *, lock: bool) -> repository.UserRow:
    user = repository.get_user(cur, user_id, lock=lock)
    if user is None:
        raise ApiError(404, "user_not_found")
    return user


def _require_photo(cur, user_id: str, photo_id: str) -> repository.PhotoRow:
    photo = repository.get_photo(cur, user_id, photo_id)
    if photo is None:
        raise ApiError(404, "not_found")
    return photo


def _cleanup_best_effort(bucket: str, hashed_user: str, photo_ids: list[str]) -> None:
    """Remove stored objects after the database change is committed."""
    try:
        keys: list[str] = []
        for photo_id in photo_ids:
            keys.append(storage.incoming_key(hashed_user, photo_id))
            for prefix in (
                storage.photo_prefix(hashed_user, photo_id),
                storage.main_prefix(hashed_user, photo_id),
            ):
                keys.extend(storage.variant_key(prefix, name) for name in storage.VARIANT_NAMES)
        storage.delete_keys(_get_s3_client(), bucket, keys)
    except Exception as error:
        logger.error(
            "photo_object_cleanup_failed",
            extra={"photo_ids": photo_ids, "error": str(error)},
        )


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------


def _handle_create(user_id: str) -> dict:
    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=True)
        bucket, _ = _bucket_for(user.sex)
        timed_out = repository.expire_stale_processing(cur, user_id)
        repository.purge_abandoned(cur, user_id)
        if repository.count_active(cur, user_id) >= repository.MAX_PHOTOS:
            raise ApiError(409, "photo_limit_reached", max=repository.MAX_PHOTOS)
        photo_id = str(uuid.uuid4())
        repository.insert_pending(cur, user_id, photo_id)

    hashed_user = storage.user_hash(user_id)
    if timed_out:
        _cleanup_best_effort(bucket, hashed_user, timed_out)
    key = storage.incoming_key(hashed_user, photo_id)
    post = _get_s3_client().generate_presigned_post(
        Bucket=bucket,
        Key=key,
        Fields={
            "Content-Type": _UPLOAD_CONTENT_TYPE,
            "x-amz-server-side-encryption": storage.SERVER_SIDE_ENCRYPTION,
        },
        Conditions=[
            ["content-length-range", 1, _MAX_UPLOAD_BYTES],
            {"Content-Type": _UPLOAD_CONTENT_TYPE},
            {"x-amz-server-side-encryption": storage.SERVER_SIDE_ENCRYPTION},
        ],
        ExpiresIn=_PRESIGN_EXPIRES_IN,
    )
    expires_at = (datetime.now(tz=timezone.utc) + timedelta(seconds=_PRESIGN_EXPIRES_IN)).isoformat()
    logger.info("photo_presigned", extra={"user_id": user_id, "photo_id": photo_id})
    return _json_response(
        201,
        {
            "photoId": photo_id,
            "upload": {"url": post["url"], "fields": post["fields"]},
            "maxBytes": _MAX_UPLOAD_BYTES,
            "expiresAt": expires_at,
        },
    )


def _handle_complete(user_id: str, photo_id: str) -> dict:
    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=True)
        bucket, _ = _bucket_for(user.sex)
        photo = _require_photo(cur, user_id, photo_id)
        started = False
        if photo.status == "pending":
            started = repository.start_processing(cur, user_id, photo_id)
            if not user.profile_complete_verified:
                repository.clear_avatar(cur, user_id)
        elif photo.status == "processing":
            repository.expire_stale_processing(cur, user_id, photo_id)
        current = repository.get_photo(cur, user_id, photo_id)

    if started:
        try:
            _get_lambda_client().invoke(
                FunctionName=_PHOTOS_FUNCTION_NAME,
                InvocationType="Event",
                Payload=json.dumps(
                    {"action": _PROCESS_ACTION, "user_id": user_id, "photo_id": photo_id, "bucket": bucket}
                ).encode(),
            )
        except Exception as error:
            logger.error("photo_processing_invoke_failed", extra={"photo_id": photo_id, "error": str(error)})
            with _transaction(user_id) as cur:
                repository.revert_to_pending(cur, user_id, photo_id)
            return _json_response(503, {"error": "processing_unavailable"})

    if current.status == "processing":
        return _json_response(202, {"status": "processing"})
    return _json_response(200, _status_body(current))


def _status_body(photo: repository.PhotoRow) -> dict:
    body: dict = {"status": photo.status}
    if photo.error:
        body["error"] = photo.error
    return body


def _handle_status(user_id: str, photo_id: str) -> dict:
    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=False)
        bucket, owner = _bucket_for(user.sex)
        _require_photo(cur, user_id, photo_id)
        timed_out = repository.expire_stale_processing(cur, user_id, photo_id)
        photo = _require_photo(cur, user_id, photo_id)

    hashed_user = storage.user_hash(user_id)
    if timed_out:
        _cleanup_best_effort(bucket, hashed_user, timed_out)
    body = _status_body(photo)
    if photo.status == "ready":
        body["photo"] = _photo_view(photo, hashed_user, owner)
    return _json_response(200, body)


def _handle_list(user_id: str) -> dict:
    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=False)
        _, owner = _bucket_for(user.sex)
        photos = repository.list_ready(cur, user_id)
    hashed_user = storage.user_hash(user_id)
    return _json_response(200, {"photos": [_photo_view(p, hashed_user, owner) for p in photos]})


def _handle_delete_one(user_id: str, photo_id: str) -> dict:
    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=True)
        bucket, _ = _bucket_for(user.sex)
        photo = _require_photo(cur, user_id, photo_id)
        hashed_user = storage.user_hash(user_id)
        successor = None
        if photo.is_main:
            successor = repository.oldest_ready_excluding(cur, user_id, photo_id)
            if successor:
                storage.copy_to_main(_get_s3_client(), bucket, hashed_user, successor)
        repository.delete_photo(cur, user_id, photo_id)
        if successor:
            repository.switch_main(cur, user_id, successor)

    _cleanup_best_effort(bucket, hashed_user, [photo_id])
    return _json_response(204)


def _handle_delete_all(user_id: str) -> dict:
    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=True)
        bucket, _ = _bucket_for(user.sex)
        photo_ids = repository.delete_all(cur, user_id)

    _cleanup_best_effort(bucket, storage.user_hash(user_id), photo_ids)
    return _json_response(204)


def _handle_set_main(user_id: str, photo_id: str) -> dict:
    s3 = _get_s3_client()
    hashed_user = storage.user_hash(user_id)

    with _transaction(user_id) as cur:
        user = _require_user(cur, user_id, lock=False)
        bucket, owner = _bucket_for(user.sex)
        photo = _require_photo(cur, user_id, photo_id)
        if photo.status != "ready":
            raise ApiError(409, "photo_not_ready")
        if photo.is_main:
            return _json_response(200, {"photo": _photo_view(photo, hashed_user, owner)})

    try:
        storage.copy_to_main(s3, bucket, hashed_user, photo_id)
        with _transaction(user_id) as cur:
            _require_user(cur, user_id, lock=True)
            previous_main = repository.main_photo_id(cur, user_id)
            if not repository.switch_main(cur, user_id, photo_id):
                raise ApiError(409, "photo_not_ready")
    except Exception:
        # The old main photo and its folder are untouched; only the half-made
        # copy of the new one has to go.
        try:
            storage.delete_main_folder(s3, bucket, hashed_user, photo_id)
        except Exception as cleanup_error:
            logger.error(
                "photo_main_copy_cleanup_failed",
                extra={"photo_id": photo_id, "error": str(cleanup_error)},
            )
        raise

    if previous_main and previous_main != photo_id:
        try:
            storage.delete_main_folder(s3, bucket, hashed_user, previous_main)
        except Exception as error:
            logger.error(
                "photo_previous_main_cleanup_failed",
                extra={"photo_id": previous_main, "error": str(error)},
            )
    with _transaction(user_id) as cur:
        main = _require_photo(cur, user_id, photo_id)
    return _json_response(200, {"photo": _photo_view(main, hashed_user, owner)})


def _settings_body(settings: repository.PhotoSettings) -> dict:
    return {
        "public_photos_visible": settings.public_photos_visible,
        "friends_photos_visible": settings.friends_photos_visible,
        "avatar_key": settings.avatar_key,
        "avatar_active": settings.avatar_active,
    }


def _handle_get_settings(user_id: str, _body: object = None) -> dict:
    with _transaction(user_id) as cur:
        context = repository.get_settings_context(cur, user_id)
        if context is None:
            raise ApiError(404, "user_not_found")
    return _json_response(200, _settings_body(context.settings))


def _handle_patch_settings(user_id: str, raw_body: str | None) -> dict:
    try:
        patch = settings_rules.parse_patch(json.loads(raw_body) if raw_body else None)
        with _transaction(user_id) as cur:
            context = repository.get_settings_context(cur, user_id, lock=True)
            if context is None:
                raise ApiError(404, "user_not_found")
            decision = settings_rules.decide(
                context.settings,
                patch,
                registration=not context.profile_complete_verified,
                allowed_avatar_keys=(
                    _allowed_avatar_keys(context.sex) if "avatar_key" in patch else frozenset()
                ),
            )
            repository.update_settings(cur, user_id, decision.settings)
            if decision.clear_grants:
                repository.delete_grants(cur, user_id)
            deleted_photo_ids: list[str] = []
            if decision.delete_photos:
                bucket, _ = _bucket_for(context.sex)
                deleted_photo_ids = repository.delete_all(cur, user_id)
    except json.JSONDecodeError:
        raise ApiError(400, "invalid_json") from None
    except settings_rules.SettingsRejected as rejected:
        raise ApiError(rejected.status_code, rejected.body.pop("error"), **rejected.body) from None

    # The database change is committed; removing the files is best effort, and
    # whatever is left over is swept by the cleanup of story 16.F7.1.
    if deleted_photo_ids:
        _cleanup_best_effort(bucket, storage.user_hash(user_id), deleted_photo_ids)
    return _json_response(200, _settings_body(decision.settings))


def _allowed_avatar_keys(sex: str | None) -> frozenset[str]:
    return ALLOWED_AVATAR_KEYS_MALE if _bucket_for(sex)[1] == "male" else ALLOWED_AVATAR_KEYS_FEMALE


# ---------------------------------------------------------------------------
# Routing and entrypoints
# ---------------------------------------------------------------------------


def _dispatch(event: dict, user_id: str) -> dict:
    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "").upper()
    if http.get("path", "") == _SETTINGS_PATH:
        settings_routes = {"GET": _handle_get_settings, "PATCH": _handle_patch_settings}
        handle = settings_routes.get(method)
        return handle(user_id, event.get("body")) if handle else _json_response(404, {"error": "not_found"})
    match = _GALLERY_PATH.match(http.get("path", ""))
    if match is None:
        return _json_response(404, {"error": "not_found"})

    raw_id, suffix = match.group("photo_id"), match.group("suffix")
    if raw_id is None:
        routes = {"POST": _handle_create, "GET": _handle_list, "DELETE": _handle_delete_all}
        handle = routes.get(method)
        return handle(user_id) if handle else _json_response(404, {"error": "not_found"})

    routes = {
        ("POST", "/complete"): _handle_complete,
        ("PUT", "/main"): _handle_set_main,
        ("GET", None): _handle_status,
        ("DELETE", None): _handle_delete_one,
    }
    handle = routes.get((method, suffix))
    if handle is None:
        return _json_response(404, {"error": "not_found"})
    return handle(user_id, _parse_photo_id(raw_id))


@with_edge_secret
def _handle_http(event: dict, context: object) -> dict:
    try:
        user_id = event["requestContext"]["authorizer"]["jwt"]["claims"]["sub"]
    except (KeyError, TypeError):
        logger.error("jwt_claims_missing")
        return _json_response(401, {"error": "unauthorized"})
    try:
        return _dispatch(event, user_id)
    except ApiError as error:
        return _json_response(error.status_code, error.body)


def _handle_process(event: dict) -> dict:
    status = processing.process_photo(
        _transaction,
        _get_s3_client(),
        event["bucket"],
        event["user_id"],
        event["photo_id"],
        logger,
        source_key=event.get("source_key"),
        prefer_main=bool(event.get("prefer_main")),
    )
    return {"status": status}


def handler(event: dict, context: object) -> dict:
    if event.get("action") == _PROCESS_ACTION:
        return _handle_process(event)
    return _handle_http(event, context)
