"""
Story 16.F2.7 - display_photo on GET /v1/match/deck and POST /v1/match/search.

These tests use the REAL knotify_obs.photo_visibility resolver with a fake
cursor that answers by SQL text, so they prove the whole path: the page comes
from deck_view, the photo decision from the LIVE users row.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
from unittest.mock import MagicMock, patch

import pytest

from knotify_obs import photo_visibility

_HANDLER_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_EDGE_SECRET = "test-edge-secret-value"
_ME = "aaaaaaaa-0000-4000-8000-000000000001"
_CARD_IDS = [f"cccccccc-0000-4000-8000-{i:012d}" for i in range(1, 4)]

_PAGE_COLUMNS = [
    "user_id", "username", "age", "religion", "current_residence_country",
    "resident_country_code", "current_residence_city", "job_title", "sex",
    "first_name", "last_name", "profile_complete_verified", "marital_status",
    "marriage_time",
]
_SEARCH_COLUMNS = [
    "user_id", "username", "age", "religion", "current_residence_country",
    "resident_country_code", "current_residence_city", "job_title", "created_at",
]


def _page_row(user_id: str, columns: list[str]) -> tuple:
    values = {c: f"{c}-{user_id[-2:]}" for c in columns}
    values["user_id"] = user_id
    values["sex"] = "Female"
    return tuple(values[c] for c in columns)


def _live_row(user_id: str, **over) -> tuple:
    """Column order of photo_visibility.VISIBILITY_COLUMNS_SQL."""
    base = {
        "sex": "Female",
        "public_photos_visible": False,
        "friends_photos_visible": False,
        "avatar_active": False,
        "avatar": None,
        "main_photo_id": f"11111111-1111-4111-8111-{user_id[-12:]}",
        "grant": False,
    }
    base.update(over)
    return (
        user_id, base["sex"], base["public_photos_visible"], base["friends_photos_visible"],
        base["avatar_active"], base["avatar"], base["main_photo_id"], base["grant"],
    )


class FakeCursor:
    """Answers the handler's and the resolver's queries by SQL text."""

    def __init__(self, page_columns: list[str], page_ids: list[str], live_rows: list[tuple]):
        self._page_columns = page_columns
        self._page_ids = page_ids
        self._live_rows = live_rows
        self.executed: list[str] = []
        self.description = None
        self._fetchall: list = []
        self._fetchone: tuple | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        text = str(sql)
        self.executed.append(text)
        if "photo_access_grants" in text and "u.public_photos_visible" in text:
            self._fetchall = self._live_rows
        elif "deck_filter_preferences" in text:
            self._fetchone = ("{}",)
        elif "preference_vector FROM users" in text:
            self._fetchone = (None,)
        elif "COUNT(*)" in text:
            self._fetchone = (len(self._page_ids),)
        else:
            self.description = [(c,) for c in self._page_columns]
            self._fetchall = [_page_row(i, self._page_columns) for i in self._page_ids]

    def fetchall(self):
        return self._fetchall

    def fetchone(self):
        return self._fetchone


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location(
        "match_display_photo_" + str(id(object())), os.path.join(_HANDLER_DIR, "handler.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    @contextlib.contextmanager
    def rls(conn, uid, sex):
        yield

    module.knotify_db = MagicMock(rls_context=rls)
    return module


@pytest.fixture(autouse=True)
def _stub_signing():
    """Deterministic fake signer; the real signer has its own tests."""
    real = photo_visibility.resolve_display_photos

    def sign(key, bucket_owner, expires_epoch=None):
        return f"https://cdn.test/{key}?Expires={expires_epoch}"

    def resolve(cur, owner_ids, viewer_id, tier, **kw):
        return real(cur, owner_ids, viewer_id, tier, sign=sign, **kw)

    with patch.object(photo_visibility, "resolve_display_photos", resolve):
        yield


def _event(method: str, path: str, body: dict | None = None) -> dict:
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
        "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


def _call(mod, event, cursor):
    conn = MagicMock(closed=False)
    conn.cursor.return_value = cursor
    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET}),
        patch.object(mod, "_EDGE_SECRET", _EDGE_SECRET, create=True),
    ):
        response = mod.handler(event, None)
    return response, json.loads(response["body"])


_FORBIDDEN = ("photo_url", "chosen_profile_avatar", "ProfileImages", "Selfie", "Incoming")


class TestDeckDisplayPhoto:
    def test_given_photos_hidden_then_deck_card_is_blurred_without_refreshing_deck_view(self, mod):
        # deck_view is never refreshed here: the page comes from it, the
        # decision comes from the live users row where the owner just hid photos.
        cursor = FakeCursor(
            _PAGE_COLUMNS, _CARD_IDS[:1],
            [_live_row(_CARD_IDS[0], public_photos_visible=False)],
        )

        response, body = _call(mod, _event("GET", "/v1/match/deck"), cursor)

        assert response["statusCode"] == 200
        photo = body["results"][0]["display_photo"]
        assert photo["kind"] == "photo"
        assert photo["blurred"] is True
        assert set(photo["urls"]) == {"thumb", "card"}
        assert all("blur_" in url and "clear_" not in url for url in photo["urls"].values())
        for forbidden in _FORBIDDEN:
            assert forbidden not in response["body"]

    def test_given_photos_public_then_deck_card_is_clear(self, mod):
        cursor = FakeCursor(
            _PAGE_COLUMNS, _CARD_IDS[:1],
            [_live_row(_CARD_IDS[0], public_photos_visible=True)],
        )

        _, body = _call(mod, _event("GET", "/v1/match/deck"), cursor)

        photo = body["results"][0]["display_photo"]
        assert photo["blurred"] is False
        assert "gallery" not in body["results"][0]

    def test_given_friend_with_grant_then_deck_still_blurred_because_deck_is_public_tier(self, mod):
        cursor = FakeCursor(
            _PAGE_COLUMNS, _CARD_IDS[:1],
            [_live_row(_CARD_IDS[0], friends_photos_visible=True, grant=True)],
        )

        _, body = _call(mod, _event("GET", "/v1/match/deck"), cursor)

        assert body["results"][0]["display_photo"]["blurred"] is True

    def test_given_avatar_active_then_deck_shows_avatar_only(self, mod):
        cursor = FakeCursor(
            _PAGE_COLUMNS, _CARD_IDS[:1],
            [_live_row(_CARD_IDS[0], avatar_active=True, avatar="female1")],
        )

        _, body = _call(mod, _event("GET", "/v1/match/deck"), cursor)

        assert body["results"][0]["display_photo"] == {"kind": "avatar", "avatar_key": "female1"}

    def test_given_live_row_missing_then_card_gets_default_picture(self, mod):
        cursor = FakeCursor(_PAGE_COLUMNS, _CARD_IDS[:1], [])

        _, body = _call(mod, _event("GET", "/v1/match/deck"), cursor)

        assert body["results"][0]["display_photo"] == {"kind": "default"}

    def test_given_a_page_then_one_visibility_query_for_all_cards(self, mod):
        cursor = FakeCursor(
            _PAGE_COLUMNS, _CARD_IDS, [_live_row(i) for i in _CARD_IDS]
        )

        _, body = _call(mod, _event("GET", "/v1/match/deck"), cursor)

        visibility = [q for q in cursor.executed if "u.public_photos_visible" in q]
        assert len(visibility) == 1
        assert [r["user_id"] for r in body["results"]] == _CARD_IDS

    def test_given_no_filters_then_deck_query_joins_live_users_row(self, mod):
        cursor = FakeCursor(_PAGE_COLUMNS, _CARD_IDS[:1], [_live_row(_CARD_IDS[0])])

        _call(mod, _event("GET", "/v1/match/deck"), cursor)

        page_sql = next(q for q in cursor.executed if "deck_view dv" in q and "COUNT" not in q)
        count_sql = next(q for q in cursor.executed if "COUNT(*)" in q)
        assert "JOIN users uc ON uc.user_id = dv.user_id" in page_sql
        assert "JOIN users uc ON uc.user_id = dv.user_id" in count_sql
        assert "photo_url" not in page_sql and "chosen_profile_avatar" not in page_sql


class TestSearchDisplayPhoto:
    def test_given_search_results_then_display_photo_at_public_tier_and_no_legacy_fields(self, mod):
        cursor = FakeCursor(
            _SEARCH_COLUMNS, _CARD_IDS[:2],
            [
                _live_row(_CARD_IDS[0], public_photos_visible=True),
                _live_row(_CARD_IDS[1], public_photos_visible=False),
            ],
        )
        event = _event(
            "POST", "/v1/match/search",
            {"countries": ["GB"], "religion": "Islam", "age_min": 22, "age_max": 35},
        )

        response, body = _call(mod, event, cursor)

        assert response["statusCode"] == 200
        blurred = [r["display_photo"]["blurred"] for r in body["results"]]
        assert blurred == [False, True]
        for forbidden in _FORBIDDEN:
            assert forbidden not in response["body"]
