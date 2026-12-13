"""
Tests for knotify_obs.photo_visibility (story 16.F2.6).

The expected outcomes in EXPECTED are a literal table written by hand from the
phase 16 PRD (Visibility rules). They are NOT computed by a copy of the
resolver's logic. Every row is one (tier, avatar state, has-photo) combination;
the eight characters are the outcome for (public, friends, grant) in the order

    000 001 010 011 100 101 110 111

Outcome codes:
    A  avatar
    D  default picture
    B  blurred photo, no gallery
    C  clear photo, no gallery      (not reachable in the tables; kept for clarity)
    G  clear photo and gallery

The database tests use a REAL Postgres as `app_user` with the migrations
applied, and skip when none is reachable (same convention as the photos tests).
"""

from __future__ import annotations

import importlib.util
import itertools
import os
import re
import time
from datetime import datetime, timezone

import pytest

from knotify_obs import photo_visibility as pv
from knotify_obs.photo_visibility import (
    BLUR,
    CLEAR,
    Decision,
    Kind,
    OwnerData,
    Tier,
    build_display_photo,
    build_gallery,
    bucketed_expiry,
    decide,
)

# avatar states: (avatar_active, avatar_key)
ACTIVE_KEY = (True, "male3")
ACTIVE_NO_KEY = (True, None)
INACTIVE_KEY = (False, "male3")
INACTIVE_NO_KEY = (False, None)

GRID_ORDER = list(itertools.product([False, True], repeat=3))  # public, friends, grant

# (tier, avatar state, has_photo) -> outcome per (public, friends, grant) in GRID_ORDER
EXPECTED = {
    # PUBLIC: avatar wins when active with a real key; no photo -> default;
    # otherwise only public_photos_visible lifts the blur. Friends/grant never matter.
    (Tier.PUBLIC, ACTIVE_KEY, True):        "AAAAAAAA",
    (Tier.PUBLIC, ACTIVE_KEY, False):       "AAAAAAAA",
    (Tier.PUBLIC, ACTIVE_NO_KEY, True):     "DDDDDDDD",
    (Tier.PUBLIC, ACTIVE_NO_KEY, False):    "DDDDDDDD",
    (Tier.PUBLIC, INACTIVE_KEY, True):      "BBBBCCCC",
    (Tier.PUBLIC, INACTIVE_KEY, False):     "DDDDDDDD",
    (Tier.PUBLIC, INACTIVE_NO_KEY, True):   "BBBBCCCC",
    (Tier.PUBLIC, INACTIVE_NO_KEY, False):  "DDDDDDDD",
    # FRIEND: clear (with gallery) when public OR friends OR grant, else blurred.
    (Tier.FRIEND, ACTIVE_KEY, True):        "AAAAAAAA",
    (Tier.FRIEND, ACTIVE_KEY, False):       "AAAAAAAA",
    (Tier.FRIEND, ACTIVE_NO_KEY, True):     "DDDDDDDD",
    (Tier.FRIEND, ACTIVE_NO_KEY, False):    "DDDDDDDD",
    (Tier.FRIEND, INACTIVE_KEY, True):      "BGGGGGGG",
    (Tier.FRIEND, INACTIVE_KEY, False):     "DDDDDDDD",
    (Tier.FRIEND, INACTIVE_NO_KEY, True):   "BGGGGGGG",
    (Tier.FRIEND, INACTIVE_NO_KEY, False):  "DDDDDDDD",
    # SELF: own photo is always clear with gallery, even while the avatar is active.
    # Without a photo: avatar if active with a real key, otherwise default.
    (Tier.SELF, ACTIVE_KEY, True):          "GGGGGGGG",
    (Tier.SELF, ACTIVE_KEY, False):         "AAAAAAAA",
    (Tier.SELF, ACTIVE_NO_KEY, True):       "GGGGGGGG",
    (Tier.SELF, ACTIVE_NO_KEY, False):      "DDDDDDDD",
    (Tier.SELF, INACTIVE_KEY, True):        "GGGGGGGG",
    (Tier.SELF, INACTIVE_KEY, False):       "DDDDDDDD",
    (Tier.SELF, INACTIVE_NO_KEY, True):     "GGGGGGGG",
    (Tier.SELF, INACTIVE_NO_KEY, False):    "DDDDDDDD",
}


def outcome_code(decision: Decision) -> str:
    if decision.kind is Kind.AVATAR:
        return "A"
    if decision.kind is Kind.DEFAULT:
        return "D"
    if decision.variant == BLUR:
        return "B"
    return "G" if decision.gallery else "C"


def test_table_is_complete():
    # 3 tiers x 4 avatar states x 2 photo states, each row has 8 outcomes
    assert len(EXPECTED) == 3 * 4 * 2
    assert all(len(row) == 8 for row in EXPECTED.values())


@pytest.mark.parametrize("key", list(EXPECTED))
def test_decide_matches_hand_written_table(key):
    tier, (avatar_active, avatar_key), has_photo = key
    for (public, friends, grant), expected in zip(GRID_ORDER, EXPECTED[key]):
        decision = decide(
            tier=tier,
            public_photos_visible=public,
            friends_photos_visible=friends,
            avatar_active=avatar_active,
            avatar_key=avatar_key,
            has_ready_photo=has_photo,
            viewer_has_grant=grant,
        )
        assert outcome_code(decision) == expected, (
            f"tier={tier.value} avatar={avatar_active}/{avatar_key} photo={has_photo} "
            f"public={public} friends={friends} grant={grant}"
        )
        if decision.kind is Kind.AVATAR:
            assert decision.avatar_key == "male3"


def test_never_clear_without_one_of_the_entitlements():
    """Cross-check on the table itself: a non-SELF clear needs public/friends/grant."""
    for (tier, _avatar, _photo), row in EXPECTED.items():
        for (public, friends, grant), code in zip(GRID_ORDER, row):
            if tier is Tier.SELF or code not in "CG":
                continue
            assert public or (tier is Tier.FRIEND and (friends or grant))


GOOD = dict(
    public_photos_visible=True,
    friends_photos_visible=True,
    avatar_active=False,
    avatar_key=None,
    has_ready_photo=True,
    viewer_has_grant=True,
)


@pytest.mark.parametrize("tier", [None, "", "public", "ADMIN", "friend", 0, True, object(), ["PUBLIC"]])
def test_unknown_tier_is_default(tier):
    assert decide(tier=tier, **GOOD) == Decision(Kind.DEFAULT)


@pytest.mark.parametrize(
    "field", ["public_photos_visible", "friends_photos_visible", "avatar_active",
              "has_ready_photo", "viewer_has_grant"]
)
@pytest.mark.parametrize("bad", [None, "true", "false", 1, 0, "", []])
def test_malformed_or_missing_flag_is_default(field, bad):
    for tier in Tier:
        args = {**GOOD, field: bad}
        assert decide(tier=tier, **args) == Decision(Kind.DEFAULT)


@pytest.mark.parametrize("bad_key", [None, "", "male99", "male0", "Male3", "female13", "../male3", 3])
def test_active_avatar_with_unusable_key_never_falls_through_to_photo(bad_key):
    args = {**GOOD, "avatar_active": True, "avatar_key": bad_key}
    assert decide(tier=Tier.PUBLIC, **args) == Decision(Kind.DEFAULT)
    assert decide(tier=Tier.FRIEND, **args) == Decision(Kind.DEFAULT)


def test_decision_invariants_reject_inconsistent_values():
    with pytest.raises(ValueError):
        Decision(Kind.PHOTO, variant=BLUR, gallery=True)
    with pytest.raises(ValueError):
        Decision(Kind.PHOTO, variant="clear")
    with pytest.raises(ValueError):
        Decision(Kind.DEFAULT, gallery=True)
    with pytest.raises(ValueError):
        Decision(Kind.AVATAR)


# ---------------------------------------------------------------------------
# Building URLs
# ---------------------------------------------------------------------------

OWNER = "6f1c0f0e-2b0a-4a3e-9d57-0a4f6c1d9e11"
MAIN = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
EXPIRES = 1_800_000_000


def owner_data(**overrides) -> OwnerData:
    base = dict(
        owner_id=OWNER, sex="Female", public_photos_visible=False,
        friends_photos_visible=False, avatar_active=False, avatar_key=None,
        main_photo_id=MAIN, viewer_has_grant=False,
    )
    base.update(overrides)
    return OwnerData(**base)


class RecordingSigner:
    def __init__(self):
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, key, bucket_owner, expires_epoch=None):
        self.calls.append((key, bucket_owner, expires_epoch))
        return f"https://cf/{key}?Expires={expires_epoch}"


def test_blurred_decision_only_signs_blur_keys():
    signer = RecordingSigner()
    out = build_display_photo(
        Decision(Kind.PHOTO, variant=BLUR), owner_data(), expires_epoch=EXPIRES, sign=signer
    )
    assert out["blurred"] is True
    assert set(out["urls"]) == {"thumb", "card"}
    assert signer.calls, "something must be signed"
    for key, bucket, _ in signer.calls:
        assert "clear_" not in key
        assert re.search(r"/blur_(thumb|card)\.webp$", key)
        assert bucket == "female"


def test_clear_decision_signs_three_clear_sizes_in_main_folder():
    signer = RecordingSigner()
    out = build_display_photo(
        Decision(Kind.PHOTO, variant=CLEAR, gallery=True), owner_data(), expires_epoch=EXPIRES, sign=signer
    )
    assert out["blurred"] is False
    assert set(out["urls"]) == {"thumb", "card", "full"}
    h = pv.user_hash(OWNER)
    for size, url in out["urls"].items():
        assert f"{h}/MainProfilePic/{MAIN}/clear_{size}.webp" in url
        assert "ProfileImages" not in url
    assert out["expires_at"] == "2027-01-15T08:00:00Z"
    assert out["photo_id"] == MAIN and out["kind"] == "photo"


def test_gallery_points_at_profile_images_and_requires_a_gallery_decision():
    signer = RecordingSigner()
    decision = Decision(Kind.PHOTO, variant=CLEAR, gallery=True)
    gallery = build_gallery(decision, owner_data(), [(MAIN, True), (OTHER, False)],
                            expires_epoch=EXPIRES, sign=signer)
    assert [g["photo_id"] for g in gallery] == [MAIN, OTHER]
    assert [g["is_main"] for g in gallery] == [True, False]
    h = pv.user_hash(OWNER)
    for entry in gallery:
        for size, url in entry["urls"].items():
            assert f"{h}/ProfileImages/{entry['photo_id']}/clear_{size}.webp" in url
            assert "MainProfilePic" not in url
    for refused in (Decision(Kind.PHOTO, variant=CLEAR), Decision(Kind.PHOTO, variant=BLUR),
                    Decision(Kind.DEFAULT)):
        with pytest.raises(ValueError):
            build_gallery(refused, owner_data(), [(MAIN, True)], expires_epoch=EXPIRES, sign=signer)


def test_avatar_and_default_never_sign_anything():
    signer = RecordingSigner()
    assert build_display_photo(Decision(Kind.AVATAR, avatar_key="male3"), owner_data(),
                               expires_epoch=EXPIRES, sign=signer) == {"kind": "avatar", "avatar_key": "male3"}
    assert build_display_photo(Decision(Kind.DEFAULT), owner_data(), expires_epoch=EXPIRES,
                               sign=signer) == {"kind": "default"}
    assert signer.calls == []


def test_user_hash_matches_the_storage_layout_used_by_the_photos_lambda():
    path = os.path.normpath(os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "functions", "photos", "photo_storage.py"))
    import sys
    image_layer = os.path.normpath(os.path.join(os.path.dirname(path), "..", "..", "layers", "image"))
    if image_layer not in sys.path:
        sys.path.insert(0, image_layer)
    spec = importlib.util.spec_from_file_location("photo_storage_for_parity", path)
    storage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(storage)
    h = storage.user_hash(OWNER)
    assert pv.user_hash(OWNER) == h
    signer = RecordingSigner()
    build_display_photo(Decision(Kind.PHOTO, variant=CLEAR), owner_data(), expires_epoch=EXPIRES, sign=signer)
    assert signer.calls[0][0].startswith(storage.main_prefix(h, MAIN))
    build_gallery(Decision(Kind.PHOTO, variant=CLEAR, gallery=True), owner_data(), [(OTHER, False)],
                  expires_epoch=EXPIRES, sign=signer)
    assert signer.calls[-1][0].startswith(storage.photo_prefix(h, OTHER))


# ---------------------------------------------------------------------------
# Expiry bucketing
# ---------------------------------------------------------------------------


def test_expiry_is_on_a_15_minute_boundary_and_45_to_60_minutes_away():
    for now in range(1_800_000_000, 1_800_000_000 + 4 * 900, 7):
        expiry = bucketed_expiry(now)
        assert expiry % 900 == 0
        assert 45 * 60 <= expiry - now < 60 * 60 + 1


def test_expiry_is_stable_inside_a_window():
    window_start = 1_800_000_000 - 1_800_000_000 % 900
    assert len({bucketed_expiry(window_start + s) for s in range(0, 900)}) <= 2
    assert bucketed_expiry(window_start + 1) == bucketed_expiry(window_start + 899)


def test_exact_boundary_is_not_rounded_up_again():
    assert bucketed_expiry(1_799_998_200 - 2700 + 0) == 1_799_998_200


# ---------------------------------------------------------------------------
# Batch resolver against a real database (skipped when none is reachable)
# ---------------------------------------------------------------------------

psycopg2 = pytest.importorskip("psycopg2")


def _database_url() -> str:
    explicit = os.environ.get("KNOTIFY_TEST_DATABASE_URL")
    if explicit:
        return explicit
    return "postgresql://knotify:{pw}@{host}:{port}/{db}".format(
        pw=os.environ.get("PGPASSWORD", "knotify"), host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"), db=os.environ.get("PGDATABASE", "knotify"))


@pytest.fixture()
def db():
    try:
        master = psycopg2.connect(_database_url(), connect_timeout=3)
    except psycopg2.OperationalError as error:
        pytest.skip(f"no test database reachable: {error}")
    master.autocommit = True
    with master.cursor() as cur:
        cur.execute("SELECT to_regclass('user_photos'), to_regclass('photo_access_grants')")
        if None in cur.fetchone():
            pytest.skip("migration 0026 not applied to the test database")
    created: list[str] = []

    class Db:
        def user(self, sex="Female", **fields) -> str:
            import uuid
            user_id = str(uuid.uuid4())
            with master.cursor() as cur:
                cur.execute(
                    "INSERT INTO users (user_id, email, sex, first_name, last_name, birthday, username) "
                    "VALUES (%s, %s, %s, 'T', 'T', DATE '1995-01-01', %s)",
                    (user_id, f"{user_id}@example.com", sex, f"u{user_id[:8]}"))
                for column, value in fields.items():
                    cur.execute(f"UPDATE users SET {column} = %s WHERE user_id = %s", (value, user_id))
            created.append(user_id)
            return user_id

        def photo(self, user_id, status="ready", main=False) -> str:
            import uuid
            photo_id = str(uuid.uuid4())
            with master.cursor() as cur:
                cur.execute("INSERT INTO user_photos (photo_id, user_id, status, is_main) VALUES (%s,%s,%s,%s)",
                            (photo_id, user_id, status, main))
            return photo_id

        def grant(self, owner, viewer):
            with master.cursor() as cur:
                cur.execute("INSERT INTO photo_access_grants (owner_id, viewer_id) VALUES (%s,%s)", (owner, viewer))

        def run(self, viewer_id, viewer_sex, owner_ids, tier, signer, **kw):
            """Resolve as app_user with the RLS context a real request has."""
            conn = psycopg2.connect(_database_url(), connect_timeout=3)
            try:
                with conn.cursor() as cur:
                    cur.execute("SET ROLE app_user")
                    cur.execute("SELECT set_config('app.requesting_user_id', %s, true), "
                                "set_config('app.requesting_user_sex', %s, true)", (viewer_id, viewer_sex))
                    counting = CountingCursor(cur)
                    result = pv.resolve_display_photos(counting, owner_ids, viewer_id, tier, sign=signer, **kw)
                    return result, counting.statements
            finally:
                conn.rollback()
                conn.close()

    yield Db()
    with master.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = ANY(%s::uuid[])", (created,))
    master.close()


class CountingCursor:
    def __init__(self, cur):
        self._cur = cur
        self.statements: list[str] = []

    def execute(self, sql, params=None):
        self.statements.append(sql)
        return self._cur.execute(sql, params)

    def fetchall(self):
        return self._cur.fetchall()


def test_batch_of_twenty_owners_uses_one_query_and_no_deck_view(db):
    viewer = db.user(sex="Male")
    owners = [db.user() for _ in range(20)]
    for owner in owners:
        db.photo(owner, main=True)
    result, statements = db.run(viewer, "Male", owners, Tier.PUBLIC, RecordingSigner())
    assert len(statements) == 1
    assert "deck_view" not in statements[0]
    assert set(result) == set(owners)
    assert all(r["display_photo"]["blurred"] is True and "gallery" not in r for r in result.values())


def test_privacy_change_takes_effect_immediately_without_any_refresh(db):
    viewer = db.user(sex="Male")
    owner = db.user(public_photos_visible=True)
    db.photo(owner, main=True)
    signer = RecordingSigner()
    clear, _ = db.run(viewer, "Male", [owner], Tier.PUBLIC, signer)
    assert clear[owner]["display_photo"]["blurred"] is False
    with psycopg2.connect(_database_url()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE users SET public_photos_visible = false WHERE user_id = %s", (owner,))
    hidden, _ = db.run(viewer, "Male", [owner], Tier.PUBLIC, RecordingSigner())
    assert hidden[owner]["display_photo"]["blurred"] is True
    assert set(hidden[owner]["display_photo"]["urls"]) == {"thumb", "card"}


def test_friend_tier_grant_is_per_viewer_and_gallery_lists_ready_photos_only(db):
    viewer = db.user(sex="Male")
    other_viewer = db.user(sex="Male")
    owner = db.user()
    main = db.photo(owner, main=True)
    second = db.photo(owner)
    db.photo(owner, status="failed")
    db.photo(owner, status="processing")
    db.grant(owner, viewer)
    result, statements = db.run(viewer, "Male", [owner], Tier.FRIEND, RecordingSigner())
    assert len(statements) == 2  # owners + one gallery query for everyone
    fragment = result[owner]
    assert fragment["display_photo"]["blurred"] is False
    assert fragment["display_photo"]["photo_id"] == main
    assert [g["photo_id"] for g in fragment["gallery"]][0] == main
    assert {g["photo_id"] for g in fragment["gallery"]} == {main, second}
    # a different viewer has no grant: blurred, no gallery key at all
    blurred, _ = db.run(other_viewer, "Male", [owner], Tier.FRIEND, RecordingSigner())
    assert blurred[owner]["display_photo"]["blurred"] is True
    assert "gallery" not in blurred[owner]


def test_per_owner_tier_mapping_and_missing_tier_fails_closed(db):
    viewer = db.user(sex="Male")
    friend = db.user(friends_photos_visible=True)
    stranger = db.user(friends_photos_visible=True)
    nameless = db.user(friends_photos_visible=True)
    for owner in (friend, stranger, nameless):
        db.photo(owner, main=True)
    result, _ = db.run(viewer, "Male", [friend, stranger, nameless], {friend: Tier.FRIEND, stranger: Tier.PUBLIC},
                       RecordingSigner())
    assert result[friend]["display_photo"]["blurred"] is False
    assert result[stranger]["display_photo"]["blurred"] is True
    assert result[nameless] == {"display_photo": {"kind": "default"}}


def test_deleted_unknown_sexless_and_photoless_owners_are_default(db):
    viewer = db.user(sex="Male")
    deleted = db.user(public_photos_visible=True)
    db.photo(deleted, main=True)
    with psycopg2.connect(_database_url()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE users SET deleted_at = now() WHERE user_id = %s", (deleted,))
    no_photo = db.user(public_photos_visible=True)
    processing_only = db.user(public_photos_visible=True)
    db.photo(processing_only, status="processing")
    import uuid
    unknown = str(uuid.uuid4())
    result, _ = db.run(viewer, "Male", [deleted, no_photo, processing_only, unknown], Tier.PUBLIC, RecordingSigner())
    assert set(result) == {deleted, no_photo, processing_only, unknown}
    assert all(r == {"display_photo": {"kind": "default"}} for r in result.values())


def test_avatar_owner_returns_avatar_key_only(db):
    viewer = db.user(sex="Male")
    owner = db.user(chosen_profile_avatar="female4", avatar_active=True)
    db.photo(owner, main=True)
    signer = RecordingSigner()
    result, _ = db.run(viewer, "Male", [owner], Tier.FRIEND, signer)
    assert result[owner] == {"display_photo": {"kind": "avatar", "avatar_key": "female4"}}
    assert signer.calls == []


def test_self_tier_sees_own_clear_photos_through_row_level_security(db):
    owner = db.user(sex="Female")
    main = db.photo(owner, main=True)
    result, _ = db.run(owner, "Female", [owner], Tier.SELF, RecordingSigner())
    assert result[owner]["display_photo"]["photo_id"] == main
    assert result[owner]["display_photo"]["blurred"] is False
    assert len(result[owner]["gallery"]) == 1


def test_signer_failure_resolves_to_default_never_to_clear(db):
    viewer = db.user(sex="Male")
    owner = db.user(public_photos_visible=True)
    db.photo(owner, main=True)

    def broken(*_a, **_k):
        raise RuntimeError("secrets manager down")

    result, _ = db.run(viewer, "Male", [owner], Tier.PUBLIC, broken)
    assert result[owner] == {"display_photo": {"kind": "default"}}


def test_missing_sex_resolves_to_default(db):
    viewer = db.user(sex="Male")
    owner = db.user(sex=None, public_photos_visible=True)
    db.photo(owner, main=True)
    # RLS compares sex != viewer sex; NULL sex is invisible, so also default.
    result, _ = db.run(viewer, "Male", [owner], Tier.PUBLIC, RecordingSigner())
    assert result[owner] == {"display_photo": {"kind": "default"}}


def test_database_error_resolves_every_owner_to_default():
    class Exploding:
        def execute(self, *_a, **_k):
            raise RuntimeError("connection lost")

    result = pv.resolve_display_photos(Exploding(), [OWNER, OTHER], OTHER, Tier.PUBLIC, sign=RecordingSigner())
    assert result == {OWNER: {"display_photo": {"kind": "default"}},
                      OTHER: {"display_photo": {"kind": "default"}}}


def test_no_owners_runs_no_query():
    class Never:
        def execute(self, *_a, **_k):
            raise AssertionError("no query expected")

    assert pv.resolve_display_photos(Never(), [], OTHER, Tier.PUBLIC) == {}


def test_sql_fragment_never_reads_deck_view():
    assert "deck_view" not in pv.VISIBILITY_SELECT_SQL
    assert "deck_view" not in pv.GALLERY_SELECT_SQL
    for table in ("users", "user_photos", "photo_access_grants"):
        assert table in pv.VISIBILITY_SELECT_SQL
