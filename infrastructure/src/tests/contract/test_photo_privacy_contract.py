"""Story 16.F2.8 - photo privacy contract.

Every endpoint that returns another user's photo is driven through its REAL
handler and the REAL resolver (`knotify_obs.photo_visibility`); only the
database cursor (rows by SQL text) and the URL signer are replaced. For every
combination of the owner's toggles (public, friends, avatar active, grant, has a
ready photo) the JSON body is scanned. When the viewer is NOT entitled to a
clear photo, none of these may appear anywhere in the body:

    ProfileImages/   Incoming/   Selfie/   clear_

(`blur_` keys under MainProfilePic/ are the allowed blurred result.) The same
scan also proves the scanner works: an entitled viewer's body does contain
`clear_`.

Endpoints covered: GET /v1/friends, GET /v1/profiles/{id} (views full, request,
deck), GET /v1/profiles?username=, GET /v1/bookmarks, GET /v1/blocks. The deck
and search (GET /v1/match/deck, POST /v1/match/search) are scanned the same way
in functions/match/tests/test_deck_display_photo_unit.py and notifications in
functions/notifications/tests/test_handler_unit.py; all of them call the same
`attach_display_photos`.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest
from knotify_obs import photo_visibility

_FUNCTIONS = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "functions")
)
_EDGE = "test-edge-secret-value"
_ME = "11111111-1111-4111-8111-111111111111"
_OWNER = "22222222-2222-4222-8222-222222222222"
_PHOTO_ID = "33333333-3333-4333-8333-333333333333"
_GALLERY_IDS = [_PHOTO_ID, "44444444-4444-4444-8444-444444444444"]

FORBIDDEN = ("ProfileImages/", "Incoming/", "Selfie/", "clear_")

# (public, friends, avatar_active, grant, has_photo)
OWNER_STATES = list(itertools.product([False, True], repeat=5))


def _sign(key, bucket_owner, expires_epoch=None):
    return f"https://cdn.test/{key}?Expires={expires_epoch}"


class ContractCursor:
    """Answers the resolver's queries from the owner state and the handler's own by SQL text."""

    def __init__(self, state, page_columns, page_row, *, relationship=None):
        self.state = state
        self.page_columns = page_columns
        self.page_row = page_row
        self.relationship = relationship
        self.description = None
        self._all: list = []
        self._one = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        text = str(sql)
        public, friends, avatar_active, grant, has_photo = self.state
        if "photo_access_grants" in text and "u.public_photos_visible" in text:
            self._all = [
                (
                    _OWNER, "Female", public, friends, avatar_active,
                    "female3" if avatar_active else None,
                    _PHOTO_ID if has_photo else None, grant,
                )
            ]
        elif "FROM user_photos" in text and "is_main" in text:
            self._all = (
                [(_OWNER, pid, i == 0) for i, pid in enumerate(_GALLERY_IDS)] if has_photo else []
            )
        elif "AS request_pending" in text:
            self._one = self.relationship
        elif "FROM siblings" in text:
            self._all = []
        elif text.lstrip().upper().startswith(("SELECT", "WITH")):
            self.description = [(c,) for c in self.page_columns]
            self._all = [self.page_row]
            self._one = self.page_row
        else:
            self._all, self._one = [], None

    def fetchall(self):
        return self._all

    def fetchone(self):
        return self._one


def _load(function: str):
    spec = importlib.util.spec_from_file_location(
        f"contract_{function}_{id(object())}", os.path.join(_FUNCTIONS, function, "handler.py")
    )
    module = importlib.util.module_from_spec(spec)
    function_dir = os.path.join(_FUNCTIONS, function)
    sys.path.insert(0, function_dir)  # sibling modules such as legacy_photo_import
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(function_dir)
    return module


def _event(method, path, *, path_params=None, query=None):
    event = {
        "requestContext": {
            "http": {"method": method, "path": path},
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
    if path_params:
        event["pathParameters"] = path_params
    if query:
        event["queryStringParameters"] = query
    return event


@pytest.fixture(autouse=True)
def _signer():
    real = photo_visibility.resolve_display_photos

    def resolve(cur, owner_ids, viewer_id, tier, **kw):
        return real(cur, owner_ids, viewer_id, tier, sign=_sign, **kw)

    with patch.object(photo_visibility, "resolve_display_photos", resolve):
        yield


def _run(function, event, cursor, *, not_blocked=False):
    mod = _load(function)
    conn = MagicMock(closed=False)
    conn.cursor.return_value = cursor
    env = {"EDGE_SECRET": _EDGE, "DB_SECRET_NAME": "x", "USER_POOL_ID": "p"}
    with patch.object(mod, "_get_conn", return_value=conn), patch.dict(os.environ, env):
        if not_blocked:
            mod.is_blocked = lambda *args, **kwargs: False
        response = mod.handler(event, None)
    assert response["statusCode"] == 200, response["body"]
    return response["body"]


# ---- the endpoints: each returns (response body, tier the server must use) --


def _friends(state):
    cursor = ContractCursor(
        state, ["user_id", "first_name", "photos_shared_by_me"], (_OWNER, "A", False)
    )
    return _run("friends", _event("GET", "/v1/friends"), cursor, not_blocked=True), "FRIEND"


_PROFILE_COLUMNS = ["user_id", "first_name", "last_name", "sex", "age", "username", "job_title"]


def _profile_by_id(state, relationship, columns):
    row = tuple(_OWNER if c == "user_id" else f"v_{c}" for c in columns)
    cursor = ContractCursor(state, columns, row, relationship=relationship)
    event = _event("GET", f"/v1/profiles/{_OWNER}", path_params={"userId": _OWNER})
    return _run("profile", event, cursor)


def _profile_full(state):
    body = _profile_by_id(state, (False, True, False), _PROFILE_COLUMNS + ["preferences"])
    return body, "FRIEND"


def _profile_request(state):
    return _profile_by_id(state, (False, False, True), _PROFILE_COLUMNS), "PUBLIC"


def _profile_deck(state):
    return _profile_by_id(state, (False, False, False), _PROFILE_COLUMNS), "PUBLIC"


def _profile_username(state):
    row = tuple(_OWNER if c == "user_id" else f"v_{c}" for c in _PROFILE_COLUMNS)
    cursor = ContractCursor(state, _PROFILE_COLUMNS, row)
    event = _event("GET", "/v1/profiles", query={"username": "zed"})
    return _run("profile", event, cursor), "PUBLIC"


def _bookmarks(state):
    cursor = ContractCursor(
        state, ["user_id", "first_name", "bookmarked_at"], (_OWNER, "A", "2026-01-01")
    )
    return _run("bookmarks", _event("GET", "/v1/bookmarks"), cursor), "PUBLIC"


def _blocks(state):
    cursor = ContractCursor(
        state, ["user_id", "created_at", "first_name"], (_OWNER, "2026-01-01", "A")
    )
    return _run("blocks", _event("GET", "/v1/blocks"), cursor), "PUBLIC"


ENDPOINTS = {
    "friends": _friends,
    "profile_full": _profile_full,
    "profile_request": _profile_request,
    "profile_deck": _profile_deck,
    "profile_username": _profile_username,
    "bookmarks": _bookmarks,
    "blocks": _blocks,
}


def _entitled_to_clear(state, tier: str) -> bool:
    """The PRD rule, written out independently of the resolver."""
    public, friends, avatar_active, grant, has_photo = state
    if avatar_active or not has_photo:
        return False
    return public or (tier == "FRIEND" and (friends or grant))


def _state_id(state) -> str:
    return "pub%d-fr%d-av%d-gr%d-ph%d" % tuple(int(flag) for flag in state)


@pytest.mark.parametrize("state", OWNER_STATES, ids=_state_id)
@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_given_viewer_not_entitled_then_no_clear_or_raw_key_in_any_response(name, state):
    body, tier = ENDPOINTS[name](state)

    parsed = json.loads(body)
    if _entitled_to_clear(state, tier):
        assert "clear_" in body, "scanner sanity: an entitled viewer gets clear photos"
        if tier == "PUBLIC":
            assert "gallery" not in parsed
        return
    for forbidden in FORBIDDEN:
        assert forbidden not in body, f"{name} leaked {forbidden!r} for owner state {state}"
    assert "gallery" not in parsed
    assert "photo_url" not in body and "chosen_profile_avatar" not in body


def test_given_friend_profile_and_entitled_then_gallery_is_present():
    body, _ = _profile_full((True, False, False, False, True))
    assert [g["photo_id"] for g in json.loads(body)["gallery"]] == _GALLERY_IDS
