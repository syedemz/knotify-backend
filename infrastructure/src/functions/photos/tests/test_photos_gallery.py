"""
Tests for the knotify-photos Lambda (story 16.F2.3).

The database is a REAL Postgres with the project's migrations applied, reached
as the `app_user` role so grants and row-level security are exercised. Only AWS
(S3, Lambda) is replaced by in-memory fakes. Tests skip when no database is
reachable.

Database: KNOTIFY_TEST_DATABASE_URL, or the docker-compose defaults
(PGHOST/PGPORT/PGDATABASE/PGPASSWORD, user `knotify`).

Run:
    pytest infrastructure/src/functions/photos/tests -v
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import sys
import threading
import time
import uuid
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import psycopg2
import pytest
from botocore.exceptions import ClientError
from PIL import Image

from .fakes import FakeLambda, FakeS3

_HANDLER_PATH = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "handler.py")
)
MALE_BUCKET = "knotify-photos-male-test"
FEMALE_BUCKET = "knotify-photos-female-test"


# ---------------------------------------------------------------------------
# Infrastructure fixtures
# ---------------------------------------------------------------------------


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
            cur.execute("SELECT to_regclass('user_photos'), to_regclass('users')")
            if cur.fetchone()[0] is None:
                pytest.skip("migration 0026/0027 not applied to the test database")
    except psycopg2.OperationalError as error:
        pytest.skip(f"no test database reachable: {error}")
    yield conn
    conn.close()


def _load_reference_enums() -> ModuleType:
    """The real enum module, loaded by path because `knotify_obs` is stubbed here."""
    path = os.path.normpath(
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "..", "..", "layers", "observability", "knotify_obs", "reference_enums.py",
        )
    )
    spec = importlib.util.spec_from_file_location("knotify_obs.reference_enums", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def handler_module() -> ModuleType:
    logger = MagicMock()
    stub_obs = ModuleType("knotify_obs")
    stub_obs.init_logger = lambda service: logger
    stub_obs.with_edge_secret = lambda function: function
    stub_obs.sign_photo_url = lambda key, owner: f"https://cf-{owner}.test/{key}?sig=1"
    sys.modules["knotify_obs"] = stub_obs
    sys.modules["knotify_obs.reference_enums"] = _load_reference_enums()
    spec = importlib.util.spec_from_file_location("photos_handler_under_test", _HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Env(SimpleNamespace):
    """Everything a test needs, plus helpers that drive the API like the app does."""

    def create_user(self, sex: str | None = "Male", verified: bool = False) -> str:
        user_id = str(uuid.uuid4())
        with self.master.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, email, sex, first_name, last_name, birthday, username, "
                "profile_complete_verified) VALUES (%s, %s, %s, 'T', 'T', DATE '1995-01-01', %s, false)",
                (user_id, f"{user_id}@example.com", sex, f"u{user_id[:8]}"),
            )
        self.users.append(user_id)
        if verified:
            self._fill_required_profile_fields(user_id)
        return user_id

    def _fill_required_profile_fields(self, user_id: str) -> None:
        """Satisfy CHECK profile_complete_requires_required_fields, then verify."""
        text_columns = ["religion", "subsect", "religious_level", "current_residence_city", "current_residence_country", "district", "education_level", "highest_degree", "high_school", "higher_secondary", "college_name", "job_title", "employer_name", "employment_type", "office_address", "professional_category", "salary_range", "fathers_name", "fathers_job", "father_retired", "mothers_name", "mothers_job", "mother_retired", "family_residence_address", "marital_status", "relation"]
        assignments = ", ".join(f"{column} = 'x'" for column in text_columns)
        with self.master.cursor() as cur:
            cur.execute(
                f"UPDATE users SET {assignments}, has_children = false, move_abroad = false, "
                "resident_country_code = 'PK', profile_complete_verified = true WHERE user_id = %s",
                (user_id,),
            )

    def call(self, method: str, path: str, user_id: str, body: object = None) -> dict:
        event = {
            "headers": {},
            **({"body": body if isinstance(body, str) else json.dumps(body)} if body is not None else {}),
            "requestContext": {
                "http": {"method": method, "path": path},
                "authorizer": {"jwt": {"claims": {"sub": user_id}}},
            },
        }
        response = self.handler.handler(event, None)
        response["json"] = json.loads(response["body"]) if response.get("body") else None
        return response

    def run_processing(self) -> None:
        pending, self.lam.invocations = self.lam.invocations, []
        for payload in pending:
            self.handler.handler(payload, None)

    def upload(self, user_id: str, image: bytes | None = None, *, process: bool = True) -> str:
        created = self.call("POST", "/v1/profile/gallery", user_id)
        assert created["statusCode"] == 201, created
        photo_id = created["json"]["photoId"]
        bucket = self.s3.last_post["Bucket"]
        self.s3.upload_original(bucket, self.s3.last_post["Key"], image or jpeg_bytes())
        done = self.call("POST", f"/v1/profile/gallery/{photo_id}/complete", user_id)
        assert done["statusCode"] == 202, done
        if process:
            self.run_processing()
        return photo_id

    def status(self, user_id: str, photo_id: str) -> dict:
        return self.call("GET", f"/v1/profile/gallery/{photo_id}", user_id)["json"]

    def row(self, photo_id: str) -> tuple:
        with self.master.cursor() as cur:
            cur.execute(
                "SELECT status, is_main, error FROM user_photos WHERE photo_id = %s", (photo_id,)
            )
            return cur.fetchone()

    def main_ids(self, user_id: str) -> list[str]:
        with self.master.cursor() as cur:
            cur.execute("SELECT photo_id::text FROM user_photos WHERE user_id = %s AND is_main", (user_id,))
            return [r[0] for r in cur.fetchall()]

    def stored(self, user_id: str, bucket: str = MALE_BUCKET) -> dict[str, dict]:
        hashed = self.hash(user_id)
        return {k: v for (b, k), v in self.s3.objects.items() if b == bucket and hashed in k}

    def hash(self, user_id: str) -> str:
        import photo_storage

        return photo_storage.user_hash(user_id)


@pytest.fixture
def env(master, handler_module, monkeypatch):
    s3, lam = FakeS3(), FakeLambda()
    connections: dict[int, object] = {}

    def get_conn():
        ident = threading.get_ident()
        conn = connections.get(ident)
        if conn is None or conn.closed:
            conn = connections[ident] = _connect(as_app_user=True)
        return conn

    monkeypatch.setattr(handler_module, "_get_conn", get_conn)
    monkeypatch.setattr(handler_module, "_get_s3_client", lambda: s3)
    monkeypatch.setattr(handler_module, "_get_lambda_client", lambda: lam)
    monkeypatch.setattr(handler_module, "_MALE_BUCKET_NAME", MALE_BUCKET)
    monkeypatch.setattr(handler_module, "_FEMALE_BUCKET_NAME", FEMALE_BUCKET)
    monkeypatch.setattr(handler_module, "_PHOTOS_FUNCTION_NAME", "knotify-photos-test")
    environment = Env(master=master, handler=handler_module, s3=s3, lam=lam, users=[])
    yield environment
    for conn in connections.values():
        if not conn.closed:
            conn.close()
    with master.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = ANY(%s::uuid[])", (environment.users,))


def jpeg_bytes(width: int = 1200, height: int = 900) -> bytes:
    image = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()


def assert_only_webp_with_cache_header(env: Env, user_id: str, bucket: str = MALE_BUCKET) -> None:
    """The storage rule: apart from `Incoming/`, only .webp files exist."""
    stored = env.stored(user_id, bucket)
    for key, obj in stored.items():
        if key.startswith("Incoming/"):
            continue
        assert key.endswith(".webp"), f"non-WebP object stored: {key}"
        assert obj["ContentType"] == "image/webp", key
        assert "max-age=31536000" in obj["CacheControl"], key


# ---------------------------------------------------------------------------
# Presign
# ---------------------------------------------------------------------------


def test_given_new_photo_when_presigning_then_pending_row_and_post_limited_to_jpeg_and_10mb(env):
    user_id = env.create_user()
    response = env.call("POST", "/v1/profile/gallery", user_id)

    assert response["statusCode"] == 201
    photo_id = response["json"]["photoId"]
    assert env.row(photo_id)[0] == "pending"
    post = env.s3.last_post
    assert post["Key"] == f"Incoming/{env.hash(user_id)}/{photo_id}.jpg"
    assert ["content-length-range", 1, 10 * 1024 * 1024] in post["Conditions"]
    assert {"Content-Type": "image/jpeg"} in post["Conditions"]
    assert response["json"]["upload"]["fields"]["Content-Type"] == "image/jpeg"


def test_given_real_boto3_client_when_presigning_then_signed_policy_enforces_size_range(
    env, monkeypatch
):
    import boto3

    real = boto3.client(
        "s3", region_name="eu-central-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE", aws_secret_access_key="x" * 40,
    )
    monkeypatch.setattr(env.handler, "_get_s3_client", lambda: real)
    user_id = env.create_user()

    response = env.call("POST", "/v1/profile/gallery", user_id)

    policy = json.loads(base64.b64decode(response["json"]["upload"]["fields"]["policy"]))
    assert ["content-length-range", 1, 10485760] in policy["conditions"]
    assert {"Content-Type": "image/jpeg"} in policy["conditions"]


def test_given_user_without_sex_when_presigning_then_400_sex_not_configured(env):
    user_id = env.create_user(sex=None)
    response = env.call("POST", "/v1/profile/gallery", user_id)
    assert response["statusCode"] == 400
    assert response["json"]["error"] == "sex_not_configured"


def test_given_female_user_when_presigning_then_female_bucket_is_used(env):
    user_id = env.create_user(sex="Female")
    env.call("POST", "/v1/profile/gallery", user_id)
    assert env.s3.last_post["Bucket"] == FEMALE_BUCKET


def test_given_active_avatar_when_presigning_then_avatar_untouched(env):
    user_id = env.create_user()
    with env.master.cursor() as cur:
        cur.execute(
            "UPDATE users SET chosen_profile_avatar = 'male1', avatar_active = true WHERE user_id = %s",
            (user_id,),
        )
    env.call("POST", "/v1/profile/gallery", user_id)
    with env.master.cursor() as cur:
        cur.execute("SELECT chosen_profile_avatar, avatar_active FROM users WHERE user_id = %s", (user_id,))
        assert cur.fetchone() == ("male1", True)


# ---------------------------------------------------------------------------
# Complete + processing
# ---------------------------------------------------------------------------


def test_given_uploaded_photo_when_complete_then_202_processing_and_async_invoke(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id, process=False)

    assert env.row(photo_id)[0] == "processing"
    assert len(env.lam.invocations) == 1
    assert env.lam.invocations[0]["photo_id"] == photo_id
    assert env.lam.invocations[0]["bucket"] == MALE_BUCKET


def test_given_processing_photo_when_complete_repeated_then_nothing_changes(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id, process=False)

    again = env.call("POST", f"/v1/profile/gallery/{photo_id}/complete", user_id)

    assert again["statusCode"] == 202 and again["json"] == {"status": "processing"}
    assert len(env.lam.invocations) == 1


def test_given_ready_photo_when_complete_repeated_then_nothing_changes(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id)

    again = env.call("POST", f"/v1/profile/gallery/{photo_id}/complete", user_id)

    assert again["statusCode"] == 200 and again["json"] == {"status": "ready"}
    assert env.lam.invocations == []


def test_given_processed_photo_then_status_ready_with_clear_urls_and_first_photo_is_main(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id)

    body = env.status(user_id, photo_id)

    assert body["status"] == "ready"
    assert body["photo"]["photoId"] == photo_id and body["photo"]["isMain"] is True
    prefix = f"{env.hash(user_id)}/ProfileImages/{photo_id}/"
    assert body["photo"]["urls"]["full"].startswith(f"https://cf-male.test/{prefix}clear_full.webp")
    assert env.main_ids(user_id) == [photo_id]


def test_given_processed_photo_then_only_webp_objects_remain_and_original_is_deleted(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id)

    stored = env.stored(user_id)
    assert_only_webp_with_cache_header(env, user_id)
    assert not [k for k in stored if k.startswith("Incoming/")]
    assert len([k for k in stored if f"/ProfileImages/{photo_id}/" in k]) == 5
    assert len([k for k in stored if f"/MainProfilePic/{photo_id}/" in k]) == 5


def test_given_second_photo_when_processed_then_main_does_not_change(env):
    user_id = env.create_user()
    first = env.upload(user_id)
    second = env.upload(user_id)

    assert env.main_ids(user_id) == [first]
    assert env.row(second)[1] is False
    assert not [k for k in env.stored(user_id) if f"/MainProfilePic/{second}/" in k]


def test_given_non_image_when_processed_then_failed_invalid_image_and_no_objects(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id, image=b"this is not a picture")

    assert env.status(user_id, photo_id) == {"status": "failed", "error": "invalid_image"}
    assert env.stored(user_id) == {}


def test_given_complete_without_upload_when_processed_then_failed_upload_missing(env):
    user_id = env.create_user()
    created = env.call("POST", "/v1/profile/gallery", user_id)["json"]
    env.call("POST", f"/v1/profile/gallery/{created['photoId']}/complete", user_id)
    env.run_processing()

    assert env.status(user_id, created["photoId"])["error"] == "upload_missing"


def test_given_photo_deleted_while_processing_then_processing_cleans_its_objects(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id, process=False)
    env.call("DELETE", f"/v1/profile/gallery/{photo_id}", user_id)

    env.run_processing()

    assert env.stored(user_id) == {}


def test_given_photo_processing_over_60s_when_status_read_then_failed_processing_timeout(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id, process=False)
    with env.master.cursor() as cur:
        cur.execute(
            "UPDATE user_photos SET processing_started_at = now() - interval '61 seconds' "
            "WHERE photo_id = %s", (photo_id,),
        )

    assert env.status(user_id, photo_id) == {"status": "failed", "error": "processing_timeout"}


def test_given_photo_processing_under_60s_when_status_read_then_still_processing(env):
    user_id = env.create_user()
    photo_id = env.upload(user_id, process=False)
    assert env.status(user_id, photo_id) == {"status": "processing"}


def test_given_lambda_invoke_fails_when_complete_then_503_and_photo_back_to_pending(env):
    user_id = env.create_user()
    created = env.call("POST", "/v1/profile/gallery", user_id)["json"]
    env.lam.fail = True

    response = env.call("POST", f"/v1/profile/gallery/{created['photoId']}/complete", user_id)

    assert response["statusCode"] == 503
    assert env.row(created["photoId"])[0] == "pending"


def test_given_registration_when_photo_completed_then_avatar_cleared(env):
    user_id = env.create_user(verified=False)
    with env.master.cursor() as cur:
        cur.execute(
            "UPDATE users SET chosen_profile_avatar = 'male1', avatar_active = true WHERE user_id = %s",
            (user_id,),
        )
    env.upload(user_id, process=False)
    with env.master.cursor() as cur:
        cur.execute("SELECT chosen_profile_avatar, avatar_active FROM users WHERE user_id = %s", (user_id,))
        assert cur.fetchone() == (None, False)


def test_given_registered_user_when_photo_completed_then_avatar_kept(env):
    user_id = env.create_user(verified=True)
    with env.master.cursor() as cur:
        cur.execute(
            "UPDATE users SET chosen_profile_avatar = 'male1', avatar_active = true WHERE user_id = %s",
            (user_id,),
        )
    env.upload(user_id, process=False)
    with env.master.cursor() as cur:
        cur.execute("SELECT chosen_profile_avatar, avatar_active FROM users WHERE user_id = %s", (user_id,))
        assert cur.fetchone() == ("male1", True)


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------


def test_given_three_photos_when_listing_then_main_first_then_by_created_at(env):
    user_id = env.create_user()
    first, second, third = (env.upload(user_id) for _ in range(3))
    env.call("PUT", f"/v1/profile/gallery/{third}/main", user_id)

    listed = env.call("GET", "/v1/profile/gallery", user_id)["json"]["photos"]

    assert [p["photoId"] for p in listed] == [third, first, second]


def test_given_unfinished_photos_when_listing_then_only_ready_ones_appear(env):
    user_id = env.create_user()
    ready = env.upload(user_id)
    env.upload(user_id, process=False)
    env.call("POST", "/v1/profile/gallery", user_id)

    listed = env.call("GET", "/v1/profile/gallery", user_id)["json"]["photos"]

    assert [p["photoId"] for p in listed] == [ready]


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_given_main_photo_when_deleted_then_oldest_remaining_becomes_main(env):
    user_id = env.create_user()
    first, second, third = (env.upload(user_id) for _ in range(3))

    response = env.call("DELETE", f"/v1/profile/gallery/{first}", user_id)

    assert response["statusCode"] == 204
    assert env.main_ids(user_id) == [second]
    stored = env.stored(user_id)
    assert not [k for k in stored if first in k]
    assert len([k for k in stored if f"/MainProfilePic/{second}/" in k]) == 5
    assert not [k for k in stored if f"/MainProfilePic/{third}/" in k]
    assert_only_webp_with_cache_header(env, user_id)


def test_given_only_photo_is_main_when_deleted_then_no_main_and_no_objects(env):
    user_id = env.create_user()
    only = env.upload(user_id)

    env.call("DELETE", f"/v1/profile/gallery/{only}", user_id)

    assert env.main_ids(user_id) == []
    assert env.stored(user_id) == {}


def test_given_non_main_photo_when_deleted_then_main_unchanged(env):
    user_id = env.create_user()
    first, second = env.upload(user_id), env.upload(user_id)

    env.call("DELETE", f"/v1/profile/gallery/{second}", user_id)

    assert env.main_ids(user_id) == [first]
    assert not [k for k in env.stored(user_id) if second in k]


def test_given_main_copy_fails_when_main_photo_deleted_then_nothing_is_deleted(env):
    user_id = env.create_user()
    first = env.upload(user_id)
    env.upload(user_id)
    env.s3.fail_copy_after = 0

    with pytest.raises(ClientError):
        env.call("DELETE", f"/v1/profile/gallery/{first}", user_id)

    assert env.row(first)[1] is True
    assert len([k for k in env.stored(user_id) if f"/ProfileImages/{first}/" in k]) == 5


def test_given_several_photos_when_deleting_all_then_rows_and_objects_are_gone(env):
    user_id = env.create_user()
    for _ in range(3):
        env.upload(user_id)
    env.upload(user_id, process=False)

    response = env.call("DELETE", "/v1/profile/gallery", user_id)

    assert response["statusCode"] == 204
    assert env.call("GET", "/v1/profile/gallery", user_id)["json"]["photos"] == []
    assert env.stored(user_id) == {}


# ---------------------------------------------------------------------------
# Set main
# ---------------------------------------------------------------------------


def test_given_ready_photo_when_set_main_then_copied_switched_and_old_folder_removed(env):
    user_id = env.create_user()
    first, second = env.upload(user_id), env.upload(user_id)

    response = env.call("PUT", f"/v1/profile/gallery/{second}/main", user_id)

    assert response["statusCode"] == 200
    assert response["json"]["photo"]["photoId"] == second
    assert env.main_ids(user_id) == [second]
    stored = env.stored(user_id)
    assert len([k for k in stored if f"/MainProfilePic/{second}/" in k]) == 5
    assert not [k for k in stored if f"/MainProfilePic/{first}/" in k]
    assert len([k for k in stored if f"/ProfileImages/{first}/" in k]) == 5
    assert_only_webp_with_cache_header(env, user_id)


def test_given_photo_already_main_when_set_main_then_no_change(env):
    user_id = env.create_user()
    only = env.upload(user_id)
    before = dict(env.stored(user_id))

    response = env.call("PUT", f"/v1/profile/gallery/{only}/main", user_id)

    assert response["statusCode"] == 200
    assert env.stored(user_id).keys() == before.keys()


def test_given_set_main_interrupted_between_copy_and_commit_then_old_main_keeps_working(
    env, monkeypatch
):
    user_id = env.create_user()
    first, second = env.upload(user_id), env.upload(user_id)

    def interrupted(*_args, **_kwargs):
        raise RuntimeError("connection lost before commit")

    with monkeypatch.context() as patched:
        patched.setattr(env.handler.repository, "switch_main", interrupted)
        with pytest.raises(RuntimeError):
            env.call("PUT", f"/v1/profile/gallery/{second}/main", user_id)

    assert env.main_ids(user_id) == [first]
    stored = env.stored(user_id)
    assert len([k for k in stored if f"/MainProfilePic/{first}/" in k]) == 5
    assert not [k for k in stored if f"/MainProfilePic/{second}/" in k]
    listed = env.call("GET", "/v1/profile/gallery", user_id)["json"]["photos"]
    assert listed[0]["photoId"] == first


def test_given_copy_fails_part_way_when_set_main_then_old_main_untouched(env):
    user_id = env.create_user()
    first, second = env.upload(user_id), env.upload(user_id)
    env.s3.fail_copy_after = 2

    with pytest.raises(ClientError):
        env.call("PUT", f"/v1/profile/gallery/{second}/main", user_id)

    assert env.main_ids(user_id) == [first]
    assert not [k for k in env.stored(user_id) if f"/MainProfilePic/{second}/" in k]
    assert len([k for k in env.stored(user_id) if f"/MainProfilePic/{first}/" in k]) == 5


def test_given_photo_not_ready_when_set_main_then_409(env):
    user_id = env.create_user()
    env.upload(user_id)
    processing = env.upload(user_id, process=False)

    response = env.call("PUT", f"/v1/profile/gallery/{processing}/main", user_id)

    assert response["statusCode"] == 409 and response["json"]["error"] == "photo_not_ready"


# ---------------------------------------------------------------------------
# Limit
# ---------------------------------------------------------------------------


def test_given_six_photos_when_presigning_seventh_then_409_photo_limit_reached(env):
    user_id = env.create_user()
    for _ in range(6):
        env.upload(user_id)

    response = env.call("POST", "/v1/profile/gallery", user_id)

    assert response["statusCode"] == 409
    assert response["json"]["error"] == "photo_limit_reached"


def test_given_young_pending_rows_when_counting_then_they_count_toward_the_limit(env):
    user_id = env.create_user()
    for _ in range(6):
        assert env.call("POST", "/v1/profile/gallery", user_id)["statusCode"] == 201

    assert env.call("POST", "/v1/profile/gallery", user_id)["statusCode"] == 409


def test_given_pending_rows_older_than_an_hour_then_they_are_cleaned_up_and_do_not_count(env):
    user_id = env.create_user()
    stale = [env.call("POST", "/v1/profile/gallery", user_id)["json"]["photoId"] for _ in range(6)]
    with env.master.cursor() as cur:
        cur.execute(
            "UPDATE user_photos SET created_at = now() - interval '61 minutes' WHERE user_id = %s",
            (user_id,),
        )

    assert env.call("POST", "/v1/profile/gallery", user_id)["statusCode"] == 201
    with env.master.cursor() as cur:
        cur.execute("SELECT count(*) FROM user_photos WHERE photo_id = ANY(%s::uuid[])", (stale,))
        assert cur.fetchone()[0] == 0


def test_given_five_photos_when_two_uploads_race_then_exactly_one_succeeds(env, monkeypatch):
    user_id = env.create_user()
    for _ in range(5):
        env.upload(user_id)
    real_insert = env.handler.repository.insert_pending

    def slow_insert(*args, **kwargs):
        # Keeps each transaction open long enough that, without the row lock,
        # both would count five photos and both would insert.
        time.sleep(0.5)
        real_insert(*args, **kwargs)

    monkeypatch.setattr(env.handler.repository, "insert_pending", slow_insert)
    start = threading.Barrier(2)
    results: list[int] = []

    def attempt():
        start.wait()
        results.append(env.call("POST", "/v1/profile/gallery", user_id)["statusCode"])

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == [201, 409]
    with env.master.cursor() as cur:
        cur.execute("SELECT count(*) FROM user_photos WHERE user_id = %s", (user_id,))
        assert cur.fetchone()[0] == 6


# ---------------------------------------------------------------------------
# Ownership and routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method, suffix",
    [("GET", ""), ("POST", "/complete"), ("PUT", "/main"), ("DELETE", "")],
)
def test_given_someone_elses_photo_id_then_404_and_photo_untouched(env, method, suffix):
    owner, intruder = env.create_user(), env.create_user()
    photo_id = env.upload(owner)

    response = env.call(method, f"/v1/profile/gallery/{photo_id}{suffix}", intruder)

    assert response["statusCode"] == 404
    assert env.row(photo_id)[0] == "ready"


def test_given_malformed_photo_id_then_404(env):
    user_id = env.create_user()
    assert env.call("GET", "/v1/profile/gallery/not-a-uuid", user_id)["statusCode"] == 404


def test_given_unknown_route_then_404(env):
    user_id = env.create_user()
    assert env.call("PATCH", "/v1/profile/gallery", user_id)["statusCode"] == 404
