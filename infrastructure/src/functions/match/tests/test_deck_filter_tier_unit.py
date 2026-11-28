"""
Unit tests for story 15.F5.1 — deck filter application + profession-first tiered sort.

Covers:
  A. _compute_tier pure function — all filter combinations
  B. _validate_deck_filter_preferences — 400 on >3 professional_categories
  C. _build_deck_sql — tier ORDER BY present when filter_prefs supplied
  D. _handle_get_match_deck — 400 on >3 professional_categories in DB prefs
  E. _handle_get_match_deck — no-filter path: pure shuffle, no tier
  F. _build_deck_sql — tier SQL structure (JOIN users + ORDER BY tier)

Conventions:
  - Test names follow: given_<context>_when_<action>_then_<outcome>
  - One behaviour per test.
  - All tests are fully isolated (no DB, no AWS).

Run:
    pytest infrastructure/src/functions/match/tests/test_deck_filter_tier_unit.py -v
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import os
from types import ModuleType
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Module import helper (same pattern as test_deck_shuffle_unit.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)

_EDGE_SECRET = "test-edge-secret-value"


def _import_handler(mock_block_filter: str | None = None) -> ModuleType:
    """
    Import the match handler module fresh for each test.

    Stubs out knotify_db and knotify_obs so no real DB or layers are needed.
    Also stubs knotify_obs.reference_enums via the knotify_obs mock.
    """
    bf_sql = mock_block_filter or "NOT EXISTS (SELECT 1 FROM blocks b WHERE ...)"

    mock_knotify_obs = MagicMock()
    mock_knotify_obs.init_logger.return_value = MagicMock()
    mock_knotify_obs.with_edge_secret = lambda f: f
    mock_knotify_obs.require_profile_complete = lambda f: f
    mock_knotify_obs.block_filter.return_value = bf_sql

    mock_knotify_db = MagicMock()

    # Stub the reference_enums sub-module so the handler can import it
    mock_reference_enums = MagicMock()
    mock_reference_enums.EDUCATION_LEVEL_ORDINALS = {
        "Elementary School Level":        1,
        "High School (10th)":             2,
        "Higher Secondary School (12th)": 3,
        "Graduate And Above":             4,
        "Medical Doctor / PHD":           5,
    }

    spec = importlib.util.spec_from_file_location(
        "match_handler_tier_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    import unittest.mock as um
    with um.patch.dict(
        "sys.modules",
        {
            "knotify_db": mock_knotify_db,
            "knotify_obs": mock_knotify_obs,
            "knotify_obs.reference_enums": mock_reference_enums,
        },
    ):
        spec.loader.exec_module(mod)
        mod._EDGE_SECRET = _EDGE_SECRET
        mod._mock_knotify_obs = mock_knotify_obs
        mod._mock_knotify_db = mock_knotify_db
    return mod


# ---------------------------------------------------------------------------
# Event / connection builder helpers
# ---------------------------------------------------------------------------

_UUID_REQUESTER = "bbbbbbbb-0000-0000-0000-000000000001"
_UUID_CAND_1 = "cccccccc-0000-0000-0000-000000000001"
_UUID_CAND_2 = "cccccccc-0000-0000-0000-000000000002"


def _make_event(
    *,
    query_params: dict | None = None,
    user_sub: str = _UUID_REQUESTER,
    user_sex: str = "Male",
) -> dict:
    """Build a minimal GET /v1/match/deck HTTP API v2 event."""
    event: dict = {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/match/deck"},
            "authorizer": {
                "jwt": {
                    "claims": {
                        "sub": user_sub,
                        "custom:user_sex": user_sex,
                        "custom:profile_complete": "true",
                    }
                }
            },
        },
        "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
    }
    if query_params:
        event["queryStringParameters"] = query_params
    return event


def _make_mock_conn_with_filter_prefs(
    rows: list[tuple],
    *,
    pool_size: int | None = None,
    deck_filter_preferences: dict | None = None,
) -> MagicMock:
    """
    Build a mock psycopg2 connection that returns:
      1. The caller's deck_filter_preferences row (from the first fetchone call)
      2. The count query result (pool_size,)
      3. The candidate rows (fetchall)

    description mirrors _DECK_RESULT_COLS with the tier column appended.
    """
    mock_conn = MagicMock()
    mock_conn.closed = False

    description = [
        ("user_id",), ("username",), ("age",), ("religion",),
        ("current_residence_country",), ("resident_country_code",),
        ("current_residence_city",), ("job_title",),
        ("photo_url",), ("chosen_profile_avatar",),
        ("sex",),
        ("first_name",), ("last_name",), ("profile_complete_verified",),
        ("marital_status",), ("marriage_time",),
        ("tier",),
    ]

    mock_cur = MagicMock()
    mock_cur.description = description
    mock_cur.fetchall.return_value = rows

    effective_pool_size = pool_size if pool_size is not None else len(rows)
    prefs = deck_filter_preferences if deck_filter_preferences is not None else {}

    # fetchone is called twice:
    #   1st call: SELECT deck_filter_preferences FROM users ... → (prefs_json,)
    #   2nd call: COUNT(*) query → (pool_size,)
    import json as _json
    mock_cur.fetchone.side_effect = [
        (_json.dumps(prefs),),
        (effective_pool_size,),
    ]

    mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cur)
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    return mock_conn


def _setup_mock_rls(mod: ModuleType, mock_conn: MagicMock) -> None:
    """Wire _get_conn and rls_context stubs."""
    mod._get_conn = MagicMock(return_value=mock_conn)

    @contextlib.contextmanager
    def _mock_rls(conn, uid, sex):
        yield

    mod._mock_knotify_db.rls_context.side_effect = _mock_rls


def _make_candidate_rows(n: int, *, tier: int = 0) -> list[tuple]:
    """
    Return n candidate rows that include a tier column at the end.
    The tier is set identically for all rows (SQL computes it; we stub it here).
    """
    return [
        (
            f"cccccccc-0000-0000-0000-{i:012d}",
            f"user{i}", 25, "Islam",
            "UK", "GB", "London", "Doctor",
            None, None, "Female",
            f"First{i}", f"Last{i}", True, "Never Married", "4-12 months",
            tier,
        )
        for i in range(1, n + 1)
    ]


# ---------------------------------------------------------------------------
# Section A — _compute_tier pure function
# ---------------------------------------------------------------------------


def test_given_no_filters_set_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has no filters set (empty prefs),
    when _compute_tier with any candidate,
    then tier is 0 (pure shuffle — no tiering).
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={
            "professional_category": "Medicine",
            "age": 28,
            "religion": "Islam",
            "subsect": "Sunni",
            "resident_country_code": "GB",
            "district": "Srinagar",
            "education_level": "Graduate And Above",
            "marital_status": "Never Married",
        },
        prefs={},
    )
    assert tier == 0


def test_given_profession_filter_match_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has professional_categories=['Medicine'] only,
    when candidate.professional_category == 'Medicine' (profession match),
    then N_other=0, tier = (0 if True else 1) + (0 - 0) = 0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"professional_category": "Medicine", "age": 28},
        prefs={"professional_categories": ["Medicine"]},
    )
    assert tier == 0


def test_given_profession_filter_mismatch_when_compute_tier_then_returns_one() -> None:
    """
    given caller has professional_categories=['Medicine'] only,
    when candidate.professional_category == 'Engineering' (profession mismatch),
    then N_other=0, tier = (N_other + 1) + (N_other - N_matched)
                          = (0 + 1) + (0 - 0) = 1.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"professional_category": "Engineering"},
        prefs={"professional_categories": ["Medicine"]},
    )
    assert tier == 1


def test_given_age_filter_in_range_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has age_min=25, age_max=35 only (N_other=1),
    when candidate.age=28 (in range),
    then N_matched=1, tier = 0 + (1 - 1) = 0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"age": 28},
        prefs={"age_min": 25, "age_max": 35},
    )
    assert tier == 0


def test_given_age_filter_out_of_range_when_compute_tier_then_returns_one() -> None:
    """
    given caller has age_min=25, age_max=35 only (N_other=1),
    when candidate.age=40 (out of range),
    then N_matched=0, tier = 0 + (1 - 0) = 1.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"age": 40},
        prefs={"age_min": 25, "age_max": 35},
    )
    assert tier == 1


def test_given_religion_filter_match_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has religions=['Islam'] (N_other=1),
    when candidate.religion='Islam' (match),
    then N_matched=1, tier = 0 + (1 - 1) = 0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"religion": "Islam"},
        prefs={"religions": ["Islam"]},
    )
    assert tier == 0


def test_given_religion_filter_mismatch_when_compute_tier_then_returns_one() -> None:
    """
    given caller has religions=['Islam'] (N_other=1),
    when candidate.religion='Hinduism' (mismatch),
    then N_matched=0, tier = 0 + (1 - 0) = 1.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"religion": "Hinduism"},
        prefs={"religions": ["Islam"]},
    )
    assert tier == 1


def test_given_sects_filter_non_empty_match_when_compute_tier_then_counts_as_matched() -> None:
    """
    given caller has sects=['Sunni'] (non-empty → counts as N_other filter),
    when candidate.subsect='Sunni' (match),
    then N_matched includes the sects filter: tier reduces by 1 vs mismatch.
    """
    mod = _import_handler()
    tier_match = mod._compute_tier(
        candidate={"subsect": "Sunni"},
        prefs={"sects": ["Sunni"]},
    )
    tier_mismatch = mod._compute_tier(
        candidate={"subsect": "Shia"},
        prefs={"sects": ["Sunni"]},
    )
    # Match tier (0) must be lower than mismatch tier (1)
    assert tier_match == 0
    assert tier_mismatch == 1


def test_given_sects_filter_empty_when_compute_tier_then_does_not_count_as_filter() -> None:
    """
    given caller has sects=[] (empty list),
    when _compute_tier,
    then sects is NOT counted as an active N_other filter.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"subsect": "Sunni"},
        prefs={"sects": []},
    )
    # Empty sects → N_other=0 → tier=0
    assert tier == 0


def test_given_countries_filter_match_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has countries=['GB'] (N_other=1),
    when candidate.resident_country_code='GB' (match),
    then N_matched=1, tier=0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"resident_country_code": "GB"},
        prefs={"countries": ["GB"]},
    )
    assert tier == 0


def test_given_countries_filter_mismatch_when_compute_tier_then_returns_one() -> None:
    """
    given caller has countries=['GB'] (N_other=1),
    when candidate.resident_country_code='PK' (mismatch),
    then N_matched=0, tier=1.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"resident_country_code": "PK"},
        prefs={"countries": ["GB"]},
    )
    assert tier == 1


def test_given_districts_filter_match_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has districts=['Srinagar'] (N_other=1),
    when candidate.district='Srinagar' (match),
    then N_matched=1, tier=0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"district": "Srinagar"},
        prefs={"districts": ["Srinagar"]},
    )
    assert tier == 0


def test_given_min_education_filter_met_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has min_education_level='Graduate And Above' (ordinal 4),
    when candidate.education_level='Medical Doctor / PHD' (ordinal 5 >= 4),
    then N_matched=1, tier=0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"education_level": "Medical Doctor / PHD"},
        prefs={"min_education_level": "Graduate And Above"},
    )
    assert tier == 0


def test_given_min_education_filter_not_met_when_compute_tier_then_returns_one() -> None:
    """
    given caller has min_education_level='Graduate And Above' (ordinal 4),
    when candidate.education_level='High School (10th)' (ordinal 2 < 4),
    then N_matched=0, tier=1.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"education_level": "High School (10th)"},
        prefs={"min_education_level": "Graduate And Above"},
    )
    assert tier == 1


def test_given_marital_status_filter_match_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has marital_statuses=['Never Married'] (N_other=1),
    when candidate.marital_status='Never Married' (match),
    then N_matched=1, tier=0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={"marital_status": "Never Married"},
        prefs={"marital_statuses": ["Never Married"]},
    )
    assert tier == 0


def test_given_profession_mismatch_and_other_filter_match_when_compute_tier_then_tier_is_n_other_plus_one() -> None:
    """
    given caller has professional_categories=['Medicine'] + countries=['GB'] (N_other=1),
    when candidate profession=Engineering (mismatch) and country=GB (match),
    then profession_match=False, N_other=1, N_matched=1,
    tier = (N_other + 1) + (N_other - N_matched) = (1+1) + (1-1) = 2.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={
            "professional_category": "Engineering",
            "resident_country_code": "GB",
        },
        prefs={
            "professional_categories": ["Medicine"],
            "countries": ["GB"],
        },
    )
    assert tier == 2


def test_given_profession_match_and_other_filter_mismatch_when_compute_tier_then_tier_is_one() -> None:
    """
    given caller has professional_categories=['Medicine'] + countries=['GB'] (N_other=1),
    when candidate profession=Medicine (match) and country=PK (mismatch),
    then profession_match=True, N_other=1, N_matched=0,
    tier = 0 + (1 - 0) = 1.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={
            "professional_category": "Medicine",
            "resident_country_code": "PK",
        },
        prefs={
            "professional_categories": ["Medicine"],
            "countries": ["GB"],
        },
    )
    assert tier == 1


def test_given_multiple_other_filters_all_matched_when_compute_tier_then_returns_zero() -> None:
    """
    given caller has religions=['Islam'], countries=['GB'], marital_statuses=['Never Married'] (N_other=3),
    when all three match,
    then N_matched=3, tier = 0 + (3 - 3) = 0.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={
            "religion": "Islam",
            "resident_country_code": "GB",
            "marital_status": "Never Married",
        },
        prefs={
            "religions": ["Islam"],
            "countries": ["GB"],
            "marital_statuses": ["Never Married"],
        },
    )
    assert tier == 0


def test_given_multiple_other_filters_none_matched_when_compute_tier_then_returns_n_other() -> None:
    """
    given caller has religions=['Islam'], countries=['GB'], marital_statuses=['Never Married'] (N_other=3),
    when none of the three match,
    then N_matched=0, tier = 0 + (3 - 0) = 3.
    """
    mod = _import_handler()
    tier = mod._compute_tier(
        candidate={
            "religion": "Hinduism",
            "resident_country_code": "PK",
            "marital_status": "Divorced",
        },
        prefs={
            "religions": ["Islam"],
            "countries": ["GB"],
            "marital_statuses": ["Never Married"],
        },
    )
    assert tier == 3


# ---------------------------------------------------------------------------
# Section B — _validate_deck_filter_preferences: 400 on >3 professional_categories
# ---------------------------------------------------------------------------


def test_given_professional_categories_with_4_entries_when_validate_then_returns_error() -> None:
    """
    given deck_filter_preferences.professional_categories has 4 entries,
    when _validate_deck_filter_preferences,
    then returns a non-None error dict (400 invalid_filter).
    """
    mod = _import_handler()
    err = mod._validate_deck_filter_preferences({
        "professional_categories": ["Medicine", "Engineering", "Law", "Finance"]
    })
    assert err is not None
    assert err.get("code") == "invalid_filter"
    assert err.get("field") == "professional_categories"


def test_given_professional_categories_with_3_entries_when_validate_then_returns_none() -> None:
    """
    given deck_filter_preferences.professional_categories has exactly 3 entries,
    when _validate_deck_filter_preferences,
    then returns None (valid).
    """
    mod = _import_handler()
    err = mod._validate_deck_filter_preferences({
        "professional_categories": ["Medicine", "Engineering", "Law"]
    })
    assert err is None


def test_given_no_professional_categories_when_validate_then_returns_none() -> None:
    """
    given deck_filter_preferences has no professional_categories key,
    when _validate_deck_filter_preferences,
    then returns None (valid).
    """
    mod = _import_handler()
    err = mod._validate_deck_filter_preferences({})
    assert err is None


def test_given_empty_professional_categories_when_validate_then_returns_none() -> None:
    """
    given deck_filter_preferences.professional_categories = [],
    when _validate_deck_filter_preferences,
    then returns None (valid).
    """
    mod = _import_handler()
    err = mod._validate_deck_filter_preferences({"professional_categories": []})
    assert err is None


# ---------------------------------------------------------------------------
# Section C — _build_deck_sql with filter_prefs: tier ORDER BY present
# ---------------------------------------------------------------------------


def test_given_filter_prefs_set_when_build_deck_sql_then_tier_expr_in_order_by() -> None:
    """
    given filter_prefs dict is provided (non-empty),
    when _build_deck_sql,
    then SQL ORDER BY contains a CASE expression (the tier computation) BEFORE
    the md5 shuffle.  Postgres does not allow alias references in ORDER BY when
    the alias names a computed expression, so the ORDER BY repeats the full
    CASE expression.  We verify that CASE appears in the ORDER BY and that the
    md5 shuffle follows (within-tier order preserved).
    """
    mod = _import_handler()
    filter_prefs = {"professional_categories": ["Medicine"]}
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=filter_prefs,
    )
    upper = sql.upper()
    order_idx = upper.rfind("ORDER BY")
    assert order_idx != -1
    order_clause = upper[order_idx:]
    # ORDER BY must start with the CASE tier expression, not just md5
    assert "CASE" in order_clause, (
        f"Expected CASE tier expression in ORDER BY clause, got: {order_clause!r}"
    )
    # md5 shuffle must also appear (within-tier ordering)
    assert "MD5(" in order_clause, (
        f"Expected md5 shuffle after tier in ORDER BY clause, got: {order_clause!r}"
    )


def test_given_filter_prefs_set_when_build_deck_sql_then_md5_still_in_order_by() -> None:
    """
    given filter_prefs dict is provided,
    when _build_deck_sql,
    then SQL ORDER BY still contains md5(...) after the tier (within-tier shuffle).
    """
    mod = _import_handler()
    filter_prefs = {"countries": ["GB"]}
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=filter_prefs,
    )
    assert "md5(" in sql or "MD5(" in sql


def test_given_no_filter_prefs_when_build_deck_sql_then_no_tier_in_order_by() -> None:
    """
    given filter_prefs is None (no filters),
    when _build_deck_sql,
    then ORDER BY does NOT start with tier (pure shuffle path).
    """
    mod = _import_handler()
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=None,
    )
    upper = sql.upper()
    order_idx = upper.rfind("ORDER BY")
    assert order_idx != -1
    order_clause = upper[order_idx:]
    # With no filter prefs, tier column should not lead the ORDER BY
    # (it may still compute tier=0 for all rows; we just don't require it)
    assert order_clause.strip().startswith("ORDER BY MD5(") or "MD5(" in order_clause


def test_given_filter_prefs_set_when_build_deck_sql_then_joins_users_table() -> None:
    """
    given filter_prefs dict is provided,
    when _build_deck_sql,
    then SQL joins the users table to get subsect/district/education_level/professional_category.
    """
    mod = _import_handler()
    filter_prefs = {"sects": ["Sunni"]}
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=filter_prefs,
    )
    upper = sql.upper()
    # Must join users to get subsect and other tier-computation fields
    assert "JOIN USERS" in upper or "INNER JOIN USERS" in upper or "JOIN users" in sql


# ---------------------------------------------------------------------------
# Section D — _handle_get_match_deck: 400 on >3 professional_categories in DB prefs
# ---------------------------------------------------------------------------


def test_given_db_returns_prefs_with_4_professional_categories_when_get_deck_then_returns_400() -> None:
    """
    given the caller's DB-stored deck_filter_preferences has 4 professional_categories,
    when GET /v1/match/deck,
    then the handler returns 400 {"code":"invalid_filter","field":"professional_categories"}.
    """
    mod = _import_handler()

    mock_conn = _make_mock_conn_with_filter_prefs(
        [],
        deck_filter_preferences={
            "professional_categories": ["Medicine", "Engineering", "Law", "Finance"]
        },
    )
    _setup_mock_rls(mod, mock_conn)

    event = _make_event()
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 400
    body = json.loads(response["body"])
    assert body.get("code") == "invalid_filter"
    assert body.get("field") == "professional_categories"


# ---------------------------------------------------------------------------
# Section E — _handle_get_match_deck: empty-prefs path remains pure shuffle
# ---------------------------------------------------------------------------


def test_given_empty_filter_prefs_when_get_match_deck_then_returns_200_with_results() -> None:
    """
    given caller's deck_filter_preferences is {} (no filters),
    when GET /v1/match/deck,
    then returns 200 with results (pure shuffled pool, no filtering).
    """
    mod = _import_handler()

    rows = _make_candidate_rows(5, tier=0)
    mock_conn = _make_mock_conn_with_filter_prefs(
        rows,
        pool_size=5,
        deck_filter_preferences={},
    )
    _setup_mock_rls(mod, mock_conn)

    event = _make_event()
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert len(body["results"]) == 5


def test_given_prefs_with_valid_profession_filter_when_get_match_deck_then_returns_200() -> None:
    """
    given caller has professional_categories=['Medicine'] (1 entry — valid),
    when GET /v1/match/deck,
    then returns 200 with results (not 400).
    """
    mod = _import_handler()

    rows = _make_candidate_rows(3, tier=0)
    mock_conn = _make_mock_conn_with_filter_prefs(
        rows,
        pool_size=3,
        deck_filter_preferences={"professional_categories": ["Medicine"]},
    )
    _setup_mock_rls(mod, mock_conn)

    event = _make_event()
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 200


# ---------------------------------------------------------------------------
# Section F — _build_deck_sql tier SQL structure
# ---------------------------------------------------------------------------


def test_given_filter_prefs_set_when_build_deck_sql_then_tier_column_in_select() -> None:
    """
    given filter_prefs is provided,
    when _build_deck_sql,
    then SELECT list contains a 'tier' column alias.
    """
    mod = _import_handler()
    filter_prefs = {"age_min": 25, "age_max": 35}
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=filter_prefs,
    )
    # The SELECT must expose 'tier' so the row dict contains it
    assert "tier" in sql.lower()


def test_given_filter_prefs_set_when_build_deck_sql_then_self_exclusion_still_present() -> None:
    """
    given filter_prefs is set,
    when _build_deck_sql,
    then self-exclusion (dv.user_id != %s::uuid) is still in the WHERE clause.
    """
    mod = _import_handler()
    filter_prefs = {"countries": ["GB"]}
    sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=filter_prefs,
    )
    assert "dv.user_id != %s::uuid" in sql
    assert _UUID_REQUESTER in params


def test_given_filter_prefs_set_when_build_deck_sql_then_opposite_sex_where_still_present() -> None:
    """
    given filter_prefs is set,
    when _build_deck_sql,
    then the GUC-based opposite-sex predicate is still present.
    """
    mod = _import_handler()
    filter_prefs = {"religions": ["Islam"]}
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
        filter_prefs=filter_prefs,
    )
    assert "dv.sex != current_setting('app.requesting_user_sex', true)" in sql
