"""user_photos / users SQL for the photo gallery.

Every function takes an open cursor inside a transaction that already carries
the caller's RLS context. Functions that change several rows rely on the caller
having locked the `users` row first (`lock_user`); that lock is what serialises
two requests of the same user.
"""

from __future__ import annotations

from dataclasses import dataclass

MAX_PHOTOS = 6
PENDING_TTL = "1 hour"
PROCESSING_TIMEOUT_SECONDS = 60
FAILED_RETENTION = "1 day"

ERROR_INVALID_IMAGE = "invalid_image"
ERROR_UPLOAD_MISSING = "upload_missing"
ERROR_PROCESSING_TIMEOUT = "processing_timeout"
ERROR_PROCESSING_FAILED = "processing_failed"


@dataclass(frozen=True)
class UserRow:
    sex: str | None
    profile_complete_verified: bool


@dataclass(frozen=True)
class PhotoRow:
    photo_id: str
    status: str
    is_main: bool
    created_at: object
    error: str | None


@dataclass(frozen=True)
class PhotoSettings:
    """The four privacy fields of `users` that /v1/profile/photo-settings exposes."""

    public_photos_visible: bool
    friends_photos_visible: bool
    avatar_key: str | None
    avatar_active: bool


@dataclass(frozen=True)
class SettingsContext:
    sex: str | None
    profile_complete_verified: bool
    settings: PhotoSettings


_PHOTO_COLUMNS = "photo_id::text, status, is_main, created_at, error"


def _photo(row) -> PhotoRow:
    return PhotoRow(*row)


def get_user(cur, user_id: str, *, lock: bool = False) -> UserRow | None:
    """Read the caller's row; `lock=True` takes the row lock that serialises
    all photo changes of one user."""
    cur.execute(
        "SELECT sex, profile_complete_verified FROM users "
        "WHERE user_id = %s::uuid AND deleted_at IS NULL"
        + (" FOR UPDATE" if lock else ""),
        (user_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return UserRow(sex=row[0], profile_complete_verified=bool(row[1]))


def get_settings_context(cur, user_id: str, *, lock: bool = False) -> SettingsContext | None:
    cur.execute(
        "SELECT sex, profile_complete_verified, public_photos_visible, "
        "friends_photos_visible, chosen_profile_avatar, avatar_active FROM users "
        "WHERE user_id = %s::uuid AND deleted_at IS NULL"
        + (" FOR UPDATE" if lock else ""),
        (user_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return SettingsContext(
        sex=row[0],
        profile_complete_verified=bool(row[1]),
        settings=PhotoSettings(
            public_photos_visible=row[2],
            friends_photos_visible=row[3],
            avatar_key=row[4],
            avatar_active=row[5],
        ),
    )


def update_settings(cur, user_id: str, settings: PhotoSettings) -> None:
    cur.execute(
        "UPDATE users SET public_photos_visible = %s, friends_photos_visible = %s, "
        "chosen_profile_avatar = %s, avatar_active = %s, updated_at = NOW() "
        "WHERE user_id = %s::uuid",
        (
            settings.public_photos_visible,
            settings.friends_photos_visible,
            settings.avatar_key,
            settings.avatar_active,
            user_id,
        ),
    )


def delete_grants(cur, user_id: str) -> None:
    """Remove every grant the owner has given to a friend."""
    cur.execute("DELETE FROM photo_access_grants WHERE owner_id = %s::uuid", (user_id,))


def clear_avatar(cur, user_id: str) -> None:
    cur.execute(
        "UPDATE users SET chosen_profile_avatar = NULL, avatar_active = false "
        "WHERE user_id = %s::uuid",
        (user_id,),
    )


def expire_stale_processing(
    cur, user_id: str, photo_id: str | None = None
) -> list[str]:
    """Fail photos stuck in `processing` past the budget; return their ids."""
    cur.execute(
        "UPDATE user_photos SET status = 'failed', error = %s "
        "WHERE user_id = %s::uuid AND status = 'processing' "
        "AND processing_started_at < now() - make_interval(secs => %s) "
        "AND (%s::uuid IS NULL OR photo_id = %s::uuid) "
        "RETURNING photo_id::text",
        (ERROR_PROCESSING_TIMEOUT, user_id, PROCESSING_TIMEOUT_SECONDS, photo_id, photo_id),
    )
    return [row[0] for row in cur.fetchall()]


def purge_abandoned(cur, user_id: str) -> None:
    """Drop pending rows nobody completed and failed rows nobody dismissed."""
    cur.execute(
        "DELETE FROM user_photos WHERE user_id = %s::uuid AND "
        "((status = 'pending' AND created_at < now() - %s::interval) "
        "OR (status = 'failed' AND created_at < now() - %s::interval))",
        (user_id, PENDING_TTL, FAILED_RETENTION),
    )


def count_active(cur, user_id: str) -> int:
    cur.execute(
        "SELECT count(*) FROM user_photos WHERE user_id = %s::uuid AND "
        "(status IN ('ready', 'processing') "
        "OR (status = 'pending' AND created_at >= now() - %s::interval))",
        (user_id, PENDING_TTL),
    )
    return cur.fetchone()[0]


def insert_pending(cur, user_id: str, photo_id: str) -> None:
    cur.execute(
        "INSERT INTO user_photos (photo_id, user_id) VALUES (%s::uuid, %s::uuid)",
        (photo_id, user_id),
    )


def get_photo(cur, user_id: str, photo_id: str) -> PhotoRow | None:
    cur.execute(
        f"SELECT {_PHOTO_COLUMNS} FROM user_photos "
        "WHERE photo_id = %s::uuid AND user_id = %s::uuid",
        (photo_id, user_id),
    )
    row = cur.fetchone()
    return _photo(row) if row else None


def list_ready(cur, user_id: str) -> list[PhotoRow]:
    cur.execute(
        f"SELECT {_PHOTO_COLUMNS} FROM user_photos "
        "WHERE user_id = %s::uuid AND status = 'ready' "
        "ORDER BY is_main DESC, created_at, photo_id",
        (user_id,),
    )
    return [_photo(row) for row in cur.fetchall()]


def start_processing(cur, user_id: str, photo_id: str) -> bool:
    cur.execute(
        "UPDATE user_photos SET status = 'processing', processing_started_at = now() "
        "WHERE photo_id = %s::uuid AND user_id = %s::uuid AND status = 'pending'",
        (photo_id, user_id),
    )
    return cur.rowcount == 1


def revert_to_pending(cur, user_id: str, photo_id: str) -> None:
    cur.execute(
        "UPDATE user_photos SET status = 'pending', processing_started_at = NULL "
        "WHERE photo_id = %s::uuid AND user_id = %s::uuid AND status = 'processing'",
        (photo_id, user_id),
    )


def mark_failed(cur, user_id: str, photo_id: str, error: str) -> bool:
    cur.execute(
        "UPDATE user_photos SET status = 'failed', error = %s "
        "WHERE photo_id = %s::uuid AND user_id = %s::uuid "
        "AND status IN ('pending', 'processing')",
        (error, photo_id, user_id),
    )
    return cur.rowcount == 1


def main_photo_id(cur, user_id: str) -> str | None:
    cur.execute(
        "SELECT photo_id::text FROM user_photos WHERE user_id = %s::uuid AND is_main",
        (user_id,),
    )
    row = cur.fetchone()
    return row[0] if row else None


def mark_ready(
    cur, user_id: str, photo_id: str, is_main: bool, *, replace_main: bool = False
) -> bool:
    """Mark a `processing` photo ready. With `replace_main`, the current main
    photo (if any) is demoted in the same transaction, but only when this photo
    is still `processing` so a vanished row never costs the user their main."""
    if is_main and replace_main:
        cur.execute(
            "UPDATE user_photos SET is_main = false WHERE user_id = %s::uuid AND is_main "
            "AND EXISTS (SELECT 1 FROM user_photos WHERE photo_id = %s::uuid "
            "AND user_id = %s::uuid AND status = 'processing')",
            (user_id, photo_id, user_id),
        )
    cur.execute(
        "UPDATE user_photos SET status = 'ready', is_main = %s "
        "WHERE photo_id = %s::uuid AND user_id = %s::uuid AND status = 'processing'",
        (is_main, photo_id, user_id),
    )
    return cur.rowcount == 1


def switch_main(cur, user_id: str, new_photo_id: str) -> bool:
    """Make `new_photo_id` the only main photo; False if it is not ready."""
    cur.execute(
        "UPDATE user_photos SET is_main = false WHERE user_id = %s::uuid AND is_main",
        (user_id,),
    )
    cur.execute(
        "UPDATE user_photos SET is_main = true "
        "WHERE photo_id = %s::uuid AND user_id = %s::uuid AND status = 'ready'",
        (new_photo_id, user_id),
    )
    return cur.rowcount == 1


def oldest_ready_excluding(cur, user_id: str, excluded_photo_id: str) -> str | None:
    cur.execute(
        "SELECT photo_id::text FROM user_photos "
        "WHERE user_id = %s::uuid AND status = 'ready' AND photo_id <> %s::uuid "
        "ORDER BY created_at, photo_id LIMIT 1",
        (user_id, excluded_photo_id),
    )
    row = cur.fetchone()
    return row[0] if row else None


def delete_photo(cur, user_id: str, photo_id: str) -> bool:
    cur.execute(
        "DELETE FROM user_photos WHERE photo_id = %s::uuid AND user_id = %s::uuid",
        (photo_id, user_id),
    )
    return cur.rowcount == 1


def delete_all(cur, user_id: str) -> list[str]:
    cur.execute(
        "DELETE FROM user_photos WHERE user_id = %s::uuid RETURNING photo_id::text",
        (user_id,),
    )
    return [row[0] for row in cur.fetchall()]
