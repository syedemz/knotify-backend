"""
The one place that decides whether a viewer sees a clear photo, a blurred photo,
an avatar or the default picture (story 16.F2.6, phase 16).

No other file may decide this. Endpoints load rows with `load_owner_rows`, call
`resolve_display_photos` and merge the returned fragment into their response.

The rules are the tables in the phase 16 PRD (context_summary):

  Tier of a surface (chosen by the SERVER, never by the client):
    PUBLIC  deck, search, username lookup, bookmarks, blocked list, friend
            requests; also bell notifications from non-friends
    FRIEND  friends list, message list, chat header, friend profile; also bell
            notifications from current friends
    SELF    the caller's own profile

  Resolution for PUBLIC and FRIEND, first match wins:
    1. avatar_active AND a valid avatar chosen -> avatar
    2. no ready main photo                      -> default
    3. PUBLIC: clear if public_photos_visible, else blurred
    4. FRIEND: clear if public_photos_visible OR friends_photos_visible OR a
               grant owner -> viewer exists, else blurred
  SELF: a ready photo is always clear; otherwise rule 1 / default.
  `gallery` is present only when the result is a CLEAR photo at tier FRIEND or
  SELF. Otherwise the key is absent, not empty.

Fail closed: an unknown tier, a missing or malformed field, a missing sex, a
failed query or any exception resolves to `{"kind": "default"}`. Never to a
clear photo.

Structure
---------
  decide()                pure, no I/O: plain inputs -> `Decision`
  Decision.variant        "blur_" or "clear_": the only thing the key builder
                          reads, so a blurred decision cannot produce a clear_
                          key
  build_display_photo()   Decision -> response dict (URLs signed here)
  load_owner_rows()       one query for many owners, live from users +
                          user_photos + photo_access_grants (never deck_view)
  resolve_display_photos  batch entry point for endpoints

Signed URL expiry is bucketed: rounded up to the next 15-minute boundary and at
least 45 minutes away, so the URL for a photo is byte-identical for the whole
window and client / CDN caches can reuse it. A URL is valid for 45 to 60
minutes. RSA PKCS#1 v1.5 signing is deterministic, so equal path + equal
expiry gives an equal URL.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Iterable, Mapping

from knotify_obs._sign_url import sign_photo_url
from knotify_obs.reference_enums import (
    ALLOWED_AVATAR_KEYS_FEMALE,
    ALLOWED_AVATAR_KEYS_MALE,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------


class Tier(str, Enum):
    PUBLIC = "PUBLIC"
    FRIEND = "FRIEND"
    SELF = "SELF"


class Kind(str, Enum):
    AVATAR = "avatar"
    PHOTO = "photo"
    DEFAULT = "default"


# Variant file prefixes. A Decision carries one of these; the key builder takes
# it from the Decision. There is no boolean "clear" anywhere in the builder.
BLUR = "blur_"
CLEAR = "clear_"

_SIZES_BY_VARIANT: dict[str, tuple[str, ...]] = {
    BLUR: ("thumb", "card"),
    CLEAR: ("thumb", "card", "full"),
}

_ALL_AVATAR_KEYS = ALLOWED_AVATAR_KEYS_MALE | ALLOWED_AVATAR_KEYS_FEMALE

DEFAULT_DISPLAY_PHOTO: dict = {"kind": Kind.DEFAULT.value}

# ---------------------------------------------------------------------------
# Expiry bucketing
# ---------------------------------------------------------------------------

EXPIRY_BUCKET_SECONDS = 15 * 60
MIN_VALIDITY_SECONDS = 45 * 60


def bucketed_expiry(now_epoch: int) -> int:
    """First 15-minute boundary at least 45 minutes after `now_epoch`.

    The result is therefore between 45 and 60 minutes away, and is the same
    number for every call inside one 15-minute window.
    """
    earliest = now_epoch + MIN_VALIDITY_SECONDS
    return -(-earliest // EXPIRY_BUCKET_SECONDS) * EXPIRY_BUCKET_SECONDS


def _iso_utc(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# The decision (pure)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    """What a viewer is allowed to see. Built only by `decide`."""

    kind: Kind
    variant: str | None = None  # BLUR or CLEAR, only for Kind.PHOTO
    gallery: bool = False
    avatar_key: str | None = None  # only for Kind.AVATAR

    def __post_init__(self) -> None:
        if self.kind is Kind.PHOTO:
            if self.variant not in _SIZES_BY_VARIANT:
                raise ValueError(f"photo decision needs a known variant, got {self.variant!r}")
            if self.gallery and self.variant != CLEAR:
                raise ValueError("a gallery is only ever allowed together with a clear photo")
            if self.avatar_key is not None:
                raise ValueError("photo decision cannot carry an avatar key")
        else:
            if self.variant is not None or self.gallery:
                raise ValueError("only a photo decision has a variant or a gallery")
            if (self.kind is Kind.AVATAR) != (self.avatar_key is not None):
                raise ValueError("an avatar key belongs to avatar decisions, and only to them")


_DEFAULT = Decision(Kind.DEFAULT)


def decide(
    *,
    tier: object,
    public_photos_visible: object,
    friends_photos_visible: object,
    avatar_active: object,
    avatar_key: object,
    has_ready_photo: object,
    viewer_has_grant: object,
) -> Decision:
    """Apply the visibility tables to plain values. No I/O.

    Any input that is not of the expected type (a NULL, a string where a bool
    is expected, an unknown tier) makes the answer `default`.
    """
    try:
        tier_value = Tier(tier)
    except ValueError:
        return _DEFAULT

    flags = (
        public_photos_visible,
        friends_photos_visible,
        avatar_active,
        has_ready_photo,
        viewer_has_grant,
    )
    if any(type(flag) is not bool for flag in flags):
        return _DEFAULT

    # Rule 1 never applies to SELF when a photo exists: own photos are always
    # clear to their owner.
    if tier_value is Tier.SELF and has_ready_photo:
        return Decision(Kind.PHOTO, variant=CLEAR, gallery=True)

    if avatar_active:
        if isinstance(avatar_key, str) and avatar_key in _ALL_AVATAR_KEYS:
            return Decision(Kind.AVATAR, avatar_key=avatar_key)
        # Active but no usable avatar: the owner asked to hide the photos, so
        # do not fall through to them.
        return _DEFAULT

    if not has_ready_photo:
        return _DEFAULT

    if tier_value is Tier.PUBLIC:
        clear = public_photos_visible
        return Decision(Kind.PHOTO, variant=CLEAR if clear else BLUR)

    # FRIEND (SELF without a photo returned above)
    clear = public_photos_visible or friends_photos_visible or viewer_has_grant
    if clear:
        return Decision(Kind.PHOTO, variant=CLEAR, gallery=True)
    return Decision(Kind.PHOTO, variant=BLUR)


# ---------------------------------------------------------------------------
# Live data (SQL)
# ---------------------------------------------------------------------------

# Column order is the contract with `OwnerData.from_row`.
VISIBILITY_COLUMNS_SQL = """
    u.user_id::text,
    u.sex,
    u.public_photos_visible,
    u.friends_photos_visible,
    u.avatar_active,
    u.chosen_profile_avatar,
    mp.photo_id::text AS main_photo_id,
    EXISTS (
        SELECT 1 FROM photo_access_grants g
        WHERE g.owner_id = u.user_id AND g.viewer_id = %(viewer_id)s::uuid
    ) AS viewer_has_grant
"""

VISIBILITY_JOINS_SQL = """
    FROM users u
    LEFT JOIN user_photos mp
           ON mp.user_id = u.user_id AND mp.is_main AND mp.status = 'ready'
"""

# Parameters: owner_ids (list of uuid strings), viewer_id (uuid string).
# Soft-deleted owners are not returned (-> default). Reads `users`, never
# `deck_view`, so a hidden photo is hidden at once, not after the next refresh.
VISIBILITY_SELECT_SQL = (
    "SELECT"
    + VISIBILITY_COLUMNS_SQL
    + VISIBILITY_JOINS_SQL
    + "WHERE u.user_id = ANY(%(owner_ids)s::uuid[]) AND u.deleted_at IS NULL"
)

# Parameters: owner_ids. Every ready photo, main first.
GALLERY_SELECT_SQL = """
SELECT user_id::text, photo_id::text, is_main
FROM user_photos
WHERE user_id = ANY(%(owner_ids)s::uuid[]) AND status = 'ready'
ORDER BY user_id, is_main DESC, created_at, photo_id
"""


@dataclass(frozen=True)
class OwnerData:
    """Everything the resolver needs to know about one photo owner."""

    owner_id: str
    sex: object
    public_photos_visible: object
    friends_photos_visible: object
    avatar_active: object
    avatar_key: object
    main_photo_id: str | None
    viewer_has_grant: object

    @classmethod
    def from_row(cls, row: Iterable) -> "OwnerData":
        return cls(*row)


def load_owner_rows(cur, owner_ids: Iterable[str], viewer_id: str) -> dict[str, OwnerData]:
    """One query for all owners. Owners that are missing or deleted are absent."""
    ids = sorted({str(owner_id) for owner_id in owner_ids})
    if not ids:
        return {}
    cur.execute(VISIBILITY_SELECT_SQL, {"owner_ids": ids, "viewer_id": viewer_id})
    owners = (OwnerData.from_row(row) for row in cur.fetchall())
    return {owner.owner_id: owner for owner in owners}


def _load_galleries(cur, owner_ids: list[str]) -> dict[str, list[tuple[str, bool]]]:
    cur.execute(GALLERY_SELECT_SQL, {"owner_ids": owner_ids})
    galleries: dict[str, list[tuple[str, bool]]] = {}
    for owner_id, photo_id, is_main in cur.fetchall():
        galleries.setdefault(owner_id, []).append((photo_id, bool(is_main)))
    return galleries


# ---------------------------------------------------------------------------
# Building the response (URLs)
# ---------------------------------------------------------------------------


def user_hash(user_id: str) -> str:
    """Same hash as the upload and processing code uses for the S3 layout."""
    return hashlib.sha256(user_id.encode()).hexdigest()


def _bucket_owner(sex: object) -> str:
    normalised = sex.strip().lower() if isinstance(sex, str) else ""
    if normalised not in ("male", "female"):
        raise ValueError("owner sex is not Male or Female")
    return normalised


def _photo_urls(
    *,
    folder: str,
    owner_id: str,
    photo_id: str,
    variant: str,
    bucket_owner: str,
    expires_epoch: int,
    sign: Callable[..., str],
) -> dict[str, str]:
    """Signed URLs for one photo. The file prefix comes from the decision."""
    base = f"{user_hash(owner_id)}/{folder}/{photo_id}/"
    return {
        size: sign(f"{base}{variant}{size}.webp", bucket_owner, expires_epoch=expires_epoch)
        for size in _SIZES_BY_VARIANT[variant]
    }


def build_display_photo(
    decision: Decision,
    owner: OwnerData,
    *,
    expires_epoch: int,
    sign: Callable[..., str] = sign_photo_url,
) -> dict:
    """Turn a decision into the `display_photo` contract."""
    if decision.kind is Kind.AVATAR:
        return {"kind": Kind.AVATAR.value, "avatar_key": decision.avatar_key}
    if decision.kind is not Kind.PHOTO or not owner.main_photo_id:
        return dict(DEFAULT_DISPLAY_PHOTO)
    bucket_owner = _bucket_owner(owner.sex)
    return {
        "kind": Kind.PHOTO.value,
        "photo_id": owner.main_photo_id,
        "blurred": decision.variant == BLUR,
        "urls": _photo_urls(
            folder="MainProfilePic",
            owner_id=owner.owner_id,
            photo_id=owner.main_photo_id,
            variant=decision.variant,
            bucket_owner=bucket_owner,
            expires_epoch=expires_epoch,
            sign=sign,
        ),
        "expires_at": _iso_utc(expires_epoch),
    }


def build_gallery(
    decision: Decision,
    owner: OwnerData,
    photos: list[tuple[str, bool]],
    *,
    expires_epoch: int,
    sign: Callable[..., str] = sign_photo_url,
) -> list[dict]:
    """Gallery entries (ProfileImages/, clear). Only for a gallery decision."""
    if not (decision.kind is Kind.PHOTO and decision.gallery and decision.variant == CLEAR):
        raise ValueError("gallery requested for a decision that does not allow it")
    bucket_owner = _bucket_owner(owner.sex)
    return [
        {
            "kind": Kind.PHOTO.value,
            "photo_id": photo_id,
            "is_main": is_main,
            "blurred": False,
            "urls": _photo_urls(
                folder="ProfileImages",
                owner_id=owner.owner_id,
                photo_id=photo_id,
                variant=decision.variant,
                bucket_owner=bucket_owner,
                expires_epoch=expires_epoch,
                sign=sign,
            ),
            "expires_at": _iso_utc(expires_epoch),
        }
        for photo_id, is_main in photos
    ]


def decide_for_owner(owner: OwnerData, tier: object) -> Decision:
    return decide(
        tier=tier,
        public_photos_visible=owner.public_photos_visible,
        friends_photos_visible=owner.friends_photos_visible,
        avatar_active=owner.avatar_active,
        avatar_key=owner.avatar_key,
        has_ready_photo=bool(owner.main_photo_id),
        viewer_has_grant=owner.viewer_has_grant,
    )


# ---------------------------------------------------------------------------
# Batch entry point
# ---------------------------------------------------------------------------


def resolve_display_photos(
    cur,
    owner_ids: Iterable[str],
    viewer_id: str,
    tier: object | Mapping[str, object],
    *,
    now_epoch: int | None = None,
    sign: Callable[..., str] = sign_photo_url,
) -> dict[str, dict]:
    """Resolve the photo of many owners for one viewer, in at most two queries.

    `tier` is one tier for all owners, or a mapping owner_id -> tier (bell
    notifications: FRIEND for current friends, PUBLIC for everyone else). An
    owner missing from the mapping gets an unknown tier, so `default`.

    Returns {owner_id: fragment}; the fragment is `{"display_photo": {...}}`
    plus `"gallery": [...]` only when allowed. Endpoints merge it into their
    row. Every requested owner is present in the result.
    """
    wanted = [str(owner_id) for owner_id in owner_ids]
    results: dict[str, dict] = {
        owner_id: {"display_photo": dict(DEFAULT_DISPLAY_PHOTO)} for owner_id in wanted
    }
    if not wanted:
        return results

    try:
        owners = load_owner_rows(cur, wanted, viewer_id)
    except Exception:  # noqa: BLE001 - fail closed on any failure
        logger.exception("photo_visibility_load_failed")
        return results

    expires_epoch = bucketed_expiry(int(time.time()) if now_epoch is None else now_epoch)

    decisions: dict[str, Decision] = {}
    for owner_id in set(wanted):
        owner = owners.get(owner_id)
        if owner is None:
            continue
        try:
            owner_tier = tier.get(owner_id) if isinstance(tier, Mapping) else tier
            decisions[owner_id] = decide_for_owner(owner, owner_tier)
        except Exception:  # noqa: BLE001
            logger.exception("photo_visibility_decide_failed")

    galleries: dict[str, list[tuple[str, bool]]] = {}
    gallery_owner_ids = sorted(owner_id for owner_id, d in decisions.items() if d.gallery)
    if gallery_owner_ids:
        try:
            galleries = _load_galleries(cur, gallery_owner_ids)
        except Exception:  # noqa: BLE001
            logger.exception("photo_visibility_gallery_load_failed")
            gallery_owner_ids = []

    for owner_id, decision in decisions.items():
        owner = owners[owner_id]
        try:
            fragment: dict = {
                "display_photo": build_display_photo(
                    decision, owner, expires_epoch=expires_epoch, sign=sign
                )
            }
            if decision.gallery and owner_id in gallery_owner_ids:
                fragment["gallery"] = build_gallery(
                    decision,
                    owner,
                    galleries.get(owner_id, []),
                    expires_epoch=expires_epoch,
                    sign=sign,
                )
            results[owner_id] = fragment
        except Exception:  # noqa: BLE001 - never a clear photo on failure
            logger.exception("photo_visibility_build_failed")
            results[owner_id] = {"display_photo": dict(DEFAULT_DISPLAY_PHOTO)}
    return results


def attach_display_photos(
    cur,
    rows: list[dict],
    viewer_id: str,
    tier: object | Mapping[str, object],
    *,
    id_key: str = "user_id",
    out_key: str = "display_photo",
) -> None:
    """Add `out_key` (the display_photo only, never a gallery) to every row.

    List surfaces (deck, search, bookmarks, blocked list, username lookup,
    notifications) call this once with all their rows: one batch, no per-row
    query. A row whose id is missing resolves to `default`.
    """
    if not rows:
        return
    resolved = resolve_display_photos(cur, [str(row[id_key]) for row in rows], viewer_id, tier)
    for row in rows:
        fragment = resolved.get(str(row[id_key]))
        row[out_key] = (
            fragment["display_photo"] if fragment else dict(DEFAULT_DISPLAY_PHOTO)
        )
