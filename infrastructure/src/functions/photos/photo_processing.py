"""Background processing of one uploaded photo.

Runs in the same Lambda as the API, started by an asynchronous self-invoke
from `POST /v1/profile/gallery/{photoId}/complete`. Budget: 50 s, Lambda
timeout 60 s.

Steps: read the original, make the five WebP files, write them, mark the row
`ready` (the user's first ready photo also becomes main and is copied to
`MainProfilePic/` in the same step), delete the original.

Known failures (bad image, no upload) end in status `failed` with a reason and
no objects left behind. Unexpected failures do the same and then re-raise, so
the Lambda Errors alarm sees them.
"""

from __future__ import annotations

import time

import photo_repository as repository
import photo_storage as storage
from knotify_image.photo_variants import InvalidImage, make_variants


def process_photo(
    transaction,
    s3,
    bucket: str,
    user_id: str,
    photo_id: str,
    logger,
    *,
    source_key: str | None = None,
    prefer_main: bool = False,
) -> str:
    """Process one photo; returns the final status (`ready`, `failed`, `abandoned`).

    `source_key` is the original to read and delete; it defaults to the gallery
    upload under `Incoming/`. The legacy import (story 16.F2.4) passes the flat
    JPEG key the released app uploaded. `prefer_main` makes this photo the main
    photo even when another one finished first (the first legacy key).
    """
    started = time.monotonic()
    hashed_user = storage.user_hash(user_id)
    source_key = source_key or storage.incoming_key(hashed_user, photo_id)
    try:
        original = storage.read_incoming(s3, bucket, source_key)
        variants = make_variants(original)
        del original
        storage.write_variants(s3, bucket, hashed_user, photo_id, variants)
    except storage.UploadMissing:
        return _fail(transaction, s3, bucket, user_id, photo_id, repository.ERROR_UPLOAD_MISSING, logger)
    except InvalidImage:
        return _fail(transaction, s3, bucket, user_id, photo_id, repository.ERROR_INVALID_IMAGE, logger)
    except Exception:
        _fail(transaction, s3, bucket, user_id, photo_id, repository.ERROR_PROCESSING_FAILED, logger)
        raise

    try:
        marked_ready, replaced_main = _mark_ready(
            transaction, s3, bucket, hashed_user, user_id, photo_id, prefer_main
        )
    except Exception:
        _fail(transaction, s3, bucket, user_id, photo_id, repository.ERROR_PROCESSING_FAILED, logger)
        raise

    if not marked_ready:
        storage.delete_photo_objects(s3, bucket, hashed_user, photo_id)
        logger.warning("photo_processing_abandoned", extra={"photo_id": photo_id})
        return "abandoned"

    if replaced_main:
        _delete_replaced_main(s3, bucket, hashed_user, replaced_main, logger)
    _delete_original(s3, bucket, source_key, photo_id, logger)
    logger.info(
        "photo_processing_ready",
        extra={"photo_id": photo_id, "duration_ms": int((time.monotonic() - started) * 1000)},
    )
    return "ready"


def _mark_ready(
    transaction, s3, bucket: str, hashed_user: str, user_id: str, photo_id: str, prefer_main: bool
) -> tuple[bool, str | None]:
    """Return (marked, replaced_main_id).

    `marked` is False when the row is gone or no longer `processing` (deleted,
    timed out). `replaced_main_id` is the main photo this one took over from,
    whose `MainProfilePic/` folder the caller removes after the commit.
    """
    with transaction(user_id) as cur:
        if repository.get_user(cur, user_id, lock=True) is None:
            return False, None
        current_main = repository.main_photo_id(cur, user_id)
        becomes_main = current_main is None or prefer_main
        if becomes_main:
            storage.copy_to_main(s3, bucket, hashed_user, photo_id)
        marked = repository.mark_ready(
            cur, user_id, photo_id, becomes_main, replace_main=prefer_main
        )
        replaced = current_main if marked and prefer_main else None
        return marked, replaced


def _fail(transaction, s3, bucket: str, user_id: str, photo_id: str, error: str, logger) -> str:
    with transaction(user_id) as cur:
        repository.mark_failed(cur, user_id, photo_id, error)
    storage.delete_photo_objects(s3, bucket, storage.user_hash(user_id), photo_id)
    logger.warning("photo_processing_failed", extra={"photo_id": photo_id, "error": error})
    return "failed"


def _delete_replaced_main(s3, bucket: str, hashed_user: str, photo_id: str, logger) -> None:
    try:
        storage.delete_main_folder(s3, bucket, hashed_user, photo_id)
    except Exception as error:
        logger.error(
            "photo_previous_main_cleanup_failed", extra={"photo_id": photo_id, "error": str(error)}
        )


def _delete_original(s3, bucket: str, source_key: str, photo_id: str, logger) -> None:
    try:
        storage.delete_keys(s3, bucket, [source_key])
    except Exception as error:
        # The bucket expires `Incoming/` after one day, so a missed delete is
        # not a user-visible failure. (A legacy original sits outside `Incoming/`
        # and is not expired by that rule.)
        logger.warning(
            "photo_incoming_delete_failed", extra={"photo_id": photo_id, "error": str(error)}
        )
