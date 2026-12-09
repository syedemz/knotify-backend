"""
GET /v1/profiles/{userId} — relationship-gated view.

  blocked (either direction)  -> 404
  friends                     -> view "full": full profile + preferences +
                                 siblings + phone_number
  pending request (either way)-> view "request": same, WITHOUT phone_number
  stranger                    -> view "deck": 13 deck fields only

The psycopg2 connection is mocked; the fake cursor answers by SQL fragment.
"""

from __future__ import annotations

import importlib.util
import json
import os
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)
_ENV = {
    "EDGE_SECRET": "test-edge-secret-value",
    "DB_SECRET_NAME": "test",
    "USER_POOL_ID": "eu-central-1_TESTPOOL",
}
_CALLER = "11111111-1111-1111-1111-111111111111"
_TARGET = "22222222-2222-2222-2222-222222222222"

_FORBIDDEN = (
    "email", "selfie_key", "profile_image_keys", "deck_filter_preferences",
    "inbound_profession_filter_enabled", "inbound_profession_filter_values",
    "preference_vector", "deleted_at",
)
_SIBLING = {
    "name": "Aisha", "sibling_age": "28", "marital_status": "Married",
    "gender": "Female", "profession": "Doctor",
}
_PREFERENCES = {"about_me": "Hello", "personalityTraits": ["kind"]}


def _import_handler() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "profile_handler_by_id_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _event() -> dict:
    return {
        "requestContext": {
            "http": {"method": "GET", "path": f"/v1/profiles/{_TARGET}"},
            "authorizer": {
                "jwt": {"claims": {"sub": _CALLER, "custom:user_sex": "Male"}}
            },
        },
        "headers": {"x-knotify-edge-secret": _ENV["EDGE_SECRET"]},
        "pathParameters": {"userId": _TARGET},
    }


class _FakeCursor:
    """Serves relationship flags, the profile row for the SQL used, siblings."""

    def __init__(self, relationship, user_exists=True):
        self.relationship = relationship
        self.user_exists = user_exists
        self.executed: list[str] = []
        self.description = None
        self._result = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.executed.append(sql)
        if "AS request_pending" in sql:
            self._result = [self.relationship]
        elif "FROM siblings" in sql:
            self._result = [("Aisha", "28", "Married", "Female", "Doctor")]
        elif "FROM users" not in sql:
            self._result = []  # RLS context statements
        else:
            columns = self._columns(sql)
            self.description = [(c,) for c in columns]
            self._result = (
                [tuple(f"v_{c}" if c != "preferences" else _PREFERENCES for c in columns)]
                if self.user_exists
                else []
            )

    @staticmethod
    def _columns(sql: str) -> list[str]:
        select = sql.split("SELECT", 1)[1].split("FROM users", 1)[0]
        return [c.strip() for c in select.replace("\n", " ").split(",") if c.strip()]

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return self._result


def _get(relationship, user_exists=True):
    mod = _import_handler()
    cur = _FakeCursor(relationship, user_exists)
    conn = MagicMock()
    conn.cursor.return_value = cur
    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.dict(os.environ, _ENV),
    ):
        response = mod.handler(_event(), None)
    return response, cur


# (blocked, friends, request_pending)
_FRIENDS = (False, True, False)
_PENDING = (False, False, True)
_STRANGER = (False, False, False)


class TestBlocked:
    @pytest.mark.parametrize("flags", [(True, False, False), (True, True, False), (True, False, True)])
    def test_given_block_then_404_not_found_and_profile_never_read(self, flags):
        response, cur = _get(flags)

        assert response["statusCode"] == 404
        assert json.loads(response["body"]) == {"error": "not_found"}
        assert not any("FROM users" in s for s in cur.executed)


class TestFriendView:
    def test_given_friends_then_view_full_with_phone_preferences_siblings(self):
        response, _ = _get(_FRIENDS)

        body = json.loads(response["body"])
        assert response["statusCode"] == 200
        assert body["view"] == "full"
        assert body["phone_number"] == "v_phone_number"
        assert body["preferences"] == _PREFERENCES
        assert body["siblings"] == [_SIBLING]
        for field in ("religion", "education_level", "fathers_name", "family_residence_address",
                      "employer_name", "first_name", "user_id"):
            assert field in body

    def test_given_friends_then_internal_fields_never_returned(self):
        response, cur = _get(_FRIENDS)

        body = json.loads(response["body"])
        for field in _FORBIDDEN:
            assert field not in body
        select_list = next(s for s in cur.executed if "FROM users" in s).split("FROM users")[0]
        for field in _FORBIDDEN:
            assert field not in select_list


class TestPendingRequestView:
    def test_given_pending_request_then_view_request_without_phone(self):
        response, _ = _get(_PENDING)

        body = json.loads(response["body"])
        assert response["statusCode"] == 200
        assert body["view"] == "request"
        assert "phone_number" not in body
        assert body["preferences"] == _PREFERENCES
        assert body["siblings"] == [_SIBLING]
        assert body["religion"] == "v_religion"

    def test_given_pending_request_then_internal_fields_never_returned(self):
        response, cur = _get(_PENDING)

        body = json.loads(response["body"])
        for field in _FORBIDDEN:
            assert field not in body

    def test_given_relationship_sql_then_pending_is_either_direction(self):
        _, cur = _get(_PENDING)

        sql = next(s for s in cur.executed if "AS request_pending" in s)
        assert "AS request_pending" in sql
        assert "status = 'pending'" in sql
        assert "from_user_id = %(caller)s::uuid AND to_user_id = %(target)s::uuid" in sql
        assert "from_user_id = %(target)s::uuid AND to_user_id = %(caller)s::uuid" in sql


class TestStrangerView:
    def test_given_stranger_then_deck_view_only(self):
        response, cur = _get(_STRANGER)

        body = json.loads(response["body"])
        assert response["statusCode"] == 200
        assert body["view"] == "deck"
        assert set(body) == {
            "user_id", "age", "chosen_profile_avatar", "current_residence_city",
            "current_residence_country", "first_name", "last_name", "job_title",
            "photo_url", "profile_complete_verified", "resident_country_code",
            "sex", "username", "view",
        }
        assert not any("FROM siblings" in s for s in cur.executed)

    def test_given_stranger_then_still_requires_profile_complete_verified(self):
        _, cur = _get(_STRANGER)

        deck_sql = next(s for s in cur.executed if "FROM users" in s)
        assert "profile_complete_verified = true" in deck_sql


class TestNotFound:
    @pytest.mark.parametrize("flags", [_FRIENDS, _PENDING, _STRANGER])
    def test_given_unknown_user_then_404(self, flags):
        response, _ = _get(flags, user_exists=False)

        assert response["statusCode"] == 404
        assert json.loads(response["body"]) == {"error": "not_found"}
