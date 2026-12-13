"""Story 16.F2.8 - GET /v1/profile/me returns display_photo at SELF tier + settings."""

from __future__ import annotations

import importlib.util
import json
import os
from unittest.mock import MagicMock, patch

from knotify_obs import photo_visibility

_HANDLER_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_EDGE = "test-edge-secret-value"
_ME = "aaaaaaaa-0000-4000-8000-000000000001"
_COLUMNS = (
    "user_id", "first_name", "photo_url", "chosen_profile_avatar",
    "public_photos_visible", "friends_photos_visible", "avatar_active", "selfie_key",
)
_SELF_PHOTO = {"kind": "photo", "photo_id": "p", "blurred": False, "urls": {"card": "c"}}


def _import_handler():
    spec = importlib.util.spec_from_file_location(
        "profile_me_photo_" + str(id(object())), os.path.join(_HANDLER_DIR, "handler.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _get_me(row):
    mod = _import_handler()
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchone.return_value = row
    cur.fetchall.return_value = []
    cur.description = [(c,) for c in _COLUMNS]
    calls = []

    def fake(cursor, owner_ids, viewer_id, tier, **kw):
        calls.append((list(owner_ids), viewer_id, tier))
        return {oid: {"display_photo": dict(_SELF_PHOTO)} for oid in owner_ids}

    event = {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/profile/me"},
            "authorizer": {"jwt": {"claims": {"sub": _ME, "custom:user_sex": "Male"}}},
        },
        "headers": {"x-knotify-edge-secret": _EDGE},
    }
    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(photo_visibility, "resolve_display_photos", side_effect=fake),
        patch.dict(os.environ, {"EDGE_SECRET": _EDGE, "DB_SECRET_NAME": "x"}),
    ):
        response = mod.handler(event, None)
    return response, calls, cur


def test_given_own_profile_then_self_tier_display_photo_and_settings():
    row = (_ME, "A", "legacy/key.jpg", "male1", False, True, True, "h/Selfie/s.jpg")

    response, calls, _ = _get_me(row)

    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert calls == [([_ME], _ME, photo_visibility.Tier.SELF)]
    assert body["display_photo"] == _SELF_PHOTO
    assert body["public_photos_visible"] is False
    assert body["friends_photos_visible"] is True
    assert body["avatar_active"] is True
    assert body["avatar_key"] == "male1"
    assert "photo_url" not in body and "chosen_profile_avatar" not in body
    assert "gallery" not in body


def test_given_own_profile_sql_then_settings_columns_selected_and_photo_url_not():
    _, _, cur = _get_me((_ME, "A", None, None, True, False, False, None))

    sql = next(c.args[0] for c in cur.execute.call_args_list if "FROM users" in c.args[0])
    for column in ("public_photos_visible", "friends_photos_visible", "avatar_active"):
        assert column in sql
    assert "photo_url" not in sql
