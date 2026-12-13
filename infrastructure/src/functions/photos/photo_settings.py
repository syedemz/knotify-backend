"""Rules for PATCH /v1/profile/photo-settings, as one pure function.

No I/O here: the handler reads the user's current state, calls `decide`, and
applies the returned decision inside one transaction. Keeping the rules apart
from the SQL is what lets a table of transitions cover all of them.

Rules (phase 16 PRD, story 16.F2.4):
  - `avatar_key` must be in the allowed set for the stored sex.
  - During registration (`profile_complete_verified = false`) choosing an
    avatar also activates it, and activating it deletes all uploaded photos.
  - Activating the avatar requires an avatar, sets both visibility fields to
    false and removes every per-friend grant.
  - Asking for a visibility field to be true while the avatar is active is a
    conflict, whether the avatar was already active or is activated by the
    same request.
  - Turning the avatar off changes nothing else: the chosen avatar is kept, the
    photos (if any) are untouched, both visibility fields stay false.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from photo_repository import PhotoSettings

BOOLEAN_FIELDS = ("public_photos_visible", "friends_photos_visible", "avatar_active")
SETTINGS_FIELDS = (*BOOLEAN_FIELDS, "avatar_key")


class SettingsRejected(Exception):
    """The request breaks a rule; `status_code` and `error` form the response."""

    def __init__(self, status_code: int, error: str, **extra: object) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.body = {"error": error, **extra}


@dataclass(frozen=True)
class Decision:
    settings: PhotoSettings
    clear_grants: bool
    delete_photos: bool


def parse_patch(body: object) -> dict:
    """Keep the known fields of a request body; reject a malformed one."""
    if not isinstance(body, dict):
        raise SettingsRejected(400, "invalid_body")
    patch = {name: body[name] for name in SETTINGS_FIELDS if name in body}
    if not patch:
        raise SettingsRejected(400, "no_valid_fields")
    for name in BOOLEAN_FIELDS:
        if name in patch and not isinstance(patch[name], bool):
            raise SettingsRejected(400, "invalid_field", field=name)
    if "avatar_key" in patch and not isinstance(patch["avatar_key"], str):
        raise SettingsRejected(400, "invalid_field", field="avatar_key")
    return patch


def decide(
    current: PhotoSettings,
    patch: dict,
    *,
    registration: bool,
    allowed_avatar_keys: frozenset[str],
) -> Decision:
    if "avatar_key" in patch and patch["avatar_key"] not in allowed_avatar_keys:
        raise SettingsRejected(400, "invalid_avatar_key")
    avatar_key = patch.get("avatar_key", current.avatar_key)

    chooses_avatar_in_registration = registration and "avatar_key" in patch
    if "avatar_active" in patch:
        avatar_active = patch["avatar_active"]
    elif chooses_avatar_in_registration:
        avatar_active = True
    else:
        avatar_active = current.avatar_active
    if avatar_active and avatar_key is None:
        raise SettingsRejected(409, "avatar_required")

    public_visible = patch.get("public_photos_visible", current.public_photos_visible)
    friends_visible = patch.get("friends_photos_visible", current.friends_photos_visible)
    activated_now = avatar_active and (
        patch.get("avatar_active") is True or chooses_avatar_in_registration
    )
    if avatar_active:
        if patch.get("public_photos_visible") or patch.get("friends_photos_visible"):
            raise SettingsRejected(409, "avatar_active")
        public_visible = friends_visible = False

    return Decision(
        settings=replace(
            current,
            public_photos_visible=public_visible,
            friends_photos_visible=friends_visible,
            avatar_key=avatar_key,
            avatar_active=avatar_active,
        ),
        clear_grants=activated_now,
        delete_photos=activated_now and registration,
    )
