"""
Story 16.F7.1: soft delete removes photo and document rows and every stored file.

The database is a REAL Postgres with the project's migrations applied, reached as
the `app_user` role so grants and row-level security are exercised. S3 is the
in-memory versioned fake. Tests skip when no database is reachable (same
convention as friends/tests/test_photo_access.py).

Database: KNOTIFY_TEST_DATABASE_URL, or the docker-compose defaults.

Covered:
  - soft delete removes user_photos, identity_documents and grants in both
    directions, clears selfie_key and profile_image_keys, resets the three
    privacy columns, and leaves other users' rows alone
  - a replayed delete is a no-op
  - native account, Cognito user already gone: soft delete + delete_user_files
    leave no row and no object version for the user
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
import uuid

import psycopg2
import pytest

_FUNCTIONS_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
_SRC_DIR = os.path.normpath(os.path.join(_FUNCTIONS_DIR, ".."))
for _path in (os.path.join(_SRC_DIR, "shared"),):
    if _path not in sys.path:
        sys.path.insert(0, _path)

os.environ.setdefault("MALE_BUCKET_NAME", "male")
os.environ.setdefault("FEMALE_BUCKET_NAME", "female")
os.environ.setdefault("DOCUMENT_BUCKET_NAME", "documents")


def _load(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(
        f"{name}_{uuid.uuid4().hex[:6]}", os.path.join(_FUNCTIONS_DIR, relative_path)
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_fakes = _load("versioned_s3_fakes", "uploads/tests/fakes.py")


def _database_url() -> str:
    explicit = os.environ.get("KNOTIFY_TEST_DATABASE_URL")
    if explicit:
        return explicit
    return "postgresql://knotify:{pw}@{host}:{port}/{db}".format(
        pw=os.environ.get("PGPASSWORD", "knotify"),
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
        db=os.environ.get("PGDATABASE", "knotify"),
    )


def _connect(*, as_app_user: bool):
    conn = psycopg2.connect(_database_url(), connect_timeout=3)
    if as_app_user:
        with conn.cursor() as cur:
            cur.execute("SET ROLE app_user")
        conn.commit()
    return conn


@pytest.fixture(scope="module")
def master():
    try:
        conn = _connect(as_app_user=False)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('user_photos'), to_regclass('identity_documents')")
            row = cur.fetchone()
            if row[0] is None or row[1] is None:
                pytest.skip("migrations 0026 and 0029 not applied to the test database")
    except psycopg2.OperationalError as error:
        pytest.skip(f"no test database reachable: {error}")
    yield conn
    conn.close()


class World:
    def __init__(self, master, monkeypatch):
        self.master = master
        self.users: list[str] = []
        self._app_conn = _connect(as_app_user=True)
        self.soft_delete = _load("soft_delete_aurora_handler", "soft_delete_aurora/handler.py")
        monkeypatch.setattr(self.soft_delete, "_get_conn", lambda: self._app_conn)
        monkeypatch.setattr(self.soft_delete, "_invoke_refresh_lambda", lambda: None)

    def close(self):
        self._app_conn.close()
        with self.master.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = ANY(%s::uuid[])", (self.users,))

    def user(self, sex: str = "Female") -> str:
        user_id = str(uuid.uuid4())
        with self.master.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, email, sex, first_name, last_name, birthday, username, "
                "profile_complete_verified) VALUES (%s, %s, %s, 'T', 'T', DATE '1995-01-01', %s, false)",
                (user_id, f"{user_id}@example.com", sex, f"u{user_id[:8]}"),
            )
        self.users.append(user_id)
        return user_id

    def fill_photo_state(self, user_id: str) -> None:
        """Main + pending photo, an uploaded document, keys and the three privacy toggles on."""
        with self.master.cursor() as cur:
            cur.execute(
                "UPDATE users SET selfie_key = %s, profile_image_keys = ARRAY[%s, %s], "
                "public_photos_visible = true, friends_photos_visible = true WHERE user_id = %s",
                ("h/Selfie/s.jpg", "h/ProfileImages/a.jpg", "h/ProfileImages/b.jpg", user_id),
            )
            cur.execute(
                "INSERT INTO user_photos (photo_id, user_id, status, is_main) VALUES (%s, %s, 'ready', true)",
                (str(uuid.uuid4()), user_id),
            )
            cur.execute(
                "INSERT INTO user_photos (photo_id, user_id, status, is_main) VALUES (%s, %s, 'pending', false)",
                (str(uuid.uuid4()), user_id),
            )
            cur.execute(
                "INSERT INTO identity_documents (document_id, user_id, s3_key, content_type, size_bytes, status, "
                "uploaded_at) VALUES (%s, %s, 'h/Document/d.pdf', 'application/pdf', 2048, 'uploaded', NOW())",
                (str(uuid.uuid4()), user_id),
            )

    def befriend_with_grants_both_ways(self, one: str, two: str) -> None:
        low, high = sorted((one, two))
        with self.master.cursor() as cur:
            cur.execute("INSERT INTO friendships (user_a, user_b) VALUES (%s, %s)", (low, high))
            cur.execute("INSERT INTO photo_access_grants (owner_id, viewer_id) VALUES (%s, %s)", (one, two))
            cur.execute("INSERT INTO photo_access_grants (owner_id, viewer_id) VALUES (%s, %s)", (two, one))

    def counts(self, user_id: str) -> dict[str, int]:
        queries = {
            "photos": "SELECT COUNT(*) FROM user_photos WHERE user_id = %s",
            "documents": "SELECT COUNT(*) FROM identity_documents WHERE user_id = %s",
            "grants": "SELECT COUNT(*) FROM photo_access_grants WHERE owner_id = %s OR viewer_id = %s",
        }
        result = {}
        with self.master.cursor() as cur:
            for name, sql in queries.items():
                cur.execute(sql, (user_id,) * sql.count("%s"))
                result[name] = cur.fetchone()[0]
        return result

    def user_row(self, user_id: str) -> dict:
        with self.master.cursor() as cur:
            cur.execute(
                "SELECT deleted_at IS NOT NULL, selfie_key, profile_image_keys, public_photos_visible, "
                "friends_photos_visible, avatar_active FROM users WHERE user_id = %s",
                (user_id,),
            )
            names = ("deleted", "selfie_key", "profile_image_keys", "public", "friends", "avatar_active")
            return dict(zip(names, cur.fetchone()))

    def delete_account(self, user_id: str) -> dict:
        return self.soft_delete.handler({"user_id": user_id}, None)


@pytest.fixture
def world(master, monkeypatch):
    w = World(master, monkeypatch)
    yield w
    w.close()


def test_given_full_photo_state_when_soft_deleted_then_rows_keys_and_privacy_are_gone(world):
    me, friend, bystander = world.user(), world.user("Male"), world.user("Male")
    world.fill_photo_state(me)
    world.fill_photo_state(bystander)
    world.befriend_with_grants_both_ways(me, friend)

    result = world.delete_account(me)

    assert result["rows_affected"] == 1
    assert world.counts(me) == {"photos": 0, "documents": 0, "grants": 0}
    assert world.user_row(me) == {
        "deleted": True,
        "selfie_key": None,
        "profile_image_keys": [],
        "public": False,
        "friends": False,
        "avatar_active": False,
    }
    assert world.counts(friend)["grants"] == 0
    assert world.counts(bystander) == {"photos": 2, "documents": 1, "grants": 0}
    assert world.user_row(bystander)["public"] is True


def test_given_active_avatar_when_soft_deleted_then_check_constraint_holds_and_avatar_is_off(world):
    me = world.user()
    with world.master.cursor() as cur:
        cur.execute(
            "UPDATE users SET chosen_profile_avatar = 'female1', avatar_active = true WHERE user_id = %s", (me,)
        )

    world.delete_account(me)

    assert world.user_row(me)["avatar_active"] is False


def test_given_deleted_account_replayed_when_soft_delete_runs_again_then_it_is_a_no_op(world):
    me = world.user()
    world.fill_photo_state(me)

    first = world.delete_account(me)
    second = world.delete_account(me)

    assert (first["rows_affected"], second["rows_affected"]) == (1, 0)
    assert world.counts(me) == {"photos": 0, "documents": 0, "grants": 0}


def _hash(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


def test_given_native_account_with_cognito_user_already_gone_when_deleted_then_no_row_and_no_object_version_remain(
    world, monkeypatch
):
    """Native account, Cognito user gone: neither step reads Cognito, so both complete.

    Runs the two data steps of the state machine's parallel cleanup against the real
    database and the versioned S3 fake, then lists object versions for the prefixes.
    """
    delete_user_files = _load("delete_user_files_handler", "delete_user_files/handler.py")
    s3 = _fakes.FakeVersionedS3()
    monkeypatch.setattr(delete_user_files, "_s3_client", lambda: s3)
    me = world.user()
    other = world.user()
    world.fill_photo_state(me)
    for bucket in ("male", "female", "documents"):
        for key in (
            f"{_hash(me)}/ProfileImages/p/original.webp",
            f"{_hash(me)}/MainProfilePic/p/original.webp",
            f"Incoming/{_hash(me)}/p.jpg",
            f"{_hash(me)}/Document/d.pdf",
        ):
            s3.upload(bucket, key, b"1")
            s3.upload(bucket, key, b"2")
        s3.upload(bucket, f"{_hash(other)}/ProfileImages/p/original.webp", b"keep")

    world.delete_account(me)
    delete_user_files.handler({"user_id": me}, None)

    assert world.counts(me) == {"photos": 0, "documents": 0, "grants": 0}
    for bucket in ("male", "female", "documents"):
        for prefix in (f"{_hash(me)}/", f"Incoming/{_hash(me)}/"):
            listing = s3.list_object_versions(Bucket=bucket, Prefix=prefix)
            assert listing["Versions"] == [] and listing["DeleteMarkers"] == []
        assert s3.all_keys_with_any_version(bucket) == [f"{_hash(other)}/ProfileImages/p/original.webp"]
