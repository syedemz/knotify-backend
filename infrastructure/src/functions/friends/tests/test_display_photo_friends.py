"""Story 16.F2.8 - GET /v1/friends returns display_photo at FRIEND tier."""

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
_FRIEND = str(uuid.uuid4())
_PHOTO = {"kind": "photo", "photo_id": "p", "blurred": False, "urls": {"thumb": "t", "card": "c"}}
_COLUMNS = ("user_id", "first_name", "last_name", "sex", "age", "username", "photos_shared_by_me")


def _import_handler():
    spec = importlib.util.spec_from_file_location(
        "friends_display_" + str(id(object())), os.path.join(_HANDLER_DIR, "handler.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _get_friends():
    mod = _import_handler()
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchall.return_value = [(_FRIEND, "A", "B", "Female", 25, "zed", True)]
    cur.description = [(c,) for c in _COLUMNS]
    calls = []

    def fake(cursor, owner_ids, viewer_id, tier, **kw):
        calls.append((list(owner_ids), viewer_id, tier))
        return {oid: {"display_photo": dict(_PHOTO)} for oid in owner_ids}

    event = {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/friends"},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": _ME,
                        "custom:user_sex": "Male",
                        "custom:profile_complete": "true",
                    }
                }
            },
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


def test_given_friends_then_display_photo_at_friend_tier_in_one_batch():
    response, calls, _ = _get_friends()

    assert response["statusCode"] == 200
    assert calls == [([_FRIEND], _ME, photo_visibility.Tier.FRIEND)]
    friend = json.loads(response["body"])["friends"][0]
    assert friend["display_photo"] == _PHOTO
    assert friend["photos_shared_by_me"] is True
    assert "gallery" not in friend


def test_given_friends_sql_then_legacy_photo_columns_not_selected():
    _, _, cur = _get_friends()

    sql = next(c.args[0] for c in cur.execute.call_args_list if "friends_as_a" in str(c.args[0]))
    assert "photo_url" not in sql
    assert "chosen_profile_avatar" not in sql
