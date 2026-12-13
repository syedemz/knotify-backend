"""
Tests for the identity-document endpoints and the selfie gate (story 16.F3.2).

Every scenario runs twice:
  - `postgres`: against a REAL Postgres with the project's migrations applied
    (reached as `app_user`, so grants are exercised). Skipped when none is
    reachable (KNOTIFY_TEST_DATABASE_URL, or the docker-compose PG* defaults).
  - `ledger`: the SQL helpers of `identity_documents` are replaced by an
    in-memory ledger so the S3 and routing logic can run without a database.
    It proves nothing about SQL; the `postgres` run does.

Only AWS is ever faked (a versioned in-memory S3).

Run:
    pytest infrastructure/src/functions/uploads/tests/test_identity_documents.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import uuid
from contextlib import contextmanager
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from .fakes import FakeVersionedS3

_HANDLER_PATH = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "handler.py")
)
DOCUMENT_BUCKET = "knotify-profile-validation-documents-test"
MALE_BUCKET = "knotify-photos-male-test"
FEMALE_BUCKET = "knotify-photos-female-test"

PDF = b"%PDF-1.7\n" + b"x" * 2000
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 2000
RENAMED_EXE = b"MZ\x90\x00" + b"x" * 2000


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def logger():
    return MagicMock()


@pytest.fixture(scope="module")
def handler_module(logger) -> ModuleType:
    stub_obs = ModuleType("knotify_obs")
    stub_obs.init_logger = lambda service: logger
    stub_obs.with_edge_secret = lambda function: function
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "knotify_obs", stub_obs)
        spec = importlib.util.spec_from_file_location("uploads_documents_under_test", _HANDLER_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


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
    import psycopg2

    conn = psycopg2.connect(_database_url(), connect_timeout=3)
    if as_app_user:
        with conn.cursor() as cur:
            cur.execute("SET ROLE app_user")
        conn.commit()
    return conn


class Backend(SimpleNamespace):
    """What differs between the two runs: how users and document rows are kept."""


_UNREACHABLE: list[str] = []


def _postgres_backend(handler_module, monkeypatch) -> Backend:
    import psycopg2

    if _UNREACHABLE:
        pytest.skip(_UNREACHABLE[0])
    try:
        master = _connect(as_app_user=False)
        master.autocommit = True
        with master.cursor() as cur:
            cur.execute("SELECT to_regclass('identity_documents')")
            if cur.fetchone()[0] is None:
                pytest.skip("migration 0029 not applied to the test database")
    except psycopg2.OperationalError as error:
        _UNREACHABLE.append(f"no test database reachable: {error}")
        pytest.skip(_UNREACHABLE[0])

    app_conn = _connect(as_app_user=True)
    monkeypatch.setattr(handler_module, "_get_conn", lambda: app_conn)
    created: list[str] = []

    def create_user(sex: str = "Male") -> str:
        user_id = str(uuid.uuid4())
        with master.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, email, sex, first_name, last_name, birthday, username, "
                "profile_complete_verified) VALUES (%s, %s, %s, 'T', 'T', DATE '1995-01-01', %s, false)",
                (user_id, f"{user_id}@example.com", sex, f"u{user_id[:8]}"),
            )
        created.append(user_id)
        return user_id

    def rows(user_id: str) -> list[tuple]:
        with master.cursor() as cur:
            cur.execute(
                "SELECT document_id::text, status, s3_key FROM identity_documents "
                "WHERE user_id = %s::uuid ORDER BY document_id",
                (user_id,),
            )
            return cur.fetchall()

    def close() -> None:
        with master.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = ANY(%s::uuid[])", (created,))
        app_conn.close()
        master.close()

    return Backend(create_user=create_user, rows=rows, close=close)


def _ledger_backend(handler_module, monkeypatch) -> Backend:
    docs = handler_module.documents
    users: set[str] = set()
    table: dict[str, dict] = {}

    @contextmanager
    def transaction(user_id):
        snapshot = {key: dict(value) for key, value in table.items()}
        try:
            yield None
        except BaseException:
            table.clear()
            table.update(snapshot)
            raise

    def mine(user_id):
        return [d for d in table.values() if d["user_id"] == user_id]

    def replace_pending(cur, user_id, document_id, key, content_type, size):
        for stale in [d for d in mine(user_id) if d["status"] == "pending"]:
            del table[stale["document_id"]]
        table[document_id] = dict(document_id=document_id, user_id=user_id, s3_key=key,
                                  content_type=content_type, size_bytes=size, status="pending")

    def get_document(cur, user_id, document_id):
        d = table.get(document_id)
        if d is None or d["user_id"] != user_id:
            return None
        return docs.DocumentRow(document_id, d["content_type"], d["size_bytes"], d["status"])

    def delete_earlier_rows(cur, user_id, keep):
        gone = [d for d in mine(user_id) if d["document_id"] != keep and d["status"] == "uploaded"]
        for d in gone:
            del table[d["document_id"]]
        return [d["s3_key"] for d in gone]

    monkeypatch.setattr(handler_module, "_transaction", transaction)
    monkeypatch.setattr(docs, "lock_user", lambda cur, user_id: user_id in users)
    monkeypatch.setattr(docs, "replace_pending", replace_pending)
    monkeypatch.setattr(docs, "get_document", get_document)
    monkeypatch.setattr(docs, "mark_uploaded", lambda cur, u, d: table[d].update(status="uploaded"))
    monkeypatch.setattr(docs, "delete_row", lambda cur, u, d: table.pop(d))
    monkeypatch.setattr(docs, "delete_earlier_rows", delete_earlier_rows)
    monkeypatch.setattr(
        docs, "overall_status",
        lambda cur, u: "uploaded" if any(d["status"] == "uploaded" for d in mine(u))
        else ("pending" if mine(u) else "none"),
    )
    monkeypatch.setattr(docs, "has_uploaded", lambda cur, u: any(d["status"] == "uploaded" for d in mine(u)))
    # The selfie route reads users.sex directly; the ledger answers it from here.
    sexes: dict[str, str] = {}
    monkeypatch.setattr(handler_module, "_get_conn", lambda: _LedgerConnection(sexes))
    monkeypatch.setattr(
        handler_module.knotify_db, "rls_context", lambda *_: _no_rls(), raising=False
    )

    def create_user(sex: str = "Male") -> str:
        user_id = str(uuid.uuid4())
        users.add(user_id)
        sexes[user_id] = sex
        return user_id

    def rows(user_id: str) -> list[tuple]:
        return sorted((d["document_id"], d["status"], d["s3_key"]) for d in mine(user_id))

    return Backend(create_user=create_user, rows=rows, close=lambda: None)


@contextmanager
def _no_rls():
    yield


class _LedgerConnection:
    """Just enough connection for the selfie route's `SELECT sex` lookup."""

    closed = False

    def __init__(self, sexes: dict[str, str]) -> None:
        self._sexes = sexes
        self._row = None

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, _sql, params):
        sex = self._sexes.get(params[0])
        self._row = None if sex is None else (sex,)

    def fetchone(self):
        return self._row


class Env(SimpleNamespace):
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

    def presign(self, user_id: str, content_type: str = "application/pdf", size: int = 2009) -> dict:
        return self.call(
            "POST", "/v1/profile/identity-document", user_id,
            {"contentType": content_type, "sizeBytes": size},
        )

    def upload_document(self, user_id: str, body: bytes = PDF, content_type: str = "application/pdf") -> str:
        created = self.presign(user_id, content_type, len(body))
        assert created["statusCode"] == 201, created
        self.s3.upload(DOCUMENT_BUCKET, self.s3.last_post["Key"], body)
        return created["json"]["documentId"]

    def finish(self, user_id: str, document_id: str) -> dict:
        return self.call("POST", f"/v1/profile/identity-document/{document_id}/complete", user_id)

    def uploaded(self, user_id: str, body: bytes = PDF, content_type: str = "application/pdf") -> str:
        document_id = self.upload_document(user_id, body, content_type)
        assert self.finish(user_id, document_id)["statusCode"] == 200
        return document_id

    def status(self, user_id: str) -> dict:
        return self.call("GET", "/v1/profile/identity-document", user_id)

    def hash(self, user_id: str) -> str:
        return self.handler.documents.user_hash(user_id)

    def request_selfie(self, user_id: str) -> dict:
        return self.call("POST", "/v1/profile/selfie", user_id, {"contentType": "image/jpeg"})


@pytest.fixture(params=["postgres", "ledger"])
def env(request, handler_module, logger, monkeypatch):
    backend = (_postgres_backend if request.param == "postgres" else _ledger_backend)(
        handler_module, monkeypatch
    )
    s3 = FakeVersionedS3()
    monkeypatch.setattr(handler_module, "_get_s3_client", lambda: s3)
    monkeypatch.setattr(handler_module, "_DOCUMENT_BUCKET_NAME", DOCUMENT_BUCKET)
    monkeypatch.setattr(handler_module, "_MALE_BUCKET_NAME", MALE_BUCKET)
    monkeypatch.setattr(handler_module, "_FEMALE_BUCKET_NAME", FEMALE_BUCKET)
    monkeypatch.setattr(handler_module, "_REQUIRE_IDENTITY_DOCUMENT", False)
    logger.reset_mock()
    yield Env(handler=handler_module, s3=s3, logger=logger, **vars(backend))
    backend.close()


# ---------------------------------------------------------------------------
# POST /v1/profile/identity-document
# ---------------------------------------------------------------------------


def test_given_pdf_when_presigning_then_pending_row_and_post_signed_for_type_and_size_range(env):
    user_id = env.create_user()
    response = env.presign(user_id, "application/pdf", 5000)

    assert response["statusCode"] == 201
    document_id = response["json"]["documentId"]
    post = env.s3.last_post
    assert post["Bucket"] == DOCUMENT_BUCKET
    assert post["Key"] == f"Incoming/{env.hash(user_id)}/{document_id}.pdf"
    assert ["content-length-range", 1024, 10 * 1024 * 1024] in post["Conditions"]
    assert {"Content-Type": "application/pdf"} in post["Conditions"]
    assert [(r[0], r[1]) for r in env.rows(user_id)] == [(document_id, "pending")]
    assert response["json"]["maxBytes"] == 10 * 1024 * 1024


def test_given_jpeg_when_presigning_then_key_uses_jpg_extension(env):
    user_id = env.create_user()
    response = env.presign(user_id, "image/jpeg", 5000)

    assert response["statusCode"] == 201
    assert env.s3.last_post["Key"].endswith(f"{response['json']['documentId']}.jpg")


@pytest.mark.parametrize("content_type", ["image/png", "application/zip", "", None, 7])
def test_given_unsupported_type_when_presigning_then_400(env, content_type):
    user_id = env.create_user()
    response = env.call(
        "POST", "/v1/profile/identity-document", user_id, {"contentType": content_type, "sizeBytes": 5000}
    )

    assert response["statusCode"] == 400
    assert response["json"]["error"] == "unsupported_content_type"
    assert env.rows(user_id) == []


@pytest.mark.parametrize("size", [0, 1023, 10 * 1024 * 1024 + 1, "5000", None, True])
def test_given_size_outside_1kb_to_10mb_when_presigning_then_400(env, size):
    user_id = env.create_user()
    response = env.call(
        "POST", "/v1/profile/identity-document", user_id, {"contentType": "application/pdf", "sizeBytes": size}
    )

    assert response["statusCode"] == 400
    assert response["json"]["error"] == "invalid_size"


@pytest.mark.parametrize("body", [None, "not json", "[1]"])
def test_given_bad_body_when_presigning_then_400(env, body):
    user_id = env.create_user()
    response = env.call("POST", "/v1/profile/identity-document", user_id, body)

    assert response["statusCode"] == 400


def test_given_unfinished_upload_when_presigning_again_then_only_the_new_one_is_kept(env):
    user_id = env.create_user()
    first = env.presign(user_id)["json"]["documentId"]
    second = env.presign(user_id)["json"]["documentId"]

    assert [r[0] for r in env.rows(user_id)] == [second]
    assert env.finish(user_id, first)["statusCode"] == 404


# ---------------------------------------------------------------------------
# POST /v1/profile/identity-document/{id}/complete
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "content_type", "extension"),
    [(PDF, "application/pdf", "pdf"), (JPEG, "image/jpeg", "jpg")],
)
def test_given_genuine_file_when_completing_then_moved_to_final_key_and_marked_uploaded(
    env, body, content_type, extension
):
    user_id = env.create_user()
    document_id = env.upload_document(user_id, body, content_type)

    response = env.finish(user_id, document_id)

    assert response["statusCode"] == 200
    assert response["json"] == {"status": "uploaded"}
    final = f"{env.hash(user_id)}/Document/{document_id}.{extension}"
    assert env.s3.live_keys(DOCUMENT_BUCKET) == [final]
    assert env.s3.stored_versions(DOCUMENT_BUCKET, f"Incoming/{env.hash(user_id)}/{document_id}.{extension}") == []
    assert [(r[0], r[1]) for r in env.rows(user_id)] == [(document_id, "uploaded")]


def test_given_renamed_exe_sent_as_pdf_when_completing_then_422_and_nothing_is_kept(env):
    user_id = env.create_user()
    document_id = env.upload_document(user_id, RENAMED_EXE, "application/pdf")

    response = env.finish(user_id, document_id)

    assert response["statusCode"] == 422
    assert response["json"] == {"error": "invalid_document"}
    assert env.s3.all_keys_with_any_version(DOCUMENT_BUCKET) == []
    assert env.rows(user_id) == []
    assert env.status(user_id)["json"] == {"status": "none"}


def test_given_pdf_declared_as_jpeg_when_completing_then_422(env):
    user_id = env.create_user()
    document_id = env.upload_document(user_id, PDF, "image/jpeg")

    assert env.finish(user_id, document_id)["statusCode"] == 422


def test_given_file_size_different_from_declared_when_completing_then_422(env):
    user_id = env.create_user()
    created = env.presign(user_id, "application/pdf", 5000)
    env.s3.upload(DOCUMENT_BUCKET, env.s3.last_post["Key"], PDF)

    response = env.finish(user_id, created["json"]["documentId"])

    assert response["statusCode"] == 422
    assert response["json"]["error"] == "invalid_document"


def test_given_nothing_uploaded_when_completing_then_409_and_row_stays_pending(env):
    user_id = env.create_user()
    document_id = env.presign(user_id)["json"]["documentId"]

    response = env.finish(user_id, document_id)

    assert response["statusCode"] == 409
    assert response["json"]["error"] == "upload_missing"
    assert [(r[0], r[1]) for r in env.rows(user_id)] == [(document_id, "pending")]


def test_given_completed_document_when_completing_again_then_200_and_nothing_changes(env):
    user_id = env.create_user()
    document_id = env.uploaded(user_id)

    response = env.finish(user_id, document_id)

    assert response["statusCode"] == 200
    assert len(env.s3.live_keys(DOCUMENT_BUCKET)) == 1


def test_given_new_document_when_completing_then_the_earlier_one_is_removed_from_s3_and_database(env):
    user_id = env.create_user()
    first = env.uploaded(user_id, PDF, "application/pdf")
    first_key = f"{env.hash(user_id)}/Document/{first}.pdf"
    assert env.s3.stored_versions(DOCUMENT_BUCKET, first_key)

    second = env.uploaded(user_id, JPEG, "image/jpeg")

    second_key = f"{env.hash(user_id)}/Document/{second}.jpg"
    assert env.s3.stored_versions(DOCUMENT_BUCKET, first_key) == []
    assert env.s3.all_keys_with_any_version(DOCUMENT_BUCKET) == [second_key]
    assert [(r[0], r[1]) for r in env.rows(user_id)] == [(second, "uploaded")]


def test_given_replaced_document_when_old_key_had_several_versions_then_no_version_survives(env):
    user_id = env.create_user()
    first = env.uploaded(user_id)
    first_key = f"{env.hash(user_id)}/Document/{first}.pdf"
    env.s3.upload(DOCUMENT_BUCKET, first_key, b"%PDF-overwritten")
    env.s3.delete_objects(Bucket=DOCUMENT_BUCKET, Delete={"Objects": [{"Key": first_key}]})

    env.uploaded(user_id)

    assert env.s3.stored_versions(DOCUMENT_BUCKET, first_key) == []


def test_given_other_users_document_id_when_completing_then_404_and_the_file_is_untouched(env):
    owner, intruder = env.create_user(), env.create_user("Female")
    document_id = env.upload_document(owner)

    response = env.finish(intruder, document_id)

    assert response["statusCode"] == 404
    assert response["json"]["error"] == "not_found"
    assert [(r[0], r[1]) for r in env.rows(owner)] == [(document_id, "pending")]
    assert env.s3.live_keys(DOCUMENT_BUCKET) == [f"Incoming/{env.hash(owner)}/{document_id}.pdf"]


@pytest.mark.parametrize("document_id", ["not-a-uuid", "00000000-0000-4000-8000-000000000001"])
def test_given_unknown_document_id_when_completing_then_404(env, document_id):
    user_id = env.create_user()

    assert env.finish(user_id, document_id)["statusCode"] == 404


def test_given_unknown_user_when_presigning_then_404(env):
    assert env.presign(str(uuid.uuid4()))["statusCode"] == 404


# ---------------------------------------------------------------------------
# GET /v1/profile/identity-document
# ---------------------------------------------------------------------------


def test_given_no_document_when_reading_status_then_none(env):
    response = env.status(env.create_user())

    assert response["statusCode"] == 200
    assert response["json"] == {"status": "none"}


def test_given_pending_then_uploaded_document_when_reading_status_then_only_status_is_returned(env):
    user_id = env.create_user()
    document_id = env.upload_document(user_id)
    assert env.status(user_id)["json"] == {"status": "pending"}

    env.finish(user_id, document_id)

    response = env.status(user_id)
    assert response["json"] == {"status": "uploaded"}
    assert list(response["json"]) == ["status"]


def test_given_any_response_after_upload_when_inspected_then_no_object_key_or_document_url(env):
    user_id = env.create_user()
    document_id = env.upload_document(user_id)
    answers = [env.finish(user_id, document_id), env.status(user_id), env.finish(user_id, document_id)]

    for answer in answers:
        text = answer["body"]
        assert "Document/" not in text
        assert "Incoming/" not in text
        assert env.hash(user_id) not in text
        assert "http" not in text


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def test_given_full_upload_cycle_when_logs_are_read_then_no_object_key_or_hash_appears(env):
    user_id = env.create_user()
    env.uploaded(user_id)
    env.finish(user_id, env.upload_document(user_id, RENAMED_EXE))

    logged = " ".join(str(call) for call in env.logger.method_calls)
    assert env.logger.method_calls
    assert env.hash(user_id) not in logged
    assert "Incoming/" not in logged
    assert "Document/" not in logged
    assert ".pdf" not in logged


# ---------------------------------------------------------------------------
# Selfie gate
# ---------------------------------------------------------------------------


def test_given_gate_off_when_requesting_selfie_without_document_then_200(env):
    user_id = env.create_user()

    assert env.request_selfie(user_id)["statusCode"] == 200


def test_given_gate_on_and_no_document_when_requesting_selfie_then_409_document_required(env, monkeypatch):
    monkeypatch.setattr(env.handler, "_REQUIRE_IDENTITY_DOCUMENT", True)
    user_id = env.create_user()

    response = env.request_selfie(user_id)

    assert response["statusCode"] == 409
    assert response["json"] == {"error": "document_required"}


def test_given_gate_on_and_only_a_pending_document_when_requesting_selfie_then_409(env, monkeypatch):
    monkeypatch.setattr(env.handler, "_REQUIRE_IDENTITY_DOCUMENT", True)
    user_id = env.create_user()
    env.upload_document(user_id)

    assert env.request_selfie(user_id)["statusCode"] == 409


def test_given_gate_on_and_uploaded_document_when_requesting_selfie_then_200(env, monkeypatch):
    monkeypatch.setattr(env.handler, "_REQUIRE_IDENTITY_DOCUMENT", True)
    user_id = env.create_user()
    env.uploaded(user_id)

    response = env.request_selfie(user_id)

    assert response["statusCode"] == 200
    assert "uploadUrl" in response["json"]


def test_given_gate_on_when_requesting_profile_photo_upload_then_it_is_not_gated(env, monkeypatch):
    monkeypatch.setattr(env.handler, "_REQUIRE_IDENTITY_DOCUMENT", True)
    user_id = env.create_user()

    response = env.call("POST", "/v1/profile/photos", user_id, {"contentType": "image/jpeg"})

    assert response["statusCode"] == 200
