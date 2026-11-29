"""
Unit tests for story 15.F7.1 — PATCH /v1/profile/me immutable-field enforcement.

Verifies that:
  1. IMMUTABLE_PROFILE_FIELDS constant is defined with the canonical 20-field set.
  2. Any key in the PATCH body that is in IMMUTABLE_PROFILE_FIELDS AND whose value
     differs from the current DB row → 400 { code: 'immutable_field', field: '<name>' }.
  3. Any key in the PATCH body that is in IMMUTABLE_PROFILE_FIELDS AND whose value
     equals the current DB row → silently accepted (idempotent PATCH echo, 200).
  4. Keys NOT in IMMUTABLE_PROFILE_FIELDS → update normally (200, value persisted).

TDD:
  - Tests written first. All tests in this file must FAIL until handler.py is updated
    to define IMMUTABLE_PROFILE_FIELDS and enforce it in the PATCH /v1/profile/me handler.

Run:
    pytest infrastructure/src/functions/profile/tests/test_f7_1_immutable_fields.py -v

Coverage map:
  K1  IMMUTABLE_PROFILE_FIELDS constant exists and has the exact 20 canonical fields.
  K2  Each of the 20 immutable fields — attempted change → 400 code='immutable_field' field=<name>.
  K3  Echoed same value for each of the 20 immutable fields → 200 (no UPDATE blocked).
  K4  Editable field (job_title) → 200 and UPDATE is executed.
  K5  Error response format: { code: 'immutable_field', field: '<name>' } not the old format.
  K6  First violation stops iteration — no second 400 for other violated fields in same PATCH body.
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
# Module import helper (same pattern as test_handler_unit.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)

_EDGE_SECRET = "test-edge-secret-value"


def _import_handler() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "profile_handler_f7_1_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Event builder (copied from test_handler_unit.py)
# ---------------------------------------------------------------------------

def _make_event(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    user_sub: str = "user-sub-1234",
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
# Fixture helpers
# ---------------------------------------------------------------------------

# Canonical 20-field set per story 15.F7.1 PRD acceptance criteria.
_EXPECTED_IMMUTABLE_FIELDS = {
    "user_id",
    "email",
    "username",
    "first_name",
    "last_name",
    "sex",
    "birthday",
    "religion",
    "subsect",
    "fathers_name",
    "mothers_name",
    "college_name",
    "higher_secondary",
    "high_school",
    "higher_secondary_passing_year",
    "high_school_passing_year",
    "profile_complete_verified",
    "created_at",
    "updated_at",
    "deleted_at",
    "age",
}

# Representative current DB row for use in PATCH tests.  Every immutable field
# is set to a non-None value so changes to them are caught.
_CURRENT_ROW_COLUMNS = [
    "user_id", "first_name", "last_name", "sex", "birthday",
    "religion", "subsect", "username", "profile_complete_verified",
    "job_title", "photo_url", "chosen_profile_avatar",
    "current_residence_city", "current_residence_country",
    "resident_country_code", "district", "education_level",
    "employer_name", "employment_type", "family_residence_address",
    "father_retired", "fathers_job", "fathers_name",
    "graduation_year", "has_children", "higher_secondary",
    "higher_secondary_passing_year", "highest_degree", "high_school",
    "high_school_passing_year", "marital_status", "marriage_time",
    "mother_retired", "mothers_job", "mothers_name", "move_abroad",
    "office_address", "partners_religious_level", "college_name",
    "professional_category", "relation", "religious_level",
    "salary_range", "preferences", "age", "email", "phone_number",
]

_CURRENT_ROW_VALUES = {
    "user_id": "user-sub-1234",
    "first_name": "Alice",
    "last_name": "Smith",
    "sex": "Male",
    "birthday": "1998-05-10",
    "religion": "Islam",
    "subsect": "Sunni",
    "username": "alice123",
    "profile_complete_verified": True,
    "job_title": "Engineer",
    "photo_url": None,
    "chosen_profile_avatar": None,
    "current_residence_city": "London",
    "current_residence_country": "United Kingdom",
    "resident_country_code": "GB",
    "district": "East London",
    "education_level": "Bachelors",
    "employer_name": "Acme",
    "employment_type": "Full-time",
    "family_residence_address": "123 Main St",
    "father_retired": "No",
    "fathers_job": "Engineer",
    "fathers_name": "John Smith",
    "graduation_year": None,
    "has_children": False,
    "higher_secondary": "A-Levels",
    "higher_secondary_passing_year": "2016",
    "highest_degree": "BSc CS",
    "high_school": "Some School",
    "high_school_passing_year": "2014",
    "marital_status": "Single",
    "marriage_time": "Not Provided",
    "mother_retired": "No",
    "mothers_job": "Teacher",
    "mothers_name": "Jane Smith",
    "move_abroad": False,
    "office_address": "456 Work St",
    "partners_religious_level": None,
    "college_name": "Oxford University",
    "professional_category": "Technology",
    "relation": "Self",
    "religious_level": "Moderate",
    "salary_range": "50000-70000",
    "preferences": {},
    "age": 26,
    "email": "alice@example.com",
    "phone_number": None,
}


def _make_fake_conn(current_row_values: dict = None, return_updated: bool = True):
    """
    Build a fake psycopg2 connection that returns the given current_row_values
    for the SELECT FOR UPDATE query and optionally the same dict for RETURNING *.
    """
    if current_row_values is None:
        current_row_values = _CURRENT_ROW_VALUES

    tup = tuple(current_row_values.get(c) for c in _CURRENT_ROW_COLUMNS)
    desc = [(c,) for c in _CURRENT_ROW_COLUMNS]

    fake_conn = MagicMock()
    fake_cur = MagicMock()
    fake_cur.__enter__ = MagicMock(return_value=fake_cur)
    fake_cur.__exit__ = MagicMock(return_value=False)
    if return_updated:
        fake_cur.fetchone.side_effect = [tup, tup]
    else:
        fake_cur.fetchone.return_value = tup
    fake_cur.description = desc
    fake_conn.cursor.return_value = fake_cur
    return fake_conn, fake_cur, desc


# ---------------------------------------------------------------------------
# K1 — IMMUTABLE_PROFILE_FIELDS constant
# ---------------------------------------------------------------------------

class TestImmutableProfileFieldsConstant:
    """K1: IMMUTABLE_PROFILE_FIELDS must exist and contain exactly the 20 canonical fields."""

    def test_constant_exists_in_handler_module(self):
        mod = _import_handler()
        assert hasattr(mod, "IMMUTABLE_PROFILE_FIELDS"), (
            "handler.py must define a module-level constant 'IMMUTABLE_PROFILE_FIELDS'"
        )

    def test_constant_contains_all_20_canonical_fields(self):
        mod = _import_handler()
        actual = mod.IMMUTABLE_PROFILE_FIELDS
        missing = _EXPECTED_IMMUTABLE_FIELDS - actual
        extra = actual - _EXPECTED_IMMUTABLE_FIELDS
        assert not missing, f"IMMUTABLE_PROFILE_FIELDS is missing these fields: {missing}"
        assert not extra, f"IMMUTABLE_PROFILE_FIELDS has extra unexpected fields: {extra}"

    def test_constant_is_a_set_or_frozenset(self):
        mod = _import_handler()
        assert isinstance(mod.IMMUTABLE_PROFILE_FIELDS, (set, frozenset)), (
            "IMMUTABLE_PROFILE_FIELDS must be a set or frozenset"
        )


# ---------------------------------------------------------------------------
# K2 — Attempted change to each immutable field → 400 code='immutable_field'
# ---------------------------------------------------------------------------

class TestImmutableFieldAttemptedChange:
    """K2: Attempting to change any immutable field returns 400 with the correct field name."""

    # Fields that are in _CURRENT_ROW_COLUMNS and therefore can be tested
    # via the PATCH handler.  Some immutable fields (created_at, updated_at,
    # deleted_at) are system columns not in the PATCH flow; we test the ones
    # the handler receives in the PATCH body.  For the system columns we
    # only verify the constant defines them (covered by K1).
    _PATCHABLE_IMMUTABLE_FIELDS_AND_CHANGED_VALUES = [
        # (field_name, changed_value)
        ("user_id", "00000000-0000-0000-0000-000000000000"),
        ("email", "changed@example.com"),
        ("username", "new_username_x"),
        ("first_name", "ChangedFirstName"),
        ("last_name", "ChangedLastName"),
        ("sex", "Female"),
        ("birthday", "2000-01-01"),
        ("religion", "Christianity"),
        ("subsect", "Shia"),
        ("fathers_name", "ChangedFathersName"),
        ("mothers_name", "ChangedMothersName"),
        ("college_name", "ChangedUniversity"),
        ("higher_secondary", "Changed A-Levels"),
        ("high_school", "Changed School"),
        ("higher_secondary_passing_year", "2020"),
        ("high_school_passing_year", "2018"),
        ("profile_complete_verified", False),
        ("age", 99),
    ]

    @pytest.mark.parametrize("field,new_value", _PATCHABLE_IMMUTABLE_FIELDS_AND_CHANGED_VALUES)
    def test_given_immutable_field_already_set_when_changed_then_returns_400(self, field, new_value):
        mod = _import_handler()
        fake_conn, fake_cur, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={field: new_value},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400, (
            f"Expected 400 when changing immutable field '{field}', "
            f"got {response['statusCode']}. Body: {response.get('body')}"
        )
        body = json.loads(response["body"])
        assert body.get("code") == "immutable_field", (
            f"Expected code='immutable_field' but got: {body}"
        )
        assert body.get("field") == field, (
            f"Expected field='{field}' but got field='{body.get('field')}'"
        )

    @pytest.mark.parametrize("field,new_value", _PATCHABLE_IMMUTABLE_FIELDS_AND_CHANGED_VALUES)
    def test_given_immutable_field_changed_then_no_update_dml_executed(self, field, new_value):
        """UPDATE users must NOT be executed when an immutable field violation is detected."""
        mod = _import_handler()
        fake_conn, fake_cur, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={field: new_value},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            mod.handler(event, None)

        update_calls = [
            call for call in fake_cur.execute.call_args_list
            if "UPDATE users" in str(call)
        ]
        assert update_calls == [], (
            f"UPDATE users must not be called on 400 path, but was called for field '{field}'"
        )


# ---------------------------------------------------------------------------
# K3 — Echoing same value for each immutable field → 200 (idempotent PATCH)
# ---------------------------------------------------------------------------

class TestImmutableFieldIdempotentEcho:
    """K3: Sending the same value for an immutable field is silently accepted (200)."""

    _SAME_VALUE_PAIRS = [
        ("username", "alice123"),
        ("first_name", "Alice"),
        ("last_name", "Smith"),
        ("sex", "Male"),
        ("birthday", "1998-05-10"),
        ("religion", "Islam"),
        ("subsect", "Sunni"),
        ("fathers_name", "John Smith"),
        ("mothers_name", "Jane Smith"),
        ("college_name", "Oxford University"),
        ("higher_secondary", "A-Levels"),
        ("high_school", "Some School"),
        ("higher_secondary_passing_year", "2016"),
        ("high_school_passing_year", "2014"),
        ("profile_complete_verified", True),
        ("age", 26),
    ]

    @pytest.mark.parametrize("field,same_value", _SAME_VALUE_PAIRS)
    def test_given_immutable_field_echoed_with_same_value_then_200(self, field, same_value):
        """Sending the current value for an immutable field must not block the PATCH."""
        mod = _import_handler()
        fake_conn, fake_cur, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={field: same_value},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200, (
            f"Expected 200 for idempotent echo of field '{field}' "
            f"(value={same_value!r}), got {response['statusCode']}. "
            f"Body: {response.get('body')}"
        )


# ---------------------------------------------------------------------------
# K4 — Editable field updates normally → 200
# ---------------------------------------------------------------------------

class TestEditableFieldUpdatesNormally:
    """K4: Keys NOT in IMMUTABLE_PROFILE_FIELDS are updated normally (200)."""

    def test_given_job_title_patch_when_not_in_immutable_set_then_200_and_update_executed(self):
        mod = _import_handler()
        fake_conn, fake_cur, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"job_title": "Senior Engineer"},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200, (
            f"Expected 200 for editable field, got {response['statusCode']}. "
            f"Body: {response.get('body')}"
        )

        update_calls = [
            call for call in fake_cur.execute.call_args_list
            if "UPDATE users" in str(call)
        ]
        assert len(update_calls) == 1, (
            f"Expected exactly one UPDATE users call for editable field, got {len(update_calls)}"
        )

    def test_given_marital_status_patch_then_200(self):
        mod = _import_handler()
        fake_conn, _, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"marital_status": "Married"},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200

    def test_given_current_residence_city_patch_then_200(self):
        mod = _import_handler()
        fake_conn, _, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"current_residence_city": "Manchester"},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 200


# ---------------------------------------------------------------------------
# K5 — Error response format: { code: 'immutable_field', field: '<name>' }
# ---------------------------------------------------------------------------

class TestImmutableFieldErrorResponseFormat:
    """K5: The 400 error response must use 'code' not 'error', and 'field' not 'fields'."""

    def test_given_immutable_field_changed_then_response_has_code_key_not_error_key(self):
        mod = _import_handler()
        fake_conn, _, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"first_name": "ChangedName"},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])

        assert "code" in body, (
            f"Response body must contain 'code' key, got keys: {list(body.keys())}"
        )
        assert "field" in body, (
            f"Response body must contain 'field' (singular) key, got keys: {list(body.keys())}"
        )
        # Old format used "error" and "fields" (plural) — verify those are NOT used.
        assert "error" not in body, (
            f"Response must NOT contain 'error' key (use 'code' instead). Body: {body}"
        )
        assert "fields" not in body, (
            f"Response must NOT contain 'fields' (plural) key (use 'field' singular). Body: {body}"
        )
        assert body["code"] == "immutable_field"
        assert isinstance(body["field"], str), (
            f"'field' must be a string (single field name), got {type(body['field'])}"
        )


# ---------------------------------------------------------------------------
# K6 — First violation stops iteration (single-field response, not a list)
# ---------------------------------------------------------------------------

class TestFirstViolationStopsIteration:
    """K6: When multiple immutable fields are changed, the response names one field only."""

    def test_given_multiple_immutable_fields_changed_then_exactly_one_field_named(self):
        """
        PATCH body changes two immutable fields.  The response must name exactly
        one field (the first violation encountered).  The 'field' value must be a
        string, not a list.
        """
        mod = _import_handler()
        fake_conn, _, _ = _make_fake_conn()

        event = _make_event(
            "PATCH",
            "/v1/profile/me",
            body={"first_name": "NewFirst", "last_name": "NewLast"},
            user_sub="user-sub-1234",
            user_sex="Male",
        )

        with (
            patch.object(mod, "_get_conn", return_value=fake_conn),
            patch.dict(os.environ, {"EDGE_SECRET": _EDGE_SECRET, "DB_SECRET_NAME": "test"}),
        ):
            response = mod.handler(event, None)

        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body.get("code") == "immutable_field"
        assert isinstance(body.get("field"), str), (
            f"'field' must be a single string, not {type(body.get('field'))!r}. Body: {body}"
        )
        # The named field must be one of the two we tried to change.
        assert body["field"] in {"first_name", "last_name"}, (
            f"Expected field to be 'first_name' or 'last_name', got '{body['field']}'"
        )
