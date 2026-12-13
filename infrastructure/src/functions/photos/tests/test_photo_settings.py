# ruff: noqa: F811  (fixtures imported from test_photos_gallery are redefined as test arguments)
"""
Tests for story 16.F2.4 in the knotify-photos Lambda: /v1/profile/photo-settings
and the processing side of the legacy `profile_image_keys` import.

Two layers:
  - `decide` is pure, so every transition of the toggles is one row of a table.
  - The endpoint tests run against a REAL Postgres with the project's migrations
    (as `app_user`), with only AWS faked, like test_photos_gallery.py.
"""

from __future__ import annotations

import uuid

import pytest

from .test_photos_gallery import (  # noqa: F401  (fixtures are registered by import)
    MALE_BUCKET,
    Env,
    env,
    handler_module,
    jpeg_bytes,
    master,
)

SETTINGS = "/v1/profile/photo-settings"
MALE_KEYS = frozenset({"male1", "male2", "male17"})


def _load_rules():
    import photo_settings

    return photo_settings


def _state(public=False, friends=False, key=None, active=False):
    import photo_repository

    return photo_repository.PhotoSettings(public, friends, key, active)


# ---------------------------------------------------------------------------
# Every transition, as a table over the pure rules
# ---------------------------------------------------------------------------

# (id, current, patch, registration, expected state | (status, error), clear_grants, delete_photos)
TRANSITIONS = [
    ("public on", _state(), {"public_photos_visible": True}, False, _state(public=True), False, False),
    ("friends on", _state(), {"friends_photos_visible": True}, False, _state(friends=True), False, False),
    (
        "both off again",
        _state(public=True, friends=True),
        {"public_photos_visible": False, "friends_photos_visible": False},
        False,
        _state(),
        False,
        False,
    ),
    ("choose avatar after registration does not activate", _state(), {"avatar_key": "male1"}, False, _state(key="male1"), False, False),
    ("choose avatar during registration activates and wipes photos", _state(), {"avatar_key": "male2"}, True, _state(key="male2", active=True), True, True),
    (
        "registration avatar with explicit avatar_active false only stores it",
        _state(),
        {"avatar_key": "male2", "avatar_active": False},
        True,
        _state(key="male2"),
        False,
        False,
    ),
    (
        "activate with stored avatar clears visibility and grants, keeps photos",
        _state(public=True, friends=True, key="male1"),
        {"avatar_active": True},
        False,
        _state(key="male1", active=True),
        True,
        False,
    ),
    (
        "choose and activate in one request",
        _state(public=True),
        {"avatar_key": "male17", "avatar_active": True},
        False,
        _state(key="male17", active=True),
        True,
        False,
    ),
    (
        "activate during registration through avatar_active wipes photos too",
        _state(key="male1"),
        {"avatar_active": True},
        True,
        _state(key="male1", active=True),
        True,
        True,
    ),
    ("activate without an avatar", _state(), {"avatar_active": True}, False, (409, "avatar_required"), False, False),
    (
        "turn avatar off keeps the avatar and leaves visibility private",
        _state(key="male1", active=True),
        {"avatar_active": False},
        False,
        _state(key="male1"),
        False,
        False,
    ),
    (
        "turn avatar off and show photos in one request",
        _state(key="male1", active=True),
        {"avatar_active": False, "public_photos_visible": True},
        False,
        _state(public=True, key="male1"),
        False,
        False,
    ),
    ("public on while avatar active", _state(key="male1", active=True), {"public_photos_visible": True}, False, (409, "avatar_active"), False, False),
    ("friends on while avatar active", _state(key="male1", active=True), {"friends_photos_visible": True}, False, (409, "avatar_active"), False, False),
    (
        "activate and ask for public in the same request",
        _state(key="male1"),
        {"avatar_active": True, "public_photos_visible": True},
        False,
        (409, "avatar_active"),
        False,
        False,
    ),
    (
        "visibility false while avatar active is fine",
        _state(key="male1", active=True),
        {"public_photos_visible": False},
        False,
        _state(key="male1", active=True),
        False,
        False,
    ),
    (
        "change avatar while active stays active, nothing wiped",
        _state(key="male1", active=True),
        {"avatar_key": "male2"},
        False,
        _state(key="male2", active=True),
        False,
        False,
    ),
    ("avatar of the other sex", _state(), {"avatar_key": "female1"}, False, (400, "invalid_avatar_key"), False, False),
    ("unknown avatar", _state(), {"avatar_key": "male99"}, True, (400, "invalid_avatar_key"), False, False),
]


@pytest.mark.parametrize(
    "current, patch, registration, expected, clear_grants, delete_photos",
    [case[1:] for case in TRANSITIONS],
    ids=[case[0] for case in TRANSITIONS],
)
def test_given_transition_table_then_rules_produce_the_expected_decision(
    handler_module, current, patch, registration, expected, clear_grants, delete_photos
):
    rules = _load_rules()
    if isinstance(expected, tuple):
        with pytest.raises(rules.SettingsRejected) as rejected:
            rules.decide(current, patch, registration=registration, allowed_avatar_keys=MALE_KEYS)
        assert (rejected.value.status_code, rejected.value.body["error"]) == expected
        return

    decision = rules.decide(current, patch, registration=registration, allowed_avatar_keys=MALE_KEYS)

    assert decision.settings == expected
    assert decision.clear_grants is clear_grants
    assert decision.delete_photos is delete_photos


@pytest.mark.parametrize(
    "body, error",
    [
        (None, "invalid_body"),
        ([], "invalid_body"),
        ({}, "no_valid_fields"),
        ({"unrelated": True}, "no_valid_fields"),
        ({"public_photos_visible": "yes"}, "invalid_field"),
        ({"avatar_active": 1}, "invalid_field"),
        ({"avatar_key": 5}, "invalid_field"),
        ({"avatar_key": None}, "invalid_field"),
    ],
)
def test_given_malformed_body_then_parse_rejects_with_400(handler_module, body, error):
    rules = _load_rules()
    with pytest.raises(rules.SettingsRejected) as rejected:
        rules.parse_patch(body)
    assert rejected.value.status_code == 400 and rejected.value.body["error"] == error


# ---------------------------------------------------------------------------
# Endpoint against a real database
# ---------------------------------------------------------------------------


def _db_state(env: Env, user_id: str) -> dict:
    with env.master.cursor() as cur:
        cur.execute(
            "SELECT public_photos_visible, friends_photos_visible, chosen_profile_avatar, avatar_active "
            "FROM users WHERE user_id = %s",
            (user_id,),
        )
        public, friends, key, active = cur.fetchone()
    return {
        "public_photos_visible": public,
        "friends_photos_visible": friends,
        "avatar_key": key,
        "avatar_active": active,
    }


def _add_grant(env: Env, owner: str, viewer: str) -> None:
    with env.master.cursor() as cur:
        cur.execute("INSERT INTO photo_access_grants (owner_id, viewer_id) VALUES (%s, %s)", (owner, viewer))


def _grant_count(env: Env, owner: str) -> int:
    with env.master.cursor() as cur:
        cur.execute("SELECT count(*) FROM photo_access_grants WHERE owner_id = %s", (owner,))
        return cur.fetchone()[0]


def _photo_rows(env: Env, user_id: str) -> int:
    with env.master.cursor() as cur:
        cur.execute("SELECT count(*) FROM user_photos WHERE user_id = %s", (user_id,))
        return cur.fetchone()[0]


def test_given_new_user_when_reading_then_everything_is_private(env):
    user_id = env.create_user()

    response = env.call("GET", SETTINGS, user_id)

    assert response["statusCode"] == 200
    assert response["json"] == {
        "public_photos_visible": False,
        "friends_photos_visible": False,
        "avatar_key": None,
        "avatar_active": False,
    }


def test_given_unknown_user_when_reading_then_404(env):
    assert env.call("GET", SETTINGS, str(uuid.uuid4()))["statusCode"] == 404


def test_given_unsupported_method_then_404(env):
    assert env.call("DELETE", SETTINGS, env.create_user())["statusCode"] == 404


def test_given_one_field_when_patching_then_response_is_the_full_resulting_state(env):
    user_id = env.create_user()

    response = env.call("PATCH", SETTINGS, user_id, {"public_photos_visible": True})

    assert response["statusCode"] == 200
    assert response["json"] == {
        "public_photos_visible": True,
        "friends_photos_visible": False,
        "avatar_key": None,
        "avatar_active": False,
    }
    assert _db_state(env, user_id) == response["json"]
    assert env.call("GET", SETTINGS, user_id)["json"] == response["json"]


@pytest.mark.parametrize(
    "body, error",
    [("not json", "invalid_json"), ({}, "no_valid_fields"), ({"avatar_active": "x"}, "invalid_field")],
)
def test_given_bad_body_when_patching_then_400(env, body, error):
    response = env.call("PATCH", SETTINGS, env.create_user(), body)

    assert response["statusCode"] == 400 and response["json"]["error"] == error


def test_given_no_body_when_patching_then_400(env):
    response = env.call("PATCH", SETTINGS, env.create_user())

    assert response["statusCode"] == 400 and response["json"]["error"] == "invalid_body"


def test_given_no_sex_stored_when_choosing_avatar_then_400_sex_not_configured(env):
    user_id = env.create_user(sex=None)

    response = env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male1"})

    assert response["statusCode"] == 400 and response["json"]["error"] == "sex_not_configured"
    assert _db_state(env, user_id)["avatar_key"] is None


def test_given_no_sex_stored_when_toggling_visibility_then_it_still_works(env):
    user_id = env.create_user(sex=None)

    response = env.call("PATCH", SETTINGS, user_id, {"friends_photos_visible": True})

    assert response["statusCode"] == 200 and response["json"]["friends_photos_visible"] is True


@pytest.mark.parametrize(
    "sex, key, ok",
    [
        ("Male", "male1", True),
        ("Male", "male17", True),
        ("Male", "male18", False),
        ("Male", "female1", False),
        ("Female", "female12", True),
        ("Female", "female13", False),
        ("Female", "male1", False),
        ("Male", "MALE1", False),
    ],
)
def test_given_stored_sex_when_choosing_avatar_then_only_that_sets_keys_are_allowed(env, sex, key, ok):
    user_id = env.create_user(sex=sex, verified=True)

    response = env.call("PATCH", SETTINGS, user_id, {"avatar_key": key})

    if ok:
        assert response["statusCode"] == 200 and response["json"]["avatar_key"] == key
    else:
        assert response["statusCode"] == 400 and response["json"]["error"] == "invalid_avatar_key"
        assert _db_state(env, user_id)["avatar_key"] is None


def test_given_visibility_and_grants_when_activating_avatar_then_all_cleared_in_one_transaction(env):
    owner, friend_a, friend_b = env.create_user(verified=True), env.create_user(), env.create_user()
    env.call("PATCH", SETTINGS, owner, {"public_photos_visible": True, "friends_photos_visible": True})
    env.call("PATCH", SETTINGS, owner, {"avatar_key": "male3"})
    _add_grant(env, owner, friend_a)
    _add_grant(env, owner, friend_b)
    _add_grant(env, friend_a, owner)  # a grant GIVEN TO the owner is not the owner's to remove

    response = env.call("PATCH", SETTINGS, owner, {"avatar_active": True})

    assert response["statusCode"] == 200
    assert response["json"] == {
        "public_photos_visible": False,
        "friends_photos_visible": False,
        "avatar_key": "male3",
        "avatar_active": True,
    }
    assert _grant_count(env, owner) == 0
    assert _grant_count(env, friend_a) == 1


def test_given_avatar_active_when_turning_visibility_on_then_409_and_nothing_changes(env):
    user_id = env.create_user(verified=True)
    friend = env.create_user()
    env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male3", "avatar_active": True})
    before = _db_state(env, user_id)

    for field in ("public_photos_visible", "friends_photos_visible"):
        response = env.call("PATCH", SETTINGS, user_id, {field: True})
        assert response["statusCode"] == 409 and response["json"]["error"] == "avatar_active"
    assert _db_state(env, user_id) == before
    assert _grant_count(env, friend) == 0


def test_given_rejected_activation_then_grants_survive(env):
    owner, friend = env.create_user(verified=True), env.create_user()
    _add_grant(env, owner, friend)

    response = env.call("PATCH", SETTINGS, owner, {"avatar_active": True})

    assert response["statusCode"] == 409 and response["json"]["error"] == "avatar_required"
    assert _grant_count(env, owner) == 1


@pytest.mark.parametrize("with_photos", [True, False], ids=["with photos", "without photos"])
def test_given_active_avatar_when_turning_it_off_then_avatar_is_kept_and_photos_untouched(env, with_photos):
    user_id = env.create_user(verified=True)
    photo_ids = [env.upload(user_id), env.upload(user_id)] if with_photos else []
    env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male4"})
    env.call("PATCH", SETTINGS, user_id, {"avatar_active": True})
    stored_before = env.stored(user_id).keys()

    response = env.call("PATCH", SETTINGS, user_id, {"avatar_active": False})

    assert response["statusCode"] == 200
    assert response["json"] == {
        "public_photos_visible": False,
        "friends_photos_visible": False,
        "avatar_key": "male4",
        "avatar_active": False,
    }
    assert _photo_rows(env, user_id) == len(photo_ids)
    assert env.stored(user_id).keys() == stored_before
    if with_photos:
        assert len(env.main_ids(user_id)) == 1


def test_given_registration_with_photos_when_choosing_avatar_then_activated_and_photos_deleted_after_commit(
    env, monkeypatch
):
    user_id = env.create_user(verified=False)
    env.upload(user_id)
    env.upload(user_id)
    assert len(env.stored(user_id)) == 15  # 5 files per photo + 5 in the main folder
    deleted_order: list[str] = []
    real_cleanup = env.handler._cleanup_best_effort

    def spying_cleanup(bucket, hashed_user, ids):
        # The database change must already be committed when the files go.
        deleted_order.append("rows_gone" if _photo_rows(env, user_id) == 0 else "rows_present")
        real_cleanup(bucket, hashed_user, ids)

    monkeypatch.setattr(env.handler, "_cleanup_best_effort", spying_cleanup)

    response = env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male5"})

    assert response["statusCode"] == 200
    assert response["json"]["avatar_active"] is True and response["json"]["avatar_key"] == "male5"
    assert _photo_rows(env, user_id) == 0
    assert env.stored(user_id) == {}
    assert deleted_order == ["rows_gone"]


def test_given_registration_when_s3_deletion_fails_then_database_change_stands(env, monkeypatch):
    user_id = env.create_user(verified=False)
    env.upload(user_id)

    def failing_delete(*_args, **_kwargs):
        raise RuntimeError("S3 down")

    monkeypatch.setattr(env.handler.storage, "delete_keys", failing_delete)

    response = env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male5"})

    assert response["statusCode"] == 200
    assert _photo_rows(env, user_id) == 0
    assert _db_state(env, user_id)["avatar_active"] is True
    assert env.stored(user_id)  # leftovers remain for the cleanup of story 16.F7.1


def test_given_registration_with_a_grant_when_choosing_avatar_then_grants_are_removed(env):
    owner, friend = env.create_user(verified=False), env.create_user()
    _add_grant(env, owner, friend)

    env.call("PATCH", SETTINGS, owner, {"avatar_key": "male5"})

    assert _grant_count(env, owner) == 0


def test_given_finished_registration_when_choosing_avatar_then_not_activated_and_photos_kept(env):
    user_id = env.create_user(verified=True)
    env.upload(user_id)

    response = env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male6"})

    assert response["json"]["avatar_active"] is False
    assert _photo_rows(env, user_id) == 1


def test_given_registration_when_photo_uploaded_after_avatar_then_avatar_cleared_and_settings_follow(env):
    user_id = env.create_user(verified=False)
    env.call("PATCH", SETTINGS, user_id, {"avatar_key": "male7"})

    env.upload(user_id)

    state = env.call("GET", SETTINGS, user_id)["json"]
    assert state["avatar_key"] is None and state["avatar_active"] is False


# ---------------------------------------------------------------------------
# Processor side of the legacy import (story 16.F2.4)
# ---------------------------------------------------------------------------


def _legacy_key(env: Env, user_id: str) -> str:
    return f"{env.hash(user_id)}/ProfileImages/{uuid.uuid4()}.jpg"


def _start_import(env: Env, user_id: str, *, prefer_main: bool = False, image: bytes | None = None) -> tuple[str, str]:
    """Create the `processing` row the profile Lambda creates, then run the processor."""
    photo_id, key = str(uuid.uuid4()), _legacy_key(env, user_id)
    env.s3.upload_original(MALE_BUCKET, key, image or jpeg_bytes())
    with env.master.cursor() as cur:
        cur.execute(
            "INSERT INTO user_photos (photo_id, user_id, status, processing_started_at, legacy_key) "
            "VALUES (%s, %s, 'processing', now(), %s)",
            (photo_id, user_id, key),
        )
    env.handler.handler(
        {
            "action": "process_photo",
            "user_id": user_id,
            "photo_id": photo_id,
            "bucket": MALE_BUCKET,
            "source_key": key,
            "prefer_main": prefer_main,
        },
        None,
    )
    return photo_id, key


def test_given_legacy_key_when_processed_then_webp_variants_exist_and_the_jpeg_is_deleted(env):
    user_id = env.create_user()

    photo_id, key = _start_import(env, user_id)

    assert env.row(photo_id) == ("ready", True, None)
    assert (MALE_BUCKET, key) not in env.s3.objects
    assert len([k for k in env.stored(user_id) if f"/ProfileImages/{photo_id}/" in k]) == 5
    assert len([k for k in env.stored(user_id) if f"/MainProfilePic/{photo_id}/" in k]) == 5
    for stored_key, obj in env.stored(user_id).items():
        assert stored_key.endswith(".webp") and obj["ContentType"] == "image/webp"


def test_given_two_legacy_photos_when_the_second_finishes_first_then_the_preferred_one_becomes_main(env):
    user_id = env.create_user()
    later, _ = _start_import(env, user_id)  # finishes first, becomes main for lack of another
    preferred, _ = _start_import(env, user_id, prefer_main=True)

    assert env.main_ids(user_id) == [preferred]
    assert env.row(later)[0] == "ready"
    assert not [k for k in env.stored(user_id) if f"/MainProfilePic/{later}/" in k]
    assert len([k for k in env.stored(user_id) if f"/MainProfilePic/{preferred}/" in k]) == 5


def test_given_preferred_photo_is_not_a_picture_then_failed_and_the_existing_main_stays(env):
    user_id = env.create_user()
    existing, _ = _start_import(env, user_id)

    broken, _ = _start_import(env, user_id, prefer_main=True, image=b"not an image")

    assert env.row(broken)[0] == "failed" and env.row(broken)[2] == "invalid_image"
    assert env.main_ids(user_id) == [existing]


def test_given_legacy_row_deleted_while_processing_then_main_is_not_lost(env):
    user_id = env.create_user()
    existing, _ = _start_import(env, user_id)
    photo_id, key = str(uuid.uuid4()), _legacy_key(env, user_id)
    env.s3.upload_original(MALE_BUCKET, key, jpeg_bytes())  # row never inserted: it was deleted meanwhile

    status = env.handler.handler(
        {"action": "process_photo", "user_id": user_id, "photo_id": photo_id,
         "bucket": MALE_BUCKET, "source_key": key, "prefer_main": True},
        None,
    )

    assert status == {"status": "abandoned"}
    assert env.main_ids(user_id) == [existing]
