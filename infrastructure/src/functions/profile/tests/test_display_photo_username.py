"""Story 16.F2.7 - GET /v1/profiles?username= returns display_photo (PUBLIC tier)."""

from __future__ import annotations

import importlib.util
import json
import os
from unittest.mock import MagicMock, patch

from knotify_obs import photo_visibility

_HANDLER_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_EDGE = "test-edge-secret-value"
_ME = "aaaaaaaa-0000-4000-8000-000000000001"
_OTHER = "bbbbbbbb-0000-4000-8000-000000000002"
_PHOTO = {"kind": "photo", "photo_id": "p", "blurred": True, "urls": {"thumb": "t", "card": "c"}}
_COLUMNS = (
    "user_id", "first_name", "last_name", "sex", "age", "current_residence_city",
    "current_residence_country", "job_title", "profile_complete_verified",
    "resident_country_code", "username",
)


def _import_handler():
    spec = importlib.util.spec_from_file_location(
        "profile_display_" + str(id(object())), os.path.join(_HANDLER_DIR, "handler.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_given_username_match_then_display_photo_public_tier_and_no_legacy_fields():
    mod = _import_handler()
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cur
    cur.fetchone.return_value = (_OTHER, "A", "B", "Female", 25, "c", "GB", "j", True, "GB", "zed")
    cur.description = [(c,) for c in _COLUMNS]
    calls = []

    def fake(cursor, owner_ids, viewer_id, tier, **kw):
        calls.append((list(owner_ids), viewer_id, tier))
        return {oid: {"display_photo": dict(_PHOTO)} for oid in owner_ids}

    event = {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/profiles"},
            "authorizer": {"jwt": {"claims": {"sub": _ME, "custom:user_sex": "Male"}}},
        },
        "headers": {"x-knotify-edge-secret": _EDGE},
        "queryStringParameters": {"username": "zed"},
    }

    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(photo_visibility, "resolve_display_photos", side_effect=fake),
        patch.dict(os.environ, {"EDGE_SECRET": _EDGE, "DB_SECRET_NAME": "x"}),
    ):
        response = mod.handler(event, None)

    assert response["statusCode"] == 200
    assert calls == [([_OTHER], _ME, photo_visibility.Tier.PUBLIC)]
    body = json.loads(response["body"])
    assert body["display_photo"] == _PHOTO
    assert body["username"] == "zed"
    assert "photo_url" not in body and "chosen_profile_avatar" not in body
    assert "photo_url" not in cur.execute.call_args_list[0].args[0]
