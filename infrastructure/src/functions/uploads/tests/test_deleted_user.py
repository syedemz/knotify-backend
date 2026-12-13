"""A soft-deleted user is refused on every upload path (story 16.F7.2).

After `AdminDisableUser` / deletion, the Cognito access token stays valid until
it expires, so the services must refuse the user themselves. No database is
needed: the fake cursor behaves like `users` does, answering a lookup only when
the SQL carries the `deleted_at IS NULL` condition (or the user is alive).
Real-Postgres cover for the same rule lives in the photos and document tests.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from types import ModuleType
from unittest.mock import MagicMock

import identity_documents as documents
import pytest

_HANDLER_PATH = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "handler.py")
)
DELETED = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
ALIVE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class UsersCursor:
    """Answers `FROM users WHERE user_id = %s` for a live and a soft-deleted user."""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        text = str(sql)
        self.executed.append(text)
        self._row = None
        if "FROM users" in text and params:
            user_id = params[0]
            filtered_to_live = "deleted_at IS NULL" in text
            if user_id == ALIVE or (user_id == DELETED and not filtered_to_live):
                self._row = ("Male",)

    def fetchone(self):
        return self._row

    def writes(self) -> list[str]:
        return [s for s in self.executed if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]


@pytest.fixture(scope="module")
def handler_module() -> ModuleType:
    stub_obs = ModuleType("knotify_obs")
    stub_obs.init_logger = lambda service: MagicMock()
    stub_obs.with_edge_secret = lambda function: function
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, "knotify_obs", stub_obs)
        spec = importlib.util.spec_from_file_location("uploads_deleted_user_under_test", _HANDLER_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


def test_given_deleted_user_when_creating_a_document_upload_then_404_and_nothing_written():
    cur, s3 = UsersCursor(), MagicMock()

    with pytest.raises(documents.DocumentError) as refused:
        documents.create_upload(cur, s3, "bucket", DELETED, "application/pdf", 5000)

    assert (refused.value.status_code, refused.value.error) == (404, "user_not_found")
    assert cur.writes() == []
    s3.generate_presigned_post.assert_not_called()


def test_given_deleted_user_when_completing_a_document_upload_then_404_and_nothing_read_from_s3():
    cur, s3 = UsersCursor(), MagicMock()

    with pytest.raises(documents.DocumentError) as refused:
        documents.complete_upload(cur, s3, "bucket", DELETED, "11111111-1111-4111-8111-111111111111")

    assert (refused.value.status_code, refused.value.error) == (404, "user_not_found")
    assert cur.writes() == []
    assert s3.method_calls == []


def test_given_live_user_when_creating_a_document_upload_then_the_same_fake_lets_it_through():
    cur, s3 = UsersCursor(), MagicMock()
    s3.generate_presigned_post.return_value = {"url": "https://s3.test", "fields": {}}

    created = documents.create_upload(cur, s3, "bucket", ALIVE, "application/pdf", 5000)

    assert created["documentId"]
    assert len(cur.writes()) == 2  # drop the unfinished uploads, record the new one


@pytest.mark.parametrize("upload_type_handler", ["_handle_post_profile_photos", "_handle_post_profile_selfie"])
def test_given_deleted_user_when_presigning_a_legacy_upload_then_400_user_not_found_and_no_url(
    handler_module, monkeypatch, upload_type_handler
):
    cur = UsersCursor()
    conn = MagicMock()
    conn.cursor.return_value = cur
    s3 = MagicMock()
    monkeypatch.setattr(handler_module, "_get_conn", lambda: conn)
    monkeypatch.setattr(handler_module, "_get_s3_client", lambda: s3)
    event = {"body": json.dumps({"contentType": "image/jpeg", "fileName": "a.jpg"})}

    response = getattr(handler_module, upload_type_handler)(event, DELETED)

    assert response["statusCode"] == 400
    assert json.loads(response["body"])["error"] == "user_not_found"
    s3.generate_presigned_url.assert_not_called()
    s3.generate_presigned_post.assert_not_called()
