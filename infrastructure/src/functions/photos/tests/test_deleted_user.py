"""A soft-deleted user cannot create or complete a gallery photo (story 16.F7.2).

Cognito access tokens outlive `AdminDisableUser`, so a deleted user could still
reach these routes until the token expires. The handler must answer 404
`user_not_found` before it writes a row, presigns an upload or starts
processing. No database is needed: the fake cursor behaves like `users` does,
answering a lookup only when the SQL carries `deleted_at IS NULL` (or the user
is alive). The same rule against real Postgres is covered by the
`soft_delete_aurora` real-DB tests and the gallery tests.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from contextlib import contextmanager
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_FUNCTION_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DELETED = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
ALIVE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
PHOTO_ID = "11111111-1111-4111-8111-111111111111"


class UsersCursor:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self._row = None

    def execute(self, sql, params=None):
        text = str(sql)
        self.executed.append(text)
        self._row = None
        if "FROM users" in text and params:
            filtered_to_live = "deleted_at IS NULL" in text
            if params[0] == ALIVE or (params[0] == DELETED and not filtered_to_live):
                self._row = ("Male", True)

    def fetchone(self):
        return self._row

    def writes(self) -> list[str]:
        return [s for s in self.executed if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]


@pytest.fixture(scope="module")
def handler_module() -> ModuleType:
    stub_obs = ModuleType("knotify_obs")
    stub_obs.init_logger = lambda service: MagicMock()
    stub_obs.with_edge_secret = lambda function: function
    stub_obs.sign_photo_url = lambda key, owner: f"https://cf.test/{key}"
    path = os.path.normpath(os.path.join(
        _FUNCTION_DIR, "..", "..", "layers", "observability", "knotify_obs", "reference_enums.py"))
    spec = importlib.util.spec_from_file_location("knotify_obs.reference_enums", path)
    enums = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(enums)
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "knotify_obs", stub_obs)
        patch.setitem(sys.modules, "knotify_obs.reference_enums", enums)
        spec = importlib.util.spec_from_file_location(
            "photos_deleted_user_under_test", os.path.join(_FUNCTION_DIR, "handler.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


@pytest.fixture
def fakes(handler_module, monkeypatch):
    cur, s3, lam = UsersCursor(), MagicMock(), MagicMock()

    @contextmanager
    def transaction(user_id):
        yield cur

    monkeypatch.setattr(handler_module, "_transaction", transaction)
    monkeypatch.setattr(handler_module, "_get_s3_client", lambda: s3)
    monkeypatch.setattr(handler_module, "_get_lambda_client", lambda: lam)
    return cur, s3, lam


def _call(handler_module, method: str, path: str, user_id: str) -> dict:
    event = {
        "headers": {},
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {"jwt": {"claims": {"sub": user_id}}},
        },
    }
    return handler_module.handler(event, None)


@pytest.mark.parametrize(
    "method, path",
    [("POST", "/v1/profile/gallery"), ("POST", f"/v1/profile/gallery/{PHOTO_ID}/complete")],
    ids=["presign", "complete"],
)
def test_given_deleted_user_when_creating_or_completing_a_photo_then_404_and_nothing_happens(
    handler_module, fakes, method, path
):
    cur, s3, lam = fakes

    response = _call(handler_module, method, path, DELETED)

    assert response["statusCode"] == 404
    assert json.loads(response["body"])["error"] == "user_not_found"
    assert cur.writes() == []
    s3.generate_presigned_post.assert_not_called()
    lam.invoke.assert_not_called()


def test_given_live_and_deleted_user_when_reading_the_user_row_then_only_the_live_one_is_found():
    import photo_repository as repository

    assert repository.get_user(UsersCursor(), ALIVE, lock=True) is not None
    assert repository.get_user(UsersCursor(), DELETED, lock=True) is None
