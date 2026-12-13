"""Tests for the delete_user_files step of the account-deletion state machine (story 16.F7.1).

S3 is the in-memory versioned fake (the same one the identity-document tests use);
the Lambda needs no database and no Cognito.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import uuid

import pytest

os.environ.setdefault("MALE_BUCKET_NAME", "male")
os.environ.setdefault("FEMALE_BUCKET_NAME", "female")
os.environ.setdefault("DOCUMENT_BUCKET_NAME", "documents")

_FAKES = os.path.join(os.path.dirname(__file__), "..", "..", "uploads", "tests", "fakes.py")
_spec = importlib.util.spec_from_file_location("versioned_s3_fakes", _FAKES)
_fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fakes)

_hspec = importlib.util.spec_from_file_location(
    "delete_user_files_handler_under_test", os.path.join(os.path.dirname(__file__), "..", "handler.py")
)
h = importlib.util.module_from_spec(_hspec)
_hspec.loader.exec_module(h)

BUCKETS = ("male", "female", "documents")


def _hash(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


def _seed(s3, bucket: str, hashed: str, photo_id: str, *, versions: int = 2) -> list[str]:
    """Files a user can have: variants, main copy, incoming original, document."""
    keys = [
        f"{hashed}/ProfileImages/{photo_id}/original.webp",
        f"{hashed}/MainProfilePic/{photo_id}/original.webp",
        f"Incoming/{hashed}/{photo_id}.jpg",
        f"{hashed}/Document/{photo_id}.pdf",
        f"{hashed}/Selfie/legacy.jpg",
    ]
    for key in keys:
        for index in range(versions):
            s3.upload(bucket, key, str(index).encode())
    return keys


@pytest.fixture
def s3(monkeypatch):
    fake = _fakes.FakeVersionedS3()
    monkeypatch.setattr(h, "_s3_client", lambda: fake)
    return fake


def test_given_user_with_every_kind_of_file_when_handler_runs_then_no_version_is_left_in_any_bucket(s3):
    user = str(uuid.uuid4())
    other = str(uuid.uuid4())
    for bucket in BUCKETS:
        _seed(s3, bucket, _hash(user), str(uuid.uuid4()))
    survivors = {bucket: _seed(s3, bucket, _hash(other), str(uuid.uuid4())) for bucket in BUCKETS}
    s3.delete_objects(Bucket="male", Delete={"Objects": [{"Key": f"{_hash(user)}/Selfie/legacy.jpg"}]})

    result = h.handler({"user_id": user}, None)

    for bucket in BUCKETS:
        assert [k for k in s3.all_keys_with_any_version(bucket) if _hash(user) in k] == []
        assert sorted(s3.all_keys_with_any_version(bucket)) == sorted(survivors[bucket])
    assert result["user_id"] == user
    assert result["versions_deleted"] == 3 * (5 * 2) + 1  # 3 buckets, plus the delete marker made above


def test_given_user_with_nothing_stored_when_handler_runs_then_it_succeeds_with_zero(s3):
    user = str(uuid.uuid4())

    assert h.handler({"user_id": user}, None) == {"user_id": user, "versions_deleted": 0}


def test_given_handler_run_twice_when_second_run_then_it_is_a_no_op(s3):
    user = str(uuid.uuid4())
    _seed(s3, "male", _hash(user), str(uuid.uuid4()))

    first = h.handler({"user_id": user}, None)
    second = h.handler({"user_id": user}, None)

    assert first["versions_deleted"] == 10
    assert second["versions_deleted"] == 0


def test_given_cognito_user_already_gone_when_handler_runs_then_files_are_still_deleted(s3, monkeypatch):
    """The step takes only user_id; it never asks Cognito, so a missing Cognito user cannot block it."""
    import boto3

    def forbidden(*args, **kwargs):
        raise AssertionError("delete_user_files must not create any AWS client except S3")

    monkeypatch.setattr(boto3, "client", forbidden)
    user = str(uuid.uuid4())
    _seed(s3, "female", _hash(user), str(uuid.uuid4()))

    assert h.handler({"user_id": user}, None)["versions_deleted"] == 10
    assert s3.all_keys_with_any_version("female") == []


def test_given_user_with_more_versions_than_one_page_when_handler_runs_then_all_are_removed(monkeypatch):
    fake = _fakes.FakeVersionedS3(page_size=4)
    monkeypatch.setattr(h, "_s3_client", lambda: fake)
    user = str(uuid.uuid4())
    for bucket in BUCKETS:
        _seed(fake, bucket, _hash(user), str(uuid.uuid4()), versions=5)

    assert h.handler({"user_id": user}, None)["versions_deleted"] == 3 * 5 * 5
    assert all(fake.all_keys_with_any_version(bucket) == [] for bucket in BUCKETS)


def test_given_event_without_user_id_when_handler_runs_then_it_raises_and_deletes_nothing(s3):
    _seed(s3, "male", _hash("someone"), str(uuid.uuid4()))

    with pytest.raises(KeyError):
        h.handler({}, None)

    assert len(s3.all_keys_with_any_version("male")) == 5


def test_given_s3_refuses_a_delete_when_handler_runs_then_the_error_propagates(s3, monkeypatch):
    user = str(uuid.uuid4())
    _seed(s3, "male", _hash(user), str(uuid.uuid4()))
    monkeypatch.setattr(s3, "delete_objects", lambda **kw: {"Errors": [{"Code": "AccessDenied"}]})

    with pytest.raises(RuntimeError):
        h.handler({"user_id": user}, None)


def test_given_user_id_when_prefixes_built_then_only_the_two_known_folders_of_that_user_are_targeted():
    hashed = _hash("abc")

    assert h.user_prefixes("abc") == [f"{hashed}/", f"Incoming/{hashed}/"]
    assert len(hashed) == 64
