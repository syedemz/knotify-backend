"""
Story 16.F2.4: PATCH /v1/profile/me and the legacy `profile_image_keys` import.

The database is a REAL Postgres with the project's migrations, reached as
`app_user`. Only AWS (S3 head, Lambda invoke) is faked. Tests skip when no
database is reachable (KNOTIFY_TEST_DATABASE_URL, or the docker-compose
defaults). The processing the invoked Lambda performs is covered in
photos/tests/test_photo_settings.py with the same event shape.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid

import botocore.exceptions
import psycopg2
import pytest

from .test_f8_2_image_keys import _EDGE_SECRET, _import_handler, _make_event

MALE_BUCKET = "male-bucket"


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


@pytest.fixture(scope="module")
def master():
    try:
        conn = psycopg2.connect(_database_url(), connect_timeout=3)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM information_schema.columns "
                        "WHERE table_name = 'user_photos' AND column_name = 'legacy_key'")
            if cur.fetchone() is None:
                pytest.skip("migration 0028 not applied to the test database")
    except psycopg2.OperationalError as error:
        pytest.skip(f"no test database reachable: {error}")
    yield conn
    conn.close()


class FakeS3:
    """head_object succeeds for keys that were 'uploaded' and are not yet deleted."""

    def __init__(self) -> None:
        self.objects: set[str] = set()
        self.head_calls: list[str] = []

    def head_object(self, *, Bucket, Key):
        self.head_calls.append(Key)
        if Key not in self.objects:
            raise botocore.exceptions.ClientError({"Error": {"Code": "404", "Message": "nf"}}, "HeadObject")
        return {}


class FakeLambda:
    def __init__(self) -> None:
        self.invocations: list[dict] = []
        self.fail_after: int | None = None

    def invoke(self, *, FunctionName, InvocationType, Payload):
        if self.fail_after is not None and len(self.invocations) >= self.fail_after:
            raise botocore.exceptions.ClientError({"Error": {"Code": "ServiceException", "Message": "x"}}, "Invoke")
        assert InvocationType == "Event" and FunctionName == "knotify-photos-test"
        self.invocations.append(json.loads(Payload))


class World:
    def __init__(self, master, mod, s3, lam):
        self.master, self.mod, self.s3, self.lam = master, mod, s3, lam
        self.users: list[str] = []

    def create_user(self, sex: str = "Male") -> str:
        user_id = str(uuid.uuid4())
        with self.master.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, email, sex, first_name, last_name, birthday, username, "
                "profile_complete_verified) VALUES (%s, %s, %s, 'T', 'T', DATE '1995-01-01', %s, false)",
                (user_id, f"{user_id}@example.com", sex, f"u{user_id[:8]}"),
            )
        self.users.append(user_id)
        return user_id

    def upload_legacy(self, user_id: str, count: int = 1) -> list[str]:
        digest = hashlib.sha256(user_id.encode()).hexdigest()
        keys = [f"{digest}/ProfileImages/{uuid.uuid4()}.jpg" for _ in range(count)]
        self.s3.objects.update(keys)
        return keys

    def patch(self, user_id: str, body: dict) -> dict:
        event = _make_event("PATCH", "/v1/profile/me", body=body, user_sub=user_id, user_sex="Male")
        response = self.mod.handler(event, None)
        response["json"] = json.loads(response["body"])
        return response

    def photo_rows(self, user_id: str) -> list[tuple]:
        with self.master.cursor() as cur:
            cur.execute(
                "SELECT legacy_key, status FROM user_photos WHERE user_id = %s ORDER BY created_at, photo_id",
                (user_id,),
            )
            return cur.fetchall()

    def stored_keys(self, user_id: str) -> list[str]:
        with self.master.cursor() as cur:
            cur.execute("SELECT profile_image_keys FROM users WHERE user_id = %s", (user_id,))
            return cur.fetchone()[0]


@pytest.fixture
def world(master, monkeypatch):
    mod = _import_handler()
    s3, lam = FakeS3(), FakeLambda()
    connections: list = []

    def get_conn():
        conn = psycopg2.connect(_database_url())
        with conn.cursor() as cur:
            cur.execute("SET ROLE app_user")
        conn.commit()
        connections.append(conn)
        return conn

    monkeypatch.setattr(mod, "_get_conn", get_conn)
    monkeypatch.setattr(mod, "_get_s3_client", lambda: s3)
    monkeypatch.setattr(mod, "_get_lambda_client", lambda: lam)
    monkeypatch.setattr(mod, "_PHOTOS_FUNCTION_NAME", "knotify-photos-test")
    monkeypatch.setenv("EDGE_SECRET", _EDGE_SECRET)
    monkeypatch.setenv("MALE_BUCKET_NAME", MALE_BUCKET)
    monkeypatch.setenv("FEMALE_BUCKET_NAME", "female-bucket")
    value = World(master, mod, s3, lam)
    yield value
    for conn in connections:
        if not conn.closed:
            conn.close()
    with master.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = ANY(%s::uuid[])", (value.users,))


def test_given_three_legacy_keys_when_patching_then_rows_created_in_order_and_jobs_started(world):
    user_id = world.create_user()
    keys = world.upload_legacy(user_id, 3)

    response = world.patch(user_id, {"profile_image_keys": keys})

    assert response["statusCode"] == 200, response["json"]
    assert response["json"]["profile_image_keys"] == keys  # still stored as sent
    assert world.photo_rows(user_id) == [(k, "processing") for k in keys]
    assert [job["source_key"] for job in world.lam.invocations] == keys
    assert [job["prefer_main"] for job in world.lam.invocations] == [True, False, False]
    for job in world.lam.invocations:
        assert job["action"] == "process_photo" and job["user_id"] == user_id
        assert job["bucket"] == MALE_BUCKET and uuid.UUID(job["photo_id"])


def test_given_same_keys_repeated_after_their_jpegs_are_deleted_then_nothing_changes(world):
    user_id = world.create_user()
    keys = world.upload_legacy(user_id, 2)
    world.patch(user_id, {"profile_image_keys": keys})
    world.s3.objects.clear()  # the processor deleted the originals
    world.s3.head_calls.clear()
    rows_before, jobs_before = world.photo_rows(user_id), list(world.lam.invocations)

    response = world.patch(user_id, {"profile_image_keys": keys})

    assert response["statusCode"] == 200, response["json"]
    assert world.photo_rows(user_id) == rows_before
    assert world.lam.invocations == jobs_before
    assert world.s3.head_calls == []


def test_given_one_known_and_one_new_key_then_only_the_new_one_is_checked_and_imported(world):
    user_id = world.create_user()
    first, second = world.upload_legacy(user_id, 2)
    world.patch(user_id, {"profile_image_keys": [first]})
    world.s3.objects.discard(first)
    world.s3.head_calls.clear()

    response = world.patch(user_id, {"profile_image_keys": [first, second]})

    assert response["statusCode"] == 200, response["json"]
    assert world.s3.head_calls == [second]
    assert [row[0] for row in world.photo_rows(user_id)] == [first, second]
    assert world.lam.invocations[-1]["source_key"] == second
    assert world.lam.invocations[-1]["prefer_main"] is False  # the user already has a photo


def test_given_duplicate_keys_in_one_request_then_imported_once(world):
    user_id = world.create_user()
    (key,) = world.upload_legacy(user_id)

    response = world.patch(user_id, {"profile_image_keys": [key, key]})

    assert response["statusCode"] == 200, response["json"]
    assert len(world.photo_rows(user_id)) == 1 and len(world.lam.invocations) == 1


def test_given_missing_jpeg_then_400_key_not_uploaded_and_nothing_is_created(world):
    user_id = world.create_user()
    (key,) = world.upload_legacy(user_id)
    world.s3.objects.clear()

    response = world.patch(user_id, {"profile_image_keys": [key]})

    assert response["statusCode"] == 400 and response["json"]["code"] == "key_not_uploaded"
    assert world.photo_rows(user_id) == [] and world.lam.invocations == []
    assert world.stored_keys(user_id) == []


def test_given_seven_keys_then_409_photo_limit_reached_and_nothing_is_written(world):
    user_id = world.create_user()
    keys = world.upload_legacy(user_id, 7)

    response = world.patch(user_id, {"profile_image_keys": keys})

    assert response["statusCode"] == 409 and response["json"]["error"] == "photo_limit_reached"
    assert world.photo_rows(user_id) == [] and world.lam.invocations == []
    assert world.stored_keys(user_id) == []


def test_given_gallery_photos_already_there_when_importing_then_the_limit_counts_them(world):
    user_id = world.create_user()
    with world.master.cursor() as cur:
        for _ in range(5):
            cur.execute(
                "INSERT INTO user_photos (photo_id, user_id, status) VALUES (%s, %s, 'ready')",
                (str(uuid.uuid4()), user_id),
            )
    keys = world.upload_legacy(user_id, 2)

    response = world.patch(user_id, {"profile_image_keys": keys})

    assert response["statusCode"] == 409 and response["json"]["error"] == "photo_limit_reached"


def test_given_key_pointing_into_a_processed_photo_folder_then_403(world):
    user_id = world.create_user()
    digest = hashlib.sha256(user_id.encode()).hexdigest()
    nested = f"{digest}/ProfileImages/{uuid.uuid4()}/clear_full.webp"
    world.s3.objects.add(nested)

    response = world.patch(user_id, {"profile_image_keys": [nested]})

    assert response["statusCode"] == 403 and response["json"]["code"] == "invalid_key_ownership"
    assert world.lam.invocations == []


def test_given_invoke_fails_for_the_second_job_then_503_and_only_the_unstarted_row_is_removed(world):
    user_id = world.create_user()
    keys = world.upload_legacy(user_id, 3)
    world.lam.fail_after = 1

    response = world.patch(user_id, {"profile_image_keys": keys})

    assert response["statusCode"] == 503 and response["json"]["error"] == "photo_import_unavailable"
    assert world.photo_rows(user_id) == [(keys[0], "processing")]
    assert world.stored_keys(user_id) == keys  # the profile itself was saved

    world.lam.fail_after = None
    retry = world.patch(user_id, {"profile_image_keys": keys})

    assert retry["statusCode"] == 200, retry["json"]
    assert [row[0] for row in world.photo_rows(user_id)] == keys
    assert world.lam.invocations[-1]["prefer_main"] is False  # a photo is already in flight


def test_given_chosen_avatar_and_photo_url_in_patch_then_ignored_not_rejected(world):
    user_id = world.create_user()

    response = world.patch(
        user_id,
        {"chosen_profile_avatar": "male1", "photo_url": "https://x/y.jpg", "phone_number": "+4915100000000"},
    )

    assert response["statusCode"] == 200, response["json"]
    assert response["json"]["phone_number"] == "+4915100000000"
    assert response["json"]["chosen_profile_avatar"] is None
    assert response["json"]["photo_url"] is None


def test_given_only_removed_fields_then_400_no_valid_fields(world):
    user_id = world.create_user()

    response = world.patch(user_id, {"chosen_profile_avatar": "male1", "photo_url": "x"})

    assert response["statusCode"] == 400 and response["json"]["error"] == "no_valid_fields"
