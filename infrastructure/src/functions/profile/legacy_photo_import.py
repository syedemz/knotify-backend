"""Import of legacy `profile_image_keys` into `user_photos` (story 16.F2.4).

The released app uploads flat JPEGs (`<h>/ProfileImages/<uuid>.jpg`) with a
presigned PUT and saves the keys through PATCH /v1/profile/me. Until the legacy
path is removed (story 16.F7.3) each such key becomes a `user_photos` row in
status `processing`, and the knotify-photos Lambda is invoked asynchronously to
turn the JPEG into the WebP variants and delete it. PATCH itself never waits.

`user_photos.legacy_key` records the key a row came from. A key that already has
a row is skipped, which is what makes repeating the same keys a no-op even
though the JPEG is gone by then.

Every function takes a cursor inside the caller's transaction, which already
holds the lock on the user's `users` row (the PATCH starts with SELECT ... FOR
UPDATE), so the photo-limit check and the inserts cannot race another request.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass

MAX_PHOTOS = 6
_PROCESSING_BUDGET_SECONDS = 60
_PENDING_TTL = "1 hour"


class PhotoLimitReached(Exception):
    """The import would take the user above 6 photos."""


@dataclass(frozen=True)
class ImportJob:
    photo_id: str
    source_key: str
    prefer_main: bool


def is_flat_photo_key(user_id: str, key: str) -> bool:
    """True for `<sha256(user_id)>/ProfileImages/<name>` with no deeper folder.

    The photos Lambda reads and then deletes the key it is given, so a key that
    points into a processed photo's own folder (`.../<photo_id>/clear_full.webp`)
    must never reach it.
    """
    prefix = re.escape(f"{hashlib.sha256(user_id.encode()).hexdigest()}/ProfileImages/")
    return re.fullmatch(prefix + r"[^/]+", key) is not None


def already_imported(cur, user_id: str, keys: list[str]) -> set[str]:
    if not keys:
        return set()
    cur.execute(
        "SELECT legacy_key FROM user_photos WHERE user_id = %s::uuid AND legacy_key = ANY(%s)",
        (user_id, keys),
    )
    return {row[0] for row in cur.fetchall()}


def start_import(cur, user_id: str, new_keys: list[str]) -> list[ImportJob]:
    """Insert one `processing` row per new key, in order; raise at the photo limit.

    The first key becomes the main photo when the user has no other photo yet.
    """
    if not new_keys:
        return []
    cur.execute(
        "SELECT count(*) FILTER (WHERE status = 'ready' "
        "   OR (status = 'processing' AND processing_started_at >= now() - make_interval(secs => %s))), "
        "count(*) FILTER (WHERE status = 'pending' AND created_at >= now() - %s::interval) "
        "FROM user_photos WHERE user_id = %s::uuid",
        (_PROCESSING_BUDGET_SECONDS, _PENDING_TTL, user_id),
    )
    counted, pending = cur.fetchone()
    if counted + pending + len(new_keys) > MAX_PHOTOS:
        raise PhotoLimitReached()

    jobs = []
    for index, key in enumerate(new_keys):
        photo_id = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO user_photos (photo_id, user_id, status, processing_started_at, "
            "created_at, legacy_key) "
            "VALUES (%s::uuid, %s::uuid, 'processing', now(), clock_timestamp(), %s)",
            (photo_id, user_id, key),
        )
        jobs.append(ImportJob(photo_id, key, prefer_main=index == 0 and counted == 0))
    return jobs


def remove_rows(cur, user_id: str, photo_ids: list[str]) -> None:
    """Undo `start_import` when the background processor could not be started."""
    cur.execute(
        "DELETE FROM user_photos WHERE user_id = %s::uuid AND photo_id = ANY(%s::uuid[]) "
        "AND status = 'processing'",
        (user_id, photo_ids),
    )
