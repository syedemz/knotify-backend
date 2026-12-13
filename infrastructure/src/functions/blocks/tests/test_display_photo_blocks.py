"""Story 16.F2.7 - GET /v1/blocks returns display_photo (PUBLIC tier)."""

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
        "blocks_display_" + str(id(object())), os.path.join(_HANDLER_DIR, "handler.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _event() -> dict:
    return {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/blocks"},
            "authorizer": {"jwt": {"claims": {
                "sub": _ME, "custom:user_sex": "Male", "custom:profile_complete": "true"}}},
        },
        "headers": {"x-knotify-edge-secret": _EDGE},
    }


def _conn(rows, columns):
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchall.return_value = rows
    cur.description = [(c,) for c in columns]
    return conn, cur


_COLUMNS = ("user_id", "created_at", "first_name", "last_name", "sex", "age", "job_title")
_ENV = {"EDGE_SECRET": _EDGE, "DB_SECRET_NAME": "x", "TABLE_CHAT_ROOMS": "ChatRooms"}


def test_given_blocked_users_then_display_photo_at_public_tier_and_no_photo_url():
    mod = _import_handler()
    conn, cur = _conn([(_OTHER, "2026-01-01", "E", "S", "Female", 23, "Eng")], _COLUMNS)
    calls = []

    def fake(cursor, owner_ids, viewer_id, tier, **kw):
        calls.append((list(owner_ids), viewer_id, tier))
        return {oid: {"display_photo": dict(_PHOTO)} for oid in owner_ids}

    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(photo_visibility, "resolve_display_photos", side_effect=fake),
        patch.dict(os.environ, _ENV),
    ):
        response = mod.handler(_event(), None)

    assert response["statusCode"] == 200
    assert calls == [([_OTHER], _ME, photo_visibility.Tier.PUBLIC)]
    item = json.loads(response["body"])["blocks"][0]
    assert item["display_photo"] == _PHOTO
    assert "photo_url" not in item
    assert "photo_url" not in cur.execute.call_args_list[0].args[0]


def test_given_blocked_user_row_deleted_then_default_picture():
    mod = _import_handler()
    conn, _ = _conn([(_OTHER, "2026-01-01", None, None, None, None, None)], _COLUMNS)

    def fake(cursor, owner_ids, viewer_id, tier, **kw):
        return {oid: {"display_photo": {"kind": "default"}} for oid in owner_ids}

    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(photo_visibility, "resolve_display_photos", side_effect=fake),
        patch.dict(os.environ, _ENV),
    ):
        response = mod.handler(_event(), None)

    assert json.loads(response["body"])["blocks"][0]["display_photo"] == {"kind": "default"}
