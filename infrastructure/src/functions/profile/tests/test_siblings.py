"""
Siblings on /v1/profile/me — QA fix.

  - PATCH accepts `siblings` (full-replace semantics) in the same transaction
    as the users UPDATE: DELETE then INSERT per row.
  - A siblings-only PATCH is valid (no `no_valid_fields`, no empty SET list).
  - GET and the PATCH 200 response include `siblings` in wire shape
    { name, sibling_age, marital_status, gender, profession }.
  - Bad shapes are rejected with 400 before any database access.

External collaborators (psycopg2 connection) are always mocked.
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
_EDGE_SECRET = "test-edge-secret-value"
_USER_ID = "user-sub-1234"
_ENV = {
    "EDGE_SECRET": _EDGE_SECRET,
    "DB_SECRET_NAME": "test",
    "USER_POOL_ID": "eu-central-1_TESTPOOL",
}

_SIBLING = {
    "name": "Aisha",
    "sibling_age": "28",
    "marital_status": "Married",
    "gender": "Female",
    "profession": "Doctor",
}


def _import_handler() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "profile_handler_siblings_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _event(method: str, path: str = "/v1/profile/me", body: dict | None = None) -> dict:
    event: dict = {
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {
                "jwt": {"claims": {"sub": _USER_ID, "custom:user_sex": "Male"}}
            },
        },
        "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


_COLUMNS = ["user_id", "first_name", "profile_complete_verified", "sex"]
_PROFILE_ROW = (_USER_ID, "Test", True, "Male")


def _sibling_tuple(sibling: dict) -> tuple:
    return (
        sibling["name"],
        sibling["sibling_age"],
        sibling["marital_status"],
        sibling["gender"],
        sibling["profession"],
    )


def _fake_conn(stored_siblings: list[dict] | None = None):
    """Connection whose cursor serves a profile row, then the sibling rows."""
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchone.side_effect = [_PROFILE_ROW, _PROFILE_ROW]
    cur.fetchall.return_value = [_sibling_tuple(s) for s in (stored_siblings or [])]
    cur.description = [(c,) for c in _COLUMNS]
    conn.cursor.return_value = cur
    return conn, cur


def _run(mod, event, conn):
    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.dict(os.environ, _ENV),
    ):
        return mod.handler(event, None)


def _sql_calls(cur, fragment: str) -> list:
    return [c for c in cur.execute.call_args_list if fragment in str(c.args[0])]


class TestPatchSiblingsPersistence:
    def test_given_siblings_only_patch_then_200_not_no_valid_fields(self):
        mod = _import_handler()
        conn, cur = _fake_conn([_SIBLING])

        response = _run(mod, _event("PATCH", body={"siblings": [_SIBLING]}), conn)

        assert response["statusCode"] == 200, response["body"]

    def test_given_siblings_only_patch_then_users_update_has_no_empty_set_list(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        _run(mod, _event("PATCH", body={"siblings": []}), conn)

        update = _sql_calls(cur, "UPDATE users")[0].args[0]
        assert "SET updated_at = NOW()" in update
        assert "SET ," not in update

    def test_given_siblings_then_delete_precedes_inserts_in_same_transaction(self):
        mod = _import_handler()
        conn, cur = _fake_conn()
        second = {**_SIBLING, "name": "Bilal", "gender": "Male"}

        _run(mod, _event("PATCH", body={"siblings": [_SIBLING, second]}), conn)

        statements = [str(c.args[0]) for c in cur.execute.call_args_list]
        delete_idx = next(i for i, s in enumerate(statements) if "DELETE FROM siblings" in s)
        insert_idx = [i for i, s in enumerate(statements) if "INSERT INTO siblings" in s]
        assert len(insert_idx) == 2
        assert delete_idx < min(insert_idx)
        delete_params = _sql_calls(cur, "DELETE FROM siblings")[0].args[1]
        assert delete_params == (_USER_ID,)
        first_insert_params = _sql_calls(cur, "INSERT INTO siblings")[0].args[1]
        assert first_insert_params == (_USER_ID, "Aisha", "Female", "28", "Married", "Doctor")

    def test_given_empty_siblings_then_rows_deleted_and_none_inserted(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        response = _run(mod, _event("PATCH", body={"siblings": []}), conn)

        assert response["statusCode"] == 200
        assert len(_sql_calls(cur, "DELETE FROM siblings")) == 1
        assert _sql_calls(cur, "INSERT INTO siblings") == []

    def test_given_patch_without_siblings_then_siblings_untouched(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        _run(mod, _event("PATCH", body={"job_title": "Engineer"}), conn)

        assert _sql_calls(cur, "DELETE FROM siblings") == []
        assert _sql_calls(cur, "INSERT INTO siblings") == []

    def test_given_siblings_with_other_fields_then_users_columns_still_updated(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        _run(
            mod,
            _event("PATCH", body={"job_title": "Engineer", "siblings": [_SIBLING]}),
            conn,
        )

        update = _sql_calls(cur, "UPDATE users")[0].args[0]
        assert "job_title = %s" in update
        assert "siblings" not in update


class TestSiblingsInResponses:
    def test_given_stored_siblings_then_patch_response_lists_them_in_wire_shape(self):
        mod = _import_handler()
        conn, cur = _fake_conn([_SIBLING])

        response = _run(mod, _event("PATCH", body={"siblings": [_SIBLING]}), conn)

        assert json.loads(response["body"])["siblings"] == [_SIBLING]

    def test_given_siblings_select_then_ordered_by_created_at_then_sibling_id(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        _run(mod, _event("PATCH", body={"siblings": []}), conn)

        select = _sql_calls(cur, "FROM siblings")
        select = [c for c in select if "SELECT" in str(c.args[0])][0].args[0]
        assert "ORDER BY created_at, sibling_id" in select

    def test_given_get_profile_me_then_siblings_included(self):
        mod = _import_handler()
        conn, cur = _fake_conn([_SIBLING])
        cur.fetchone.side_effect = [_PROFILE_ROW]

        response = _run(mod, _event("GET"), conn)

        body = json.loads(response["body"])
        assert body["siblings"] == [_SIBLING]
        assert body["user_id"] == _USER_ID

    def test_given_no_siblings_then_get_returns_empty_list(self):
        mod = _import_handler()
        conn, cur = _fake_conn([])
        cur.fetchone.side_effect = [_PROFILE_ROW]

        response = _run(mod, _event("GET"), conn)

        assert json.loads(response["body"])["siblings"] == []


class TestSiblingsValidation:
    @pytest.mark.parametrize(
        "bad_value",
        [
            "Aisha",
            {"name": "Aisha"},
            ["Aisha"],
            [{"name": "A", "hobby": "x"}],
            [{"name": 5}],
            [{"name": ["A"]}],
            [_SIBLING] * 21,
        ],
    )
    def test_given_bad_siblings_shape_then_400_and_no_database_access(self, bad_value):
        mod = _import_handler()
        conn, cur = _fake_conn()

        response = _run(mod, _event("PATCH", body={"siblings": bad_value}), conn)

        assert response["statusCode"] == 400
        assert json.loads(response["body"])["error"] == "invalid_siblings"
        conn.cursor.assert_not_called()

    def test_given_null_field_values_then_accepted(self):
        mod = _import_handler()
        conn, cur = _fake_conn()
        sparse = {"name": "Aisha", "sibling_age": None}

        response = _run(mod, _event("PATCH", body={"siblings": [sparse]}), conn)

        assert response["statusCode"] == 200
        params = _sql_calls(cur, "INSERT INTO siblings")[0].args[1]
        assert params == (_USER_ID, "Aisha", None, None, None, None)

    def test_given_exactly_20_siblings_then_accepted(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        response = _run(mod, _event("PATCH", body={"siblings": [_SIBLING] * 20}), conn)

        assert response["statusCode"] == 200

    def test_given_empty_body_still_no_valid_fields(self):
        mod = _import_handler()
        conn, cur = _fake_conn()

        response = _run(mod, _event("PATCH", body={"unknown": 1}), conn)

        assert response["statusCode"] == 400
        assert json.loads(response["body"])["error"] == "no_valid_fields"
