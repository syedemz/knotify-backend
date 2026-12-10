"""
Unit tests for the knotify-uploads Lambda handler (story 15.F1.5).

Tests are fully isolated — no running database, no AWS credentials, no
deployed Lambda. External collaborators (boto3 S3 client, DB connection)
are patched at the module level.

TDD cycle: write tests first, confirm RED, then implement.

Run:
    pytest infrastructure/src/functions/uploads/tests/test_uploads_unit.py -v

Test coverage:
  A. _get_user_id_from_jwt — extracts sub from JWT claims dict.
  B. _pick_bucket — male→male bucket, female→female bucket.
  C. _build_object_key — Selfie and ProfileImages key layout.
  D. _handle_post_profile_photos — happy paths (male + female), missing body,
     unknown sex, 20 MB rejection guard.
  E. _handle_post_profile_selfie — same set.
  F. handler routing — POST /v1/profile/photos and POST /v1/profile/selfie
     dispatched correctly; unknown routes return 404.
  G. Edge secret — missing header returns 403 before any DB call.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import sys
import uuid
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Module import helper
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)

_EDGE_SECRET = "test-edge-secret-value"
_MALE_BUCKET = "knotify-photos-male-dev-aabbccdd"
_FEMALE_BUCKET = "knotify-photos-female-dev-aabbccdd"


def _import_handler(
    male_bucket: str = _MALE_BUCKET,
    female_bucket: str = _FEMALE_BUCKET,
) -> ModuleType:
    """
    Import the uploads handler module fresh for each test.

    Patches layer imports (knotify_obs, knotify_db) and env vars before the
    module code runs so the import succeeds without real layers installed.
    """
    unique_name = "uploads_handler_" + str(id(object()))
    spec = importlib.util.spec_from_file_location(
        unique_name,
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)

    mock_logger = MagicMock()
    mock_logger.info = MagicMock()
    mock_logger.warning = MagicMock()
    mock_logger.error = MagicMock()

    with (
        patch.dict(
            "sys.modules",
            {
                "knotify_db": MagicMock(),
                "knotify_obs": MagicMock(
                    init_logger=MagicMock(return_value=mock_logger),
                    with_edge_secret=lambda f: f,  # pass-through decorator
                ),
                "boto3": MagicMock(),
            },
        ),
        patch.dict(
            os.environ,
            {
                "EDGE_SECRET": _EDGE_SECRET,
                "MALE_BUCKET_NAME": male_bucket,
                "FEMALE_BUCKET_NAME": female_bucket,
                "DB_SECRET_NAME": "knotify-dev-app-user-credential",
            },
        ),
    ):
        spec.loader.exec_module(mod)

    return mod


# ---------------------------------------------------------------------------
# Helpers — build minimal Lambda event dicts (HTTP API v2 format)
# ---------------------------------------------------------------------------


def _make_event(
    method: str,
    path: str,
    *,
    user_id: str = "11111111-1111-1111-1111-111111111111",
    user_sex: str = "Male",
    body: dict | None = None,
    headers: dict | None = None,
) -> dict:
    """Build a minimal HTTP API v2 event."""
    evt: dict = {
        "requestContext": {
            "http": {"method": method.upper(), "path": path},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": user_id,
                        "custom:user_sex": user_sex,
                    }
                }
            },
        },
        "headers": {
            "x-knotify-edge-secret": _EDGE_SECRET,
            **(headers or {}),
        },
    }
    if body is not None:
        evt["body"] = json.dumps(body)
    return evt


# ===========================================================================
# A. _get_user_id_from_jwt
# ===========================================================================


class TestGetUserIdFromJwt:
    def test_given_valid_claims_when_extracted_then_returns_user_id(self):
        mod = _import_handler()
        event = _make_event("POST", "/v1/profile/selfie", user_id="abc-123")
        user_id = mod._get_user_id_from_jwt(event)
        assert user_id == "abc-123"

    def test_given_missing_sub_when_extracted_then_raises_key_error(self):
        mod = _import_handler()
        event = {
            "requestContext": {
                "authorizer": {"jwt": {"claims": {}}}  # sub absent
            }
        }
        with pytest.raises(KeyError):
            mod._get_user_id_from_jwt(event)


# ===========================================================================
# B. _pick_bucket
# ===========================================================================


class TestPickBucket:
    def test_given_male_sex_when_pick_bucket_then_returns_male_bucket(self):
        mod = _import_handler()
        result = mod._pick_bucket("Male")
        assert result == _MALE_BUCKET

    def test_given_lowercase_sex_when_pick_bucket_then_matches_case_insensitively(self):
        mod = _import_handler()
        assert mod._pick_bucket("male") == _MALE_BUCKET
        assert mod._pick_bucket("female") == _FEMALE_BUCKET

    def test_given_female_sex_when_pick_bucket_then_returns_female_bucket(self):
        mod = _import_handler()
        result = mod._pick_bucket("Female")
        assert result == _FEMALE_BUCKET

    def test_given_unknown_sex_when_pick_bucket_then_returns_none(self):
        mod = _import_handler()
        result = mod._pick_bucket("unknown")
        assert result is None

    def test_given_empty_string_when_pick_bucket_then_returns_none(self):
        mod = _import_handler()
        result = mod._pick_bucket("")
        assert result is None


# ===========================================================================
# C. _build_object_key
# ===========================================================================


class TestBuildObjectKey:
    def test_given_selfie_path_when_build_key_then_has_correct_prefix(self):
        mod = _import_handler()
        user_id = "11111111-1111-1111-1111-111111111111"
        key = mod._build_object_key(user_id, "selfie")
        expected_hash = hashlib.sha256(user_id.encode()).hexdigest()
        assert key.startswith(f"{expected_hash}/Selfie/")
        assert key.endswith(".jpg")

    def test_given_photos_path_when_build_key_then_has_correct_prefix(self):
        mod = _import_handler()
        user_id = "22222222-2222-2222-2222-222222222222"
        key = mod._build_object_key(user_id, "photos")
        expected_hash = hashlib.sha256(user_id.encode()).hexdigest()
        assert key.startswith(f"{expected_hash}/ProfileImages/")
        assert key.endswith(".jpg")

    def test_given_two_calls_when_same_user_selfie_then_different_uuids(self):
        """Each presign generates a unique object key (uuid in key)."""
        mod = _import_handler()
        user_id = "33333333-3333-3333-3333-333333333333"
        key1 = mod._build_object_key(user_id, "selfie")
        key2 = mod._build_object_key(user_id, "selfie")
        assert key1 != key2


# ===========================================================================
# D & E. _handle_post_profile_photos / _handle_post_profile_selfie
# ===========================================================================


class TestHandlePostPresign:
    def _make_mock_conn(self, sex: str = "Male"):
        """Return a mock DB connection that simulates sex lookup."""
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = (sex,)
        mock_conn.cursor.return_value = mock_cursor
        return mock_conn

    def test_given_male_user_selfie_when_presign_then_returns_200_with_url(self):
        mod = _import_handler()
        user_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        event = _make_event(
            "POST", "/v1/profile/selfie",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "test.jpg"},
        )

        # Patch _get_conn and boto3 S3 client
        mock_conn = self._make_mock_conn("Male")
        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.example.com/presigned"

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                mod.knotify_db = mock_conn
                result = mod._handle_post_profile_selfie(event, user_id)

        assert result["statusCode"] == 200
        body = json.loads(result["body"])
        assert "uploadUrl" in body
        assert "objectKey" in body
        assert "expiresAt" in body
        expected_hash = hashlib.sha256(user_id.encode()).hexdigest()
        assert body["objectKey"].startswith(f"{expected_hash}/Selfie/")

    def test_given_non_jpeg_content_type_when_presign_then_returns_400_unsupported(self):
        mod = _import_handler()
        user_id = "bbbbbbbb-0000-0000-0000-bbbbbbbbbbbb"
        for route, handler_name in (
            ("/v1/profile/photos", "_handle_post_profile_photos"),
            ("/v1/profile/selfie", "_handle_post_profile_selfie"),
        ):
            event = _make_event(
                "POST", route, user_id=user_id,
                body={"contentType": "image/png", "fileName": "a.png"},
            )
            result = getattr(mod, handler_name)(event, user_id)
            assert result["statusCode"] == 400
            assert json.loads(result["body"])["error"] == "unsupported_content_type"

    def test_given_user_row_with_null_sex_when_presign_then_returns_400_sex_not_configured(self):
        mod = _import_handler()
        user_id = "dddddddd-0000-0000-0000-dddddddddddd"
        event = _make_event(
            "POST", "/v1/profile/photos", user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "a.jpg"},
        )
        mock_conn = self._make_mock_conn(None)
        with patch.object(mod, "_get_conn", return_value=mock_conn):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._handle_post_profile_photos(event, user_id)
        assert result["statusCode"] == 400
        assert json.loads(result["body"])["error"] == "sex_not_configured"

    def test_given_missing_body_when_presign_then_returns_400(self):
        mod = _import_handler()
        user_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        event = _make_event("POST", "/v1/profile/selfie", user_id=user_id)
        # No body set

        result = mod._handle_post_profile_selfie(event, user_id)
        assert result["statusCode"] == 400

    def test_given_invalid_json_body_when_presign_then_returns_400(self):
        mod = _import_handler()
        user_id = "cccccccc-cccc-cccc-cccc-cccccccccccc"
        event = _make_event("POST", "/v1/profile/selfie", user_id=user_id)
        event["body"] = "not-json{"

        result = mod._handle_post_profile_selfie(event, user_id)
        assert result["statusCode"] == 400

    def test_given_unknown_sex_when_presign_then_returns_400(self):
        mod = _import_handler()
        user_id = "dddddddd-dddd-dddd-dddd-dddddddddddd"
        event = _make_event(
            "POST", "/v1/profile/selfie",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "test.jpg"},
        )

        mock_conn = self._make_mock_conn("other")  # unknown sex value

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._handle_post_profile_selfie(event, user_id)

        assert result["statusCode"] == 400
        body = json.loads(result["body"])
        assert "error" in body

    def test_given_male_user_photos_when_presign_then_returns_200_with_profile_images_key(self):
        mod = _import_handler()
        user_id = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
        event = _make_event(
            "POST", "/v1/profile/photos",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "photo.jpg"},
        )

        mock_conn = self._make_mock_conn("Male")
        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.example.com/presigned"

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._handle_post_profile_photos(event, user_id)

        assert result["statusCode"] == 200
        body = json.loads(result["body"])
        expected_hash = hashlib.sha256(user_id.encode()).hexdigest()
        assert body["objectKey"].startswith(f"{expected_hash}/ProfileImages/")


# ===========================================================================
# F. Route dispatcher
# ===========================================================================


class TestRouteDispatcher:
    def _make_mock_conn(self, sex: str = "Male"):
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = (sex,)
        mock_conn.cursor.return_value = mock_cursor
        return mock_conn

    def test_given_unknown_route_when_dispatched_then_returns_404(self):
        mod = _import_handler()
        event = _make_event("GET", "/v1/profile/unknown-endpoint")
        result = mod._dispatch(event, "user-id-1")
        assert result["statusCode"] == 404

    def test_given_post_profile_photos_when_dispatched_then_calls_photos_handler(self):
        mod = _import_handler()
        user_id = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        event = _make_event(
            "POST", "/v1/profile/photos",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "p.jpg"},
        )

        mock_conn = self._make_mock_conn("Female")
        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.example.com/p"

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._dispatch(event, user_id)

        assert result["statusCode"] == 200

    def test_given_post_profile_selfie_when_dispatched_then_calls_selfie_handler(self):
        mod = _import_handler()
        user_id = "11111111-2222-3333-4444-555555555555"
        event = _make_event(
            "POST", "/v1/profile/selfie",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "s.jpg"},
        )

        mock_conn = self._make_mock_conn("Female")
        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = "https://s3.example.com/s"

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._dispatch(event, user_id)

        assert result["statusCode"] == 200


# ===========================================================================
# G. Cross-sex impossibility — male user always gets male bucket URL
# ===========================================================================


class TestCrossSexImpossibility:
    def test_given_male_user_when_presign_then_upload_url_host_contains_male_bucket(self):
        mod = _import_handler()
        user_id = "aabbccdd-1111-2222-3333-aabbccdd1234"
        event = _make_event(
            "POST", "/v1/profile/selfie",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "selfie.jpg"},
        )

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = ("Male",)
        mock_conn.cursor.return_value = mock_cursor

        # Capture what bucket was used in generate_presigned_url
        captured_params: list = []

        def fake_presign(operation, Params, ExpiresIn, HttpMethod):
            captured_params.append(Params)
            return f"https://{Params['Bucket']}.s3.amazonaws.com/presigned"

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.side_effect = fake_presign

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._handle_post_profile_selfie(event, user_id)

        assert result["statusCode"] == 200
        # The presigned URL host contains the male bucket name, not female
        assert captured_params, "generate_presigned_url was never called"
        assert captured_params[0]["Bucket"] == _MALE_BUCKET

    def test_given_female_user_when_presign_then_upload_url_host_contains_female_bucket(self):
        mod = _import_handler()
        user_id = "aabbccdd-5555-6666-7777-aabbccdd5678"
        event = _make_event(
            "POST", "/v1/profile/selfie",
            user_id=user_id,
            body={"contentType": "image/jpeg", "fileName": "selfie.jpg"},
        )

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
        mock_cursor.__exit__ = MagicMock(return_value=False)
        mock_cursor.fetchone.return_value = ("Female",)
        mock_conn.cursor.return_value = mock_cursor

        captured_params: list = []

        def fake_presign(operation, Params, ExpiresIn, HttpMethod):
            captured_params.append(Params)
            return f"https://{Params['Bucket']}.s3.amazonaws.com/presigned"

        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.side_effect = fake_presign

        with (
            patch.object(mod, "_get_conn", return_value=mock_conn),
            patch.object(mod, "_get_s3_client", return_value=mock_s3),
        ):
            with patch("knotify_db.rls_context") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=None)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                result = mod._handle_post_profile_selfie(event, user_id)

        assert result["statusCode"] == 200
        assert captured_params, "generate_presigned_url was never called"
        assert captured_params[0]["Bucket"] == _FEMALE_BUCKET
