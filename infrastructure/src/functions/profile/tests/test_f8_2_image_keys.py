"""
Unit tests for story 15.F8.2 — PATCH /v1/profile/me accepts selfie_key +
profile_image_keys with S3 ownership validation.

Coverage map:
  U1  _validate_image_keys — selfie_key with wrong hash prefix → 403 invalid_key_ownership
  U2  _validate_image_keys — selfie_key with wrong type prefix (ProfileImages not Selfie) → 403
  U3  _validate_image_keys — selfie_key with correct prefix → passes prefix validation
  U4  _validate_image_keys — profile_image_keys entry with wrong hash prefix → 403
  U5  _validate_image_keys — profile_image_keys entry with correct prefix → passes prefix
  U6  _pick_bucket_for_sex (or equivalent) — 'Male' → MALE_BUCKET_NAME, 'Female' → FEMALE_BUCKET_NAME
  U7  handler PATCH /v1/profile/me with valid selfie_key — headObject called on correct bucket → 200
  U8  handler PATCH /v1/profile/me with invalid prefix selfie_key → 403 invalid_key_ownership
       (no DB needed — prefix check is pure)
  U9  handler PATCH /v1/profile/me with key that passes prefix but headObject raises
       ClientError 404 (NoSuchKey) → 400 key_not_uploaded
  U10 handler PATCH /v1/profile/me with 3 valid profile_image_keys → 200,
       headObject called 3 times
  U11 handler PATCH /v1/profile/me with one valid + one missing profile_image_key
       → 400 key_not_uploaded on the missing key
  U12 _validate_image_keys — selfie_key=None is accepted (clearing is allowed)
  U13 _validate_image_keys — profile_image_keys=[] is accepted (clearing is allowed)

TDD: Tests are written first. All tests in this file must FAIL until handler.py is
updated to implement the validation logic and S3 headObject check.

Run:
    pytest infrastructure/src/functions/profile/tests/test_f8_2_image_keys.py -v
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import sys
import uuid
from types import ModuleType
from unittest.mock import MagicMock, patch, call

import pytest

# ---------------------------------------------------------------------------
# Module import helper (same pattern as test_f7_1_immutable_fields.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)

_EDGE_SECRET = "test-edge-secret-value"


def _import_handler() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "profile_handler_f8_2_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_USER_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_USER_HASH = hashlib.sha256(_USER_ID.encode()).hexdigest()

_OTHER_USER_ID = "11111111-2222-3333-4444-555555555555"
_OTHER_USER_HASH = hashlib.sha256(_OTHER_USER_ID.encode()).hexdigest()


def _make_selfie_key(user_id: str) -> str:
    h = hashlib.sha256(user_id.encode()).hexdigest()
    return f"{h}/Selfie/{uuid.uuid4()}.jpg"


def _make_photo_key(user_id: str) -> str:
    h = hashlib.sha256(user_id.encode()).hexdigest()
    return f"{h}/ProfileImages/{uuid.uuid4()}.jpg"


def _make_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    user_sub: str = _USER_ID,
    user_sex: str = "Male",
    edge_secret: str = _EDGE_SECRET,
) -> dict:
    event: dict = {
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": user_sub,
                        "custom:user_sex": user_sex,
                    }
                }
            },
        },
        "headers": {"x-knotify-edge-secret": edge_secret},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


# Minimal columns needed for the SELECT FOR UPDATE response
_CURRENT_ROW_COLUMNS = [
    "user_id", "first_name", "last_name", "sex", "birthday",
    "religion", "subsect", "username", "profile_complete_verified",
    "job_title", "photo_url", "chosen_profile_avatar",
    "current_residence_city", "current_residence_country",
    "resident_country_code", "district", "education_level",
    "employer_name", "employment_type", "family_residence_address",
    "father_retired", "fathers_job", "fathers_name",
    "graduation_year", "has_children", "higher_secondary",
    "higher_secondary_passing_year", "highest_degree", "high_school",
    "high_school_passing_year", "marital_status", "marriage_time",
    "mother_retired", "mothers_job", "mothers_name", "move_abroad",
    "office_address", "partners_religious_level", "college_name",
    "professional_category", "relation", "religious_level",
    "salary_range", "preferences", "age", "email", "phone_number",
    "selfie_key", "profile_image_keys",
]

_CURRENT_ROW_VALUES = {
    "user_id": _USER_ID,
    "first_name": "Alice",
    "last_name": "Smith",
    "sex": "Male",
    "birthday": "1998-05-10",
    "religion": "Islam",
    "subsect": "Sunni",
    "username": "alice123",
    "profile_complete_verified": True,
    "job_title": "Engineer",
    "photo_url": None,
    "chosen_profile_avatar": None,
    "current_residence_city": "London",
    "current_residence_country": "United Kingdom",
    "resident_country_code": "GB",
    "district": "East London",
    "education_level": "Bachelors",
    "employer_name": "Acme",
    "employment_type": "Full-time",
    "family_residence_address": "123 Main St",
    "father_retired": "No",
    "fathers_job": "Engineer",
    "fathers_name": "John Smith",
    "graduation_year": None,
    "has_children": False,
    "higher_secondary": "A-Levels",
    "higher_secondary_passing_year": "2016",
    "highest_degree": "BSc CS",
    "high_school": "Some School",
    "high_school_passing_year": "2014",
    "marital_status": "Single",
    "marriage_time": "Not Provided",
    "mother_retired": "No",
    "mothers_job": "Teacher",
    "mothers_name": "Jane Smith",
    "move_abroad": False,
    "office_address": "456 Work St",
    "partners_religious_level": None,
    "college_name": "Oxford University",
    "professional_category": "Technology",
    "relation": "Self",
    "religious_level": "Moderate",
    "salary_range": "50000-70000",
    "preferences": {},
    "age": 26,
    "email": "alice@example.com",
    "phone_number": None,
    "selfie_key": None,
    "profile_image_keys": [],
}


def _make_fake_conn(current_row_values: dict = None):
    """
    Build a fake psycopg2 connection that returns current_row_values for
    the SELECT FOR UPDATE and RETURNING * queries.
    """
    if current_row_values is None:
        current_row_values = _CURRENT_ROW_VALUES

    tup = tuple(current_row_values.get(c) for c in _CURRENT_ROW_COLUMNS)
    desc = [(c,) for c in _CURRENT_ROW_COLUMNS]

    fake_conn = MagicMock()
    fake_cur = MagicMock()
    fake_cur.__enter__ = MagicMock(return_value=fake_cur)
    fake_cur.__exit__ = MagicMock(return_value=False)
    fake_cur.fetchone.side_effect = [tup, tup]  # SELECT then RETURNING *
    fake_cur.description = desc
    fake_conn.cursor.return_value = fake_cur
    return fake_conn, fake_cur


def _make_s3_client_mock(missing_keys: set[str] | None = None):
    """
    Return a mock boto3 S3 client where headObject raises ClientError for
    keys in missing_keys and succeeds for all others.

    Args:
        missing_keys: set of object key strings that do NOT exist in S3.
                      None / empty → all headObject calls succeed.
    """
    import botocore.exceptions

    if missing_keys is None:
        missing_keys = set()

    mock_s3 = MagicMock()

    def _head_object(Bucket, Key, **kwargs):  # noqa: N803
        if Key in missing_keys:
            error_response = {
                "Error": {"Code": "404", "Message": "Not Found"},
            }
            raise botocore.exceptions.ClientError(error_response, "HeadObject")
        return {"ContentLength": 1234}

    mock_s3.head_object.side_effect = _head_object
    return mock_s3


# ---------------------------------------------------------------------------
# U1 — _validate_image_keys: selfie_key wrong hash prefix → 403
# ---------------------------------------------------------------------------


class TestValidateImageKeysWrongHashPrefix:
    """U1: selfie_key whose hash prefix belongs to another user → 403."""

    def test_given_selfie_key_with_other_users_hash_then_returns_403_dict(self):
        mod = _import_handler()
        # This function must be added to handler.py by the implementation.
        assert hasattr(mod, "_validate_image_keys"), (
            "handler.py must define _validate_image_keys(user_id, selfie_key, profile_image_keys)"
        )

        # Key built from OTHER user's hash
        bad_key = _make_selfie_key(_OTHER_USER_ID)

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=bad_key,
            profile_image_keys=[],
        )

        assert result is not None, (
            "Expected _validate_image_keys to return an error dict for wrong-user key, got None"
        )
        assert result.get("code") == "invalid_key_ownership", (
            f"Expected code='invalid_key_ownership', got {result!r}"
        )

    def test_given_selfie_key_with_random_prefix_then_returns_403_dict(self):
        mod = _import_handler()
        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key="randomhash/Selfie/something.jpg",
            profile_image_keys=[],
        )
        assert result is not None
        assert result.get("code") == "invalid_key_ownership"


# ---------------------------------------------------------------------------
# U2 — _validate_image_keys: selfie_key with ProfileImages prefix → 403
# ---------------------------------------------------------------------------


class TestValidateImageKeysWrongTypePrefix:
    """U2: selfie_key that uses the ProfileImages prefix instead of Selfie → 403."""

    def test_given_selfie_key_with_profile_images_prefix_then_403(self):
        mod = _import_handler()
        # Build a key that has the right user hash but wrong type prefix
        wrong_key = f"{_USER_HASH}/ProfileImages/{uuid.uuid4()}.jpg"

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=wrong_key,
            profile_image_keys=[],
        )
        assert result is not None
        assert result.get("code") == "invalid_key_ownership", (
            f"Expected invalid_key_ownership for wrong type prefix, got {result!r}"
        )


# ---------------------------------------------------------------------------
# U3 — _validate_image_keys: valid selfie_key prefix → no error
# ---------------------------------------------------------------------------


class TestValidateImageKeysValidSelfiePrefix:
    """U3: selfie_key with correct <sha256(user_id)>/Selfie/ prefix passes."""

    def test_given_valid_selfie_key_then_returns_none(self):
        mod = _import_handler()
        good_key = _make_selfie_key(_USER_ID)

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=good_key,
            profile_image_keys=[],
        )
        assert result is None, (
            f"Expected None (no error) for valid selfie_key prefix, got {result!r}"
        )


# ---------------------------------------------------------------------------
# U4 — _validate_image_keys: profile_image_keys entry with wrong hash → 403
# ---------------------------------------------------------------------------


class TestValidateImageKeysWrongHashInProfileImages:
    """U4: profile_image_keys entry with another user's hash → 403."""

    def test_given_profile_image_key_with_other_users_hash_then_403(self):
        mod = _import_handler()
        bad_key = _make_photo_key(_OTHER_USER_ID)

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=None,
            profile_image_keys=[bad_key],
        )
        assert result is not None
        assert result.get("code") == "invalid_key_ownership"

    def test_given_profile_image_key_with_selfie_prefix_then_403(self):
        mod = _import_handler()
        # Right hash but wrong type folder
        wrong_key = f"{_USER_HASH}/Selfie/{uuid.uuid4()}.jpg"

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=None,
            profile_image_keys=[wrong_key],
        )
        assert result is not None
        assert result.get("code") == "invalid_key_ownership"


# ---------------------------------------------------------------------------
# U5 — _validate_image_keys: valid profile_image_keys prefix → no error
# ---------------------------------------------------------------------------


class TestValidateImageKeysValidProfileImagePrefix:
    """U5: profile_image_keys entries with correct prefix pass."""

    def test_given_valid_profile_image_key_then_returns_none(self):
        mod = _import_handler()
        good_key = _make_photo_key(_USER_ID)

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=None,
            profile_image_keys=[good_key],
        )
        assert result is None

    def test_given_three_valid_profile_image_keys_then_returns_none(self):
        mod = _import_handler()
        keys = [_make_photo_key(_USER_ID) for _ in range(3)]

        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=None,
            profile_image_keys=keys,
        )
        assert result is None


# ---------------------------------------------------------------------------
# U12 — _validate_image_keys: None / empty → accepted
# ---------------------------------------------------------------------------


class TestValidateImageKeysNullOrEmpty:
    """U12 + U13: None selfie_key and empty list are both valid (clearing)."""

    def test_given_selfie_key_none_then_no_error(self):
        mod = _import_handler()
        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=None,
            profile_image_keys=[],
        )
        assert result is None

    def test_given_no_image_keys_at_all_then_no_error(self):
        mod = _import_handler()
        result = mod._validate_image_keys(
            user_id=_USER_ID,
            selfie_key=None,
            profile_image_keys=[],
        )
        assert result is None


# ---------------------------------------------------------------------------
# U7 — handler PATCH with valid selfie_key → 200, headObject called once
# ---------------------------------------------------------------------------


class TestPatchProfileMeValidSelfieKey:
    """U7: PATCH /v1/profile/me with a valid selfie_key calls headObject and returns 200."""

    def test_given_valid_selfie_key_when_patched_then_200_and_head_object_called(self):
        mod = _import_handler()
        fake_conn, fake_cur = _make_fake_conn()
        mock_s3 = _make_s3_client_mock(missing_keys=set())

        good_key = _make_selfie_key(_USER_ID)

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"selfie_key": good_key},
            user_sub=_USER_ID,
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket",
                    "FEMALE_BUCKET_NAME": "female-bucket",
                },
            ),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200, (
            f"Expected 200 for valid selfie_key, got {response['statusCode']}. "
            f"Body: {response.get('body')}"
        )
        # headObject must have been called on the correct bucket for the key
        mock_s3.head_object.assert_called_once_with(
            Bucket="male-bucket",
            Key=good_key,
        )


# ---------------------------------------------------------------------------
# U8 — handler PATCH with invalid prefix selfie_key → 403 invalid_key_ownership
# ---------------------------------------------------------------------------


class TestPatchProfileMeInvalidPrefix:
    """U8: PATCH with a selfie_key whose prefix is wrong → 403, no S3 or DB call needed."""

    def test_given_other_users_selfie_key_then_403_before_headobject(self):
        mod = _import_handler()
        fake_conn, fake_cur = _make_fake_conn()
        mock_s3 = _make_s3_client_mock()

        bad_key = _make_selfie_key(_OTHER_USER_ID)

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"selfie_key": bad_key},
            user_sub=_USER_ID,
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket",
                    "FEMALE_BUCKET_NAME": "female-bucket",
                },
            ),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 403, (
            f"Expected 403 for invalid key prefix, got {response['statusCode']}. "
            f"Body: {response.get('body')}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "invalid_key_ownership", (
            f"Expected code='invalid_key_ownership', got {body!r}"
        )
        # headObject must NOT be called — prefix check is pure, happens first
        mock_s3.head_object.assert_not_called()


# ---------------------------------------------------------------------------
# U9 — handler PATCH: valid prefix but key not in S3 → 400 key_not_uploaded
# ---------------------------------------------------------------------------


class TestPatchProfileMeKeyNotUploaded:
    """U9: Key with valid prefix but headObject raises 404 → 400 key_not_uploaded."""

    def test_given_selfie_key_not_in_s3_then_400_key_not_uploaded(self):
        mod = _import_handler()
        fake_conn, fake_cur = _make_fake_conn()
        good_key = _make_selfie_key(_USER_ID)
        # headObject will raise ClientError 404 for this key
        mock_s3 = _make_s3_client_mock(missing_keys={good_key})

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"selfie_key": good_key},
            user_sub=_USER_ID,
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket",
                    "FEMALE_BUCKET_NAME": "female-bucket",
                },
            ),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400, (
            f"Expected 400 for missing S3 key, got {response['statusCode']}. "
            f"Body: {response.get('body')}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "key_not_uploaded", (
            f"Expected code='key_not_uploaded', got {body!r}"
        )


# ---------------------------------------------------------------------------
# U10 — handler PATCH with 3 valid profile_image_keys → 200, headObject x3
# ---------------------------------------------------------------------------


class TestPatchProfileMeThreeValidPhotoKeys:
    """U10: PATCH with 3 valid profile_image_keys → 200, headObject called 3 times."""

    def test_given_three_valid_profile_image_keys_then_200_and_head_called_three_times(self, monkeypatch):
        mod = _import_handler()
        # The legacy import (story 16.F2.4) talks to user_photos; this test is about headObject.
        monkeypatch.setattr(mod.legacy_photos, "already_imported", lambda *_: set())
        monkeypatch.setattr(mod.legacy_photos, "start_import", lambda *_: [])
        fake_conn, fake_cur = _make_fake_conn()
        keys = [_make_photo_key(_USER_ID) for _ in range(3)]
        mock_s3 = _make_s3_client_mock(missing_keys=set())

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"profile_image_keys": keys},
            user_sub=_USER_ID,
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket",
                    "FEMALE_BUCKET_NAME": "female-bucket",
                },
            ),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200, (
            f"Expected 200 for 3 valid profile_image_keys, got {response['statusCode']}. "
            f"Body: {response.get('body')}"
        )
        assert mock_s3.head_object.call_count == 3, (
            f"Expected headObject to be called 3 times, got {mock_s3.head_object.call_count}"
        )
        # Every call must target the male bucket (user sex is 'male')
        for c in mock_s3.head_object.call_args_list:
            assert c.kwargs.get("Bucket") == "male-bucket" or c[1].get("Bucket") == "male-bucket", (
                f"headObject call used wrong bucket: {c}"
            )


# ---------------------------------------------------------------------------
# U11 — handler PATCH: one valid + one missing profile_image_key → 400
# ---------------------------------------------------------------------------


class TestPatchProfileMeOneMissingPhotoKey:
    """U11: One valid + one missing key in profile_image_keys → 400 key_not_uploaded."""

    def test_given_one_valid_one_missing_key_then_400(self):
        mod = _import_handler()
        fake_conn, fake_cur = _make_fake_conn()
        present_key = _make_photo_key(_USER_ID)
        missing_key = _make_photo_key(_USER_ID)
        mock_s3 = _make_s3_client_mock(missing_keys={missing_key})

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"profile_image_keys": [present_key, missing_key]},
            user_sub=_USER_ID,
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket",
                    "FEMALE_BUCKET_NAME": "female-bucket",
                },
            ),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400, (
            f"Expected 400 for missing key in profile_image_keys, "
            f"got {response['statusCode']}. Body: {response.get('body')}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "key_not_uploaded"


# ---------------------------------------------------------------------------
# U6 — _pick_bucket_for_sex (or equivalent constant in handler)
# ---------------------------------------------------------------------------


class TestPickBucketForSex:
    """U6: sex→bucket mapping exists and correctly routes male/female."""

    def test_handler_uses_male_bucket_for_male_user(self):
        mod = _import_handler()
        fake_conn, fake_cur = _make_fake_conn()
        good_key = _make_selfie_key(_USER_ID)
        mock_s3 = _make_s3_client_mock()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"selfie_key": good_key},
            user_sub=_USER_ID,
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket-name",
                    "FEMALE_BUCKET_NAME": "female-bucket-name",
                },
            ),
        ):
            mod.handler(event, None)

        # headObject must be called with the MALE bucket
        calls = mock_s3.head_object.call_args_list
        assert len(calls) == 1
        call_kwargs = calls[0].kwargs if calls[0].kwargs else calls[0][1]
        assert call_kwargs.get("Bucket") == "male-bucket-name", (
            f"Expected male bucket in headObject call, got {call_kwargs!r}"
        )

    def test_handler_uses_female_bucket_for_female_user(self):
        mod = _import_handler()
        # Build a female-user current row
        female_row = {**_CURRENT_ROW_VALUES, "sex": "Female"}
        female_user_id = "fedcba98-7654-3210-fedc-ba9876543210"
        female_hash = hashlib.sha256(female_user_id.encode()).hexdigest()
        female_selfie_key = f"{female_hash}/Selfie/{uuid.uuid4()}.jpg"
        female_row["user_id"] = female_user_id

        fake_conn, fake_cur = _make_fake_conn(current_row_values=female_row)
        mock_s3 = _make_s3_client_mock()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"selfie_key": female_selfie_key},
            user_sub=female_user_id,
            user_sex="Female",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
            patch.dict(
                os.environ,
                {
                    "EDGE_SECRET": _EDGE_SECRET,
                    "DB_SECRET_NAME": "test",
                    "MALE_BUCKET_NAME": "male-bucket-name",
                    "FEMALE_BUCKET_NAME": "female-bucket-name",
                },
            ),
        ):
            response = mod.handler(event, None)

        # headObject must be called with the FEMALE bucket
        calls = mock_s3.head_object.call_args_list
        assert len(calls) == 1
        call_kwargs = calls[0].kwargs if calls[0].kwargs else calls[0][1]
        assert call_kwargs.get("Bucket") == "female-bucket-name", (
            f"Expected female bucket in headObject call, got {call_kwargs!r}"
        )
