"""Story 16.F2.7 - GET /v1/bookmarks returns display_photo (PUBLIC tier)."""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from unittest.mock import MagicMock, patch

from knotify_obs import photo_visibility

_HANDLER_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_EDGE = "test-edge-secret"
_ME = str(uuid.uuid4())
_OTHER = str(uuid.uuid4())
_PHOTO = {"kind": "photo", "photo_id": "p", "blurred": True, "urls": {"thumb": "t", "card": "c"}}


def _import_handler():
    spec = importlib.util.spec_from_file_location(
        "bookmarks_display_" + str(id(object())), os.path.join(_HANDLER_DIR, "handler.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _event() -> dict:
    return {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/bookmarks"},
            "authorizer": {"jwt": {"claims": {
                "sub": _ME, "custom:user_sex": "Male", "custom:profile_complete": "true"}}},
        },
        "headers": {"x-knotify-edge-secret": _EDGE},
    }


def test_given_bookmarks_then_display_photo_resolved_at_public_tier_in_one_batch():
    mod = _import_handler()
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchall.return_value = [(_OTHER, "A", "B", "Female", 25, "u", "j", "c", "n", "GB", True)]
    cur.description = [(c,) for c in (
        "user_id", "first_name", "last_name", "sex", "age", "username", "job_title",
        "current_residence_city", "current_residence_country", "resident_country_code",
        "profile_complete_verified")]
    calls = []

    def fake(cursor, owner_ids, viewer_id, tier, **kw):
        calls.append((list(owner_ids), viewer_id, tier))
        return {oid: {"display_photo": dict(_PHOTO)} for oid in owner_ids}

    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(photo_visibility, "resolve_display_photos", side_effect=fake),
        patch.dict(os.environ, {"EDGE_SECRET": _EDGE, "DB_SECRET_NAME": "x"}),
    ):
        response = mod.handler(_event(), None)

    assert response["statusCode"] == 200
    assert calls == [([_OTHER], _ME, photo_visibility.Tier.PUBLIC)]
    item = json.loads(response["body"])["bookmarks"][0]
    assert item["display_photo"] == _PHOTO
    assert "photo_url" not in item and "chosen_profile_avatar" not in item
    sql = cur.execute.call_args_list[0].args[0]
    assert "photo_url" not in sql and "chosen_profile_avatar" not in sql


def test_given_resolver_cannot_load_then_bookmark_gets_default_picture():
    mod = _import_handler()
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchall.return_value = [(_OTHER,)]  # not an owner row: the real resolver fails closed
    cur.description = [("user_id",)]

    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.dict(os.environ, {"EDGE_SECRET": _EDGE, "DB_SECRET_NAME": "x"}),
    ):
        response = mod.handler(_event(), None)

    assert response["statusCode"] == 200
    assert json.loads(response["body"])["bookmarks"][0]["display_photo"] == {"kind": "default"}
