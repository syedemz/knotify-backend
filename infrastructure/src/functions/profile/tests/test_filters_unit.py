"""
Unit tests for GET /v1/profile/filters and PATCH /v1/profile/filters.

Story 15.F5.2.

These tests are fully isolated — no DB, no AWS. All external collaborators
are stubbed via unittest.mock.

Test coverage:
  A. _validate_filters — pure validation logic (no DB)
  B. GET /v1/profile/filters — returns three columns from DB row
  C. PATCH /v1/profile/filters — validation error branches
  D. PATCH /v1/profile/filters — happy-path replace
  E. PATCH /v1/profile/filters — idempotent write

Run:
    pytest infrastructure/src/functions/profile/tests/test_filters_unit.py -v
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Path setup — same approach as the main handler unit tests
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)
_SRC_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
)
for _p in [
    os.path.join(_SRC_ROOT, "layers", "db"),
    os.path.join(_SRC_ROOT, "layers", "observability"),
]:
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _import_handler() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "profile_handler_filters_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Shared event builder
# ---------------------------------------------------------------------------

_EDGE_SECRET = "test-edge-secret-value"


def _make_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    user_sub: str = "user-sub-filters",
    user_sex: str = "Male",
    edge_secret: str = _EDGE_SECRET,
) -> dict:
    event: dict = {
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": user_sub,
                        "custom:user_sex": user_sex,
                    }
                }
            },
        },
        "headers": {"x-knotify-edge-secret": edge_secret},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


# ---------------------------------------------------------------------------
# Shared DB stub helpers
# ---------------------------------------------------------------------------

def _make_filters_db_row(
    deck_filter_preferences: dict | None = None,
    inbound_profession_filter_enabled: bool = False,
    inbound_profession_filter_values: list | None = None,
) -> tuple:
    """Return a row tuple + description for the filters SELECT."""
    prefs = deck_filter_preferences or {}
    vals = inbound_profession_filter_values or []
    tup = (prefs, inbound_profession_filter_enabled, vals)
    desc = [
        ("deck_filter_preferences",),
        ("inbound_profession_filter_enabled",),
        ("inbound_profession_filter_values",),
    ]
    return tup, desc


def _make_fake_conn(select_row_tup, select_desc):
    """Build a fake psycopg2 connection that returns the given row on fetchone."""
    fake_conn = MagicMock()
    fake_cur = MagicMock()
    fake_cur.__enter__ = MagicMock(return_value=fake_cur)
    fake_cur.__exit__ = MagicMock(return_value=False)
    fake_cur.fetchone.return_value = select_row_tup
    fake_cur.description = select_desc
    fake_conn.cursor.return_value = fake_cur
    return fake_conn, fake_cur


# ---------------------------------------------------------------------------
# Area A: _validate_filters — pure validation function
# ---------------------------------------------------------------------------


class TestValidateFilters:
    """Unit tests for _validate_filters(body) — pure function, no DB."""

    # ----- age_range validations -----

    def test_given_age_min_below_23_then_returns_invalid_filter_age_range(self):
        mod = _import_handler()
        prefs = {"age_min": 22, "age_max": 40}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter"
        assert err["field"] == "age_range"

    def test_given_age_max_above_65_then_returns_invalid_filter_age_range(self):
        mod = _import_handler()
        prefs = {"age_min": 23, "age_max": 66}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter"
        assert err["field"] == "age_range"

    def test_given_age_min_greater_than_age_max_then_returns_invalid_filter_age_range(self):
        mod = _import_handler()
        prefs = {"age_min": 40, "age_max": 30}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter"
        assert err["field"] == "age_range"

    def test_given_age_min_23_and_age_max_65_then_no_error(self):
        mod = _import_handler()
        prefs = {"age_min": 23, "age_max": 65}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is None

    def test_given_age_min_equals_age_max_then_no_error(self):
        mod = _import_handler()
        prefs = {"age_min": 30, "age_max": 30}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is None

    # ----- professional_categories count -----

    def test_given_professional_categories_has_4_entries_then_returns_invalid_filter(self):
        mod = _import_handler()
        prefs = {
            "professional_categories": [
                "Healthcare",
                "Engineering",
                "Finance",
                "Law",
            ]
        }
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter"
        assert err["field"] == "professional_categories"

    def test_given_professional_categories_has_3_entries_then_no_count_error(self):
        mod = _import_handler()
        prefs = {
            "professional_categories": [
                "Healthcare",
                "Engineering",
                "Finance",
            ]
        }
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is None

    def test_given_professional_categories_empty_then_no_count_error(self):
        mod = _import_handler()
        err = mod._validate_filters({"deck_filter_preferences": {"professional_categories": []}})
        assert err is None

    # ----- inbound_profession_filter_values count -----

    def test_given_inbound_profession_filter_values_has_4_entries_then_invalid_filter(self):
        mod = _import_handler()
        err = mod._validate_filters({
            "inbound_profession_filter_values": [
                "Healthcare", "Engineering", "Finance", "Law"
            ]
        })
        assert err is not None
        assert err["code"] == "invalid_filter"
        assert err["field"] == "inbound_profession_filter_values"

    def test_given_inbound_profession_filter_values_has_3_entries_then_no_count_error(self):
        mod = _import_handler()
        err = mod._validate_filters({
            "inbound_profession_filter_values": ["Healthcare", "Engineering", "Finance"]
        })
        assert err is None

    # ----- enum validations — invalid value returns invalid_filter_value -----

    def test_given_invalid_religion_in_prefs_then_returns_invalid_filter_value_religions(self):
        mod = _import_handler()
        prefs = {"religions": ["Islam", "NotARealReligion"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "religions"
        assert err["value"] == "NotARealReligion"

    def test_given_valid_religion_then_no_enum_error(self):
        mod = _import_handler()
        prefs = {"religions": ["Islam", "Christianity"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is None

    def test_given_invalid_sect_in_prefs_then_returns_invalid_filter_value_sects(self):
        mod = _import_handler()
        prefs = {"sects": ["Sunni", "WeirdSect"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "sects"
        assert err["value"] == "WeirdSect"

    def test_given_invalid_country_in_prefs_then_returns_invalid_filter_value_countries(self):
        mod = _import_handler()
        prefs = {"countries": ["GB", "NOTACODE"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "countries"
        assert err["value"] == "NOTACODE"

    def test_given_invalid_district_in_prefs_then_returns_invalid_filter_value_districts(self):
        mod = _import_handler()
        prefs = {"districts": ["Srinagar", "FakeDistrict"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "districts"
        assert err["value"] == "FakeDistrict"

    def test_given_invalid_min_education_level_then_returns_invalid_filter_value(self):
        mod = _import_handler()
        prefs = {"min_education_level": "Invalid Degree"}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "min_education_level"
        assert err["value"] == "Invalid Degree"

    def test_given_valid_min_education_level_then_no_error(self):
        mod = _import_handler()
        prefs = {"min_education_level": "Graduate And Above"}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is None

    def test_given_invalid_marital_status_in_prefs_then_returns_invalid_filter_value(self):
        mod = _import_handler()
        prefs = {"marital_statuses": ["Never Married", "Engaged"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "marital_statuses"
        assert err["value"] == "Engaged"

    def test_given_invalid_professional_category_in_prefs_then_returns_invalid_filter_value(self):
        mod = _import_handler()
        prefs = {"professional_categories": ["Healthcare", "FakeProfession"]}
        err = mod._validate_filters({"deck_filter_preferences": prefs})
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "professional_categories"
        assert err["value"] == "FakeProfession"

    def test_given_invalid_inbound_profession_value_then_returns_invalid_filter_value(self):
        mod = _import_handler()
        err = mod._validate_filters({
            "inbound_profession_filter_values": ["Healthcare", "NotAProfession"]
        })
        assert err is not None
        assert err["code"] == "invalid_filter_value"
        assert err["field"] == "inbound_profession_filter_values"
        assert err["value"] == "NotAProfession"

    def test_given_fully_empty_body_then_no_error(self):
        mod = _import_handler()
        err = mod._validate_filters({})
        assert err is None

    def test_given_empty_deck_filter_preferences_then_no_error(self):
        mod = _import_handler()
        err = mod._validate_filters({"deck_filter_preferences": {}})
        assert err is None


# ---------------------------------------------------------------------------
# Area B: GET /v1/profile/filters
# ---------------------------------------------------------------------------


class TestGetProfileFilters:
    """GET /v1/profile/filters returns the three filter columns."""

    def test_given_authenticated_user_when_get_filters_then_returns_three_columns(self):
        mod = _import_handler()
        prefs = {"age_min": 25, "age_max": 45, "religions": ["Islam"]}
        tup, desc = _make_filters_db_row(
            deck_filter_preferences=prefs,
            inbound_profession_filter_enabled=True,
            inbound_profession_filter_values=["Healthcare", "Engineering"],
        )
        fake_conn, _ = _make_fake_conn(tup, desc)

        event = _make_event("GET", "/v1/profile/filters", user_sub="user-sub-filters")

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["deck_filter_preferences"] == prefs
        assert body["inbound_profession_filter_enabled"] is True
        assert body["inbound_profession_filter_values"] == ["Healthcare", "Engineering"]

    def test_given_no_db_row_when_get_filters_then_returns_404(self):
        mod = _import_handler()
        tup, desc = _make_filters_db_row()
        fake_conn, fake_cur = _make_fake_conn(None, desc)

        event = _make_event("GET", "/v1/profile/filters", user_sub="user-sub-filters")

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 404

    def test_given_empty_filters_stored_when_get_filters_then_returns_defaults(self):
        mod = _import_handler()
        tup, desc = _make_filters_db_row(
            deck_filter_preferences={},
            inbound_profession_filter_enabled=False,
            inbound_profession_filter_values=[],
        )
        fake_conn, _ = _make_fake_conn(tup, desc)

        event = _make_event("GET", "/v1/profile/filters", user_sub="user-sub-filters")

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200
        body = json.loads(response["body"])
        assert body["deck_filter_preferences"] == {}
        assert body["inbound_profession_filter_enabled"] is False
        assert body["inbound_profession_filter_values"] == []


# ---------------------------------------------------------------------------
# Area C: PATCH /v1/profile/filters — validation error branches
# ---------------------------------------------------------------------------


class TestPatchProfileFiltersValidation:
    """PATCH /v1/profile/filters returns 400 on each validation failure."""

    def _make_conn_for_patch(self):
        tup, desc = _make_filters_db_row()
        return _make_fake_conn(tup, desc)

    def test_given_missing_body_then_400_missing_body(self):
        mod = _import_handler()
        event = _make_event("PATCH", "/v1/profile/filters")
        # No body set

        fake_conn, _ = self._make_conn_for_patch()
        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["error"] == "missing_body"

    def test_given_age_min_below_23_when_patch_filters_then_400_invalid_filter_age_range(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"age_min": 20, "age_max": 50}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter"
        assert body["field"] == "age_range"

    def test_given_age_max_above_65_when_patch_filters_then_400_invalid_filter_age_range(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"age_min": 25, "age_max": 70}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter"
        assert body["field"] == "age_range"

    def test_given_age_min_greater_than_age_max_when_patch_then_400_age_range(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"age_min": 50, "age_max": 30}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter"
        assert body["field"] == "age_range"

    def test_given_4_professional_categories_when_patch_then_400_invalid_filter_prof_cats(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={
                "deck_filter_preferences": {
                    "professional_categories": ["Healthcare", "Engineering", "Finance", "Law"]
                }
            },
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter"
        assert body["field"] == "professional_categories"

    def test_given_4_inbound_profession_values_when_patch_then_400_invalid_filter(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={
                "inbound_profession_filter_values": [
                    "Healthcare", "Engineering", "Finance", "Law"
                ]
            },
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter"
        assert body["field"] == "inbound_profession_filter_values"

    def test_given_invalid_religion_enum_when_patch_then_400_invalid_filter_value(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"religions": ["Jediism"]}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "religions"
        assert body["value"] == "Jediism"

    def test_given_invalid_sect_when_patch_then_400_invalid_filter_value(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"sects": ["BadSect"]}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "sects"

    def test_given_invalid_country_code_when_patch_then_400_invalid_filter_value(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"countries": ["GB", "XX"]}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "countries"
        assert body["value"] == "XX"

    def test_given_invalid_district_when_patch_then_400_invalid_filter_value(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"districts": ["BadDistrict"]}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "districts"

    def test_given_invalid_min_education_level_when_patch_then_400_invalid_filter_value(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"min_education_level": "Space PhD"}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "min_education_level"

    def test_given_invalid_marital_status_when_patch_then_400_invalid_filter_value(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"marital_statuses": ["Engaged"]}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "marital_statuses"

    def test_given_invalid_professional_category_in_prefs_when_patch_then_400(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {"professional_categories": ["Witchcraft"]}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "professional_categories"

    def test_given_invalid_inbound_profession_value_when_patch_then_400(self):
        mod = _import_handler()
        fake_conn, _ = self._make_conn_for_patch()
        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"inbound_profession_filter_values": ["Healthcare", "MagicProfession"]},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "invalid_filter_value"
        assert body["field"] == "inbound_profession_filter_values"
        assert body["value"] == "MagicProfession"


# ---------------------------------------------------------------------------
# Area D: PATCH /v1/profile/filters — happy-path replace
# ---------------------------------------------------------------------------


class TestPatchProfileFiltersHappyPath:
    """PATCH /v1/profile/filters executes UPDATE and returns 200 on valid input."""

    def _make_conn_returning(self, prefs, enabled, vals):
        tup, desc = _make_filters_db_row(prefs, enabled, vals)
        fake_conn, fake_cur = _make_fake_conn(tup, desc)
        # Second fetchone (after UPDATE) returns same values
        fake_cur.fetchone.side_effect = [tup, tup]
        return fake_conn, fake_cur

    def test_given_valid_full_patch_body_when_patch_filters_then_200_and_update_executed(self):
        mod = _import_handler()
        prefs = {
            "age_min": 25,
            "age_max": 50,
            "religions": ["Islam"],
            "sects": ["Sunni"],
            "countries": ["GB", "US"],
            "districts": ["Srinagar"],
            "min_education_level": "Graduate And Above",
            "marital_statuses": ["Never Married"],
            "professional_categories": ["Healthcare"],
        }
        fake_conn, fake_cur = self._make_conn_returning(prefs, True, ["Healthcare"])

        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={
                "deck_filter_preferences": prefs,
                "inbound_profession_filter_enabled": True,
                "inbound_profession_filter_values": ["Healthcare"],
            },
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

        # Confirm UPDATE users was actually called
        update_calls = [
            c for c in fake_cur.execute.call_args_list if "UPDATE users" in str(c)
        ]
        assert len(update_calls) == 1, "Expected exactly one UPDATE users call"

    def test_given_valid_patch_body_when_patch_filters_then_response_contains_three_keys(self):
        mod = _import_handler()
        prefs = {"age_min": 23, "age_max": 65}
        fake_conn, fake_cur = self._make_conn_returning(prefs, False, [])

        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={
                "deck_filter_preferences": prefs,
                "inbound_profession_filter_enabled": False,
                "inbound_profession_filter_values": [],
            },
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        body = json.loads(response["body"])
        assert "deck_filter_preferences" in body
        assert "inbound_profession_filter_enabled" in body
        assert "inbound_profession_filter_values" in body

    def test_given_only_prefs_key_in_patch_body_when_patch_filters_then_200(self):
        """PATCH body may omit inbound_* keys — only the supplied keys are replaced."""
        mod = _import_handler()
        prefs = {}
        fake_conn, fake_cur = self._make_conn_returning(prefs, False, [])

        event = _make_event(
            "PATCH",
            "/v1/profile/filters",
            body={"deck_filter_preferences": {}},
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200


# ---------------------------------------------------------------------------
# Area E: PATCH /v1/profile/filters — idempotent write
# ---------------------------------------------------------------------------


class TestPatchProfileFiltersIdempotent:
    """Sending the same body twice returns 200 both times; second write is a no-op."""

    def test_given_same_valid_body_sent_twice_then_200_both_times(self):
        mod = _import_handler()
        prefs = {"age_min": 25, "age_max": 55, "religions": ["Islam"]}
        tup, desc = _make_filters_db_row(prefs, False, [])
        fake_conn, fake_cur = _make_fake_conn(tup, desc)
        # Three fetchone calls: SELECT (call 1), UPDATE RETURNING (call 2),
        # SELECT again (call 3), UPDATE RETURNING (call 4)
        fake_cur.fetchone.side_effect = [tup, tup, tup, tup]

        body_payload = {
            "deck_filter_preferences": prefs,
            "inbound_profession_filter_enabled": False,
            "inbound_profession_filter_values": [],
        }

        for _ in range(2):
            event = _make_event("PATCH", "/v1/profile/filters", body=body_payload)
            with (
                patch.object(mod, "_get_conn", return_value=fake_conn),
                patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
            ):
                response = mod.handler(event, None)
            assert response["statusCode"] == 200, (
                f"Expected 200 on idempotent PATCH, got {response['statusCode']}"
            )
