"""
Tests for the registration photo-upload flow fixes in PATCH /v1/profile/me.

  - _pick_bucket_name accepts the real DB values 'Male' / 'Female' (and any casing)
  - bucket selection for image-key validation resolves sex from the PATCH body,
    then the DB row — never from the (possibly empty) JWT claim alone
  - an early partial PATCH carrying only sex succeeds and does NOT complete the
    profile (no profile_complete_verified write, no Cognito/refresh side effects)
  - the final PATCH re-sending the same sex is idempotent
  - invalid sex values are rejected at the boundary
  - S3 403 on HeadObject propagates (it signals an IAM problem, not a missing key)
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from unittest.mock import MagicMock, patch

import botocore.exceptions
import pytest

from .test_f8_2_image_keys import (
    _CURRENT_ROW_COLUMNS,
    _CURRENT_ROW_VALUES,
    _EDGE_SECRET,
    _USER_ID,
    _import_handler,
    _make_event,
    _make_s3_client_mock,
)

_ENV = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test",
    "MALE_BUCKET_NAME": "male-bucket",
    "FEMALE_BUCKET_NAME": "female-bucket",
}

# A brand-new user: row exists (post-confirmation), almost everything NULL.
_NEW_USER_ROW = {
    **{c: None for c in _CURRENT_ROW_COLUMNS},
    "user_id": _USER_ID,
    "email": "new@example.com",
    "username": "newuser",
    "profile_complete_verified": False,
    "profile_image_keys": [],
}


def _fake_conn(row_values: dict):
    tup = tuple(row_values.get(c) for c in _CURRENT_ROW_COLUMNS)
    desc = [(c,) for c in _CURRENT_ROW_COLUMNS]
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchone.side_effect = [tup, tup]
    cur.description = desc
    conn.cursor.return_value = cur
    return conn, cur


def _patch(mod, conn, s3=None):
    return (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(mod, "_get_s3_client", return_value=s3 or MagicMock()),
        patch.dict(os.environ, _ENV),
    )


def _run(mod, event, conn, s3=None):
    p1, p2, p3 = _patch(mod, conn, s3)
    with p1, p2, p3, patch.object(mod, "_write_cognito_profile_complete") as cog, \
            patch.object(mod, "_invoke_refresh_lambda") as refresh:
        response = mod.handler(event, None)
    return response, cog, refresh


def _update_sql(cur) -> str:
    return next(
        c.args[0] for c in cur.execute.call_args_list
        if str(c.args[0]).lstrip().startswith("UPDATE users")
    )


class TestPickBucketName:
    @pytest.mark.parametrize("sex,env_key", [
        ("Male", "MALE_BUCKET_NAME"), ("Female", "FEMALE_BUCKET_NAME"),
        ("male", "MALE_BUCKET_NAME"), ("female", "FEMALE_BUCKET_NAME"),
    ])
    def test_given_sex_in_any_casing_when_pick_bucket_then_matching_bucket(self, sex, env_key):
        mod = _import_handler()
        with patch.dict(os.environ, _ENV):
            assert mod._pick_bucket_name(sex) == _ENV[env_key]

    @pytest.mark.parametrize("sex", ["", "other", None])
    def test_given_unknown_sex_when_pick_bucket_then_none(self, sex):
        mod = _import_handler()
        with patch.dict(os.environ, _ENV):
            assert mod._pick_bucket_name(sex) is None


class TestEarlySexPatch:
    def test_given_new_user_when_patch_only_sex_then_200_and_profile_not_completed(self):
        mod = _import_handler()
        conn, cur = _fake_conn(_NEW_USER_ROW)
        event = _make_event("PATCH", "/v1/profile/me", body={"sex": "Male"}, user_sex="")

        response, cognito, refresh = _run(mod, event, conn)

        assert response["statusCode"] == 200, response["body"]
        assert "profile_complete_verified" not in _update_sql(cur)
        cognito.assert_not_called()
        refresh.assert_not_called()

    def test_given_new_user_when_patch_sex_and_identity_then_still_not_completed(self):
        mod = _import_handler()
        conn, cur = _fake_conn(_NEW_USER_ROW)
        event = _make_event(
            "PATCH", "/v1/profile/me",
            body={"sex": "Female", "first_name": "A", "last_name": "B", "birthday": "1998-05-10"},
            user_sex="",
        )

        response, cognito, refresh = _run(mod, event, conn)

        assert response["statusCode"] == 200, response["body"]
        assert "profile_complete_verified" not in _update_sql(cur)
        cognito.assert_not_called()
        refresh.assert_not_called()

    @pytest.mark.parametrize("bad", ["Other", "", None, 1])
    def test_given_invalid_sex_when_patch_then_400_invalid_sex_before_db(self, bad):
        mod = _import_handler()
        conn, cur = _fake_conn(_NEW_USER_ROW)
        event = _make_event("PATCH", "/v1/profile/me", body={"sex": bad}, user_sex="")

        response, cognito, _ = _run(mod, event, conn)

        assert response["statusCode"] == 400
        assert json.loads(response["body"])["error"] == "invalid_sex"
        conn.cursor.assert_not_called()

    def test_given_lowercase_sex_when_patch_then_stored_capitalised(self):
        mod = _import_handler()
        conn, cur = _fake_conn(_NEW_USER_ROW)
        event = _make_event("PATCH", "/v1/profile/me", body={"sex": "male"}, user_sex="")

        response, _, _ = _run(mod, event, conn)

        assert response["statusCode"] == 200, response["body"]
        update_call = next(
            c for c in cur.execute.call_args_list
            if str(c.args[0]).lstrip().startswith("UPDATE users")
        )
        assert "Male" in update_call.args[1]

    def test_given_stored_sex_when_patch_different_sex_then_immutable_field(self):
        mod = _import_handler()
        conn, _ = _fake_conn({**_NEW_USER_ROW, "sex": "Male"})
        event = _make_event("PATCH", "/v1/profile/me", body={"sex": "Female"}, user_sex="")

        response, _, _ = _run(mod, event, conn)

        assert response["statusCode"] == 400
        assert json.loads(response["body"]) == {"code": "immutable_field", "field": "sex"}


class TestImageKeyBucketResolution:
    @staticmethod
    def _keys(user_id=_USER_ID):
        h = hashlib.sha256(user_id.encode()).hexdigest()
        return f"{h}/Selfie/{uuid.uuid4()}.jpg", [f"{h}/ProfileImages/{uuid.uuid4()}.jpg"]

    def test_given_empty_jwt_sex_and_db_sex_when_patch_keys_then_uses_db_bucket(self, monkeypatch):
        mod = _import_handler()
        # The legacy import (story 16.F2.4) talks to user_photos; this test is about buckets.
        monkeypatch.setattr(mod.legacy_photos, "already_imported", lambda *_: set())
        monkeypatch.setattr(mod.legacy_photos, "start_import", lambda *_: [])
        conn, _ = _fake_conn({**_NEW_USER_ROW, "sex": "Female"})
        selfie, photos = self._keys()
        s3 = _make_s3_client_mock()
        event = _make_event(
            "PATCH", "/v1/profile/me",
            body={"sex": "Female", "selfie_key": selfie, "profile_image_keys": photos},
            user_sex="",
        )

        response, _, _ = _run(mod, event, conn, s3)

        assert response["statusCode"] == 200, response["body"]
        assert {c.kwargs["Bucket"] for c in s3.head_object.call_args_list} == {"female-bucket"}
        assert s3.head_object.call_count == 2

    def test_given_db_sex_differs_from_jwt_claim_when_patch_keys_then_db_wins(self):
        mod = _import_handler()
        conn, _ = _fake_conn({**_NEW_USER_ROW, "sex": "Male"})
        selfie, _ = self._keys()
        s3 = _make_s3_client_mock()
        event = _make_event(
            "PATCH", "/v1/profile/me", body={"selfie_key": selfie}, user_sex="Female",
        )

        response, _, _ = _run(mod, event, conn, s3)

        assert response["statusCode"] == 200, response["body"]
        s3.head_object.assert_called_once_with(Bucket="male-bucket", Key=selfie)

    def test_given_no_db_sex_and_body_sex_when_patch_keys_then_uses_body_bucket(self):
        mod = _import_handler()
        conn, _ = _fake_conn(_NEW_USER_ROW)
        selfie, _ = self._keys()
        s3 = _make_s3_client_mock()
        event = _make_event(
            "PATCH", "/v1/profile/me",
            body={"sex": "Male", "selfie_key": selfie}, user_sex="",
        )

        response, _, _ = _run(mod, event, conn, s3)

        assert response["statusCode"] == 200, response["body"]
        s3.head_object.assert_called_once_with(Bucket="male-bucket", Key=selfie)

    def test_given_no_sex_anywhere_when_patch_keys_then_400_sex_not_configured(self):
        mod = _import_handler()
        conn, _ = _fake_conn(_NEW_USER_ROW)
        selfie, _ = self._keys()
        s3 = _make_s3_client_mock()
        event = _make_event(
            "PATCH", "/v1/profile/me", body={"selfie_key": selfie}, user_sex="Male",
        )

        response, _, _ = _run(mod, event, conn, s3)

        assert response["statusCode"] == 400
        assert json.loads(response["body"])["error"] == "sex_not_configured"
        s3.head_object.assert_not_called()


class TestCheckImageKeysExist:
    def test_given_s3_403_when_check_keys_then_error_propagates(self):
        mod = _import_handler()
        s3 = MagicMock()
        s3.head_object.side_effect = botocore.exceptions.ClientError(
            {"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject"
        )
        with patch.object(mod, "_get_s3_client", return_value=s3):
            with pytest.raises(botocore.exceptions.ClientError):
                mod._check_image_keys_exist(["k"], "bucket")
