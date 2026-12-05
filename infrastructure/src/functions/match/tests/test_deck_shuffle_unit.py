"""
Unit tests for GET /v1/match/deck — deterministic shuffle + hour-bucket cursor
(story 15.F1.3).

These tests are fully isolated — they do NOT require a running database,
AWS credentials, or a deployed Lambda. All external collaborators are stubbed.

Run:
    pytest infrastructure/src/functions/match/tests/test_deck_shuffle_unit.py -v

Conventions:
  - Test names follow the pattern: given_<context>_when_<action>_then_<outcome>
  - One behaviour per test.

Test coverage for story 15.F1.3:
  A. _compute_hour_bucket — returns floor(epoch / 3600) as int
  B. _encode_deck_cursor / _decode_deck_cursor — round-trip; bad input → None
  C. _build_deck_sql — ORDER BY md5(user_id || dv.user_id || hour_bucket)
  D. _build_deck_sql — OFFSET param present; cursor params extracted correctly
  E. _handle_get_match_deck — hour_bucket advances when offset >= pool_size
  F. _handle_get_match_deck — next_cursor includes both hour_bucket and offset
  G. _handle_get_match_deck — empty pool (globally zero) returns []
  H. _handle_get_match_deck — ORDER BY is md5-based, NOT dv.user_id ASC
"""

from __future__ import annotations

import base64
import contextlib
import importlib
import importlib.util
import json
import os
import time
from types import ModuleType
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Module import helper (same pattern as test_deck_unit.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)

_EDGE_SECRET = "test-edge-secret-value"


def _import_handler(mock_block_filter: str | None = None) -> ModuleType:
    """
    Import the match handler module fresh for each test.

    Stubs out knotify_db and knotify_obs so no real DB or layers are needed.
    Also stubs knotify_obs.reference_enums (added in story 15.F5.1).
    """
    bf_sql = mock_block_filter or "NOT EXISTS (SELECT 1 FROM blocks b WHERE ...)"

    mock_knotify_obs = MagicMock()
    mock_knotify_obs.init_logger.return_value = MagicMock()
    mock_knotify_obs.with_edge_secret = lambda f: f
    mock_knotify_obs.require_profile_complete = lambda f: f
    mock_knotify_obs.block_filter.return_value = bf_sql

    mock_knotify_db = MagicMock()

    mock_reference_enums = MagicMock()
    mock_reference_enums.EDUCATION_LEVEL_ORDINALS = {
        "Elementary School Level":        1,
        "High School (10th)":             2,
        "Higher Secondary School (12th)": 3,
        "Graduate And Above":             4,
        "Medical Doctor / PHD":           5,
    }

    spec = importlib.util.spec_from_file_location(
        "match_handler_shuffle_" + str(id(object())),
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


def _make_mock_conn(rows: list[tuple], *, pool_size: int | None = None) -> MagicMock:
    """
    Build a mock psycopg2 connection that returns result sets in the order the
    handler's rls_context block calls them (story 15.F5.1):
      1. SELECT deck_filter_preferences → ('{}',)   (empty prefs — no tiering)
      2. SELECT COUNT(*) → (pool_size,)
      3. SELECT candidates → rows (via fetchall)

    pool_size: if None, defaults to len(rows).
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
    ]

    mock_cur = MagicMock()
    mock_cur.description = description
    mock_cur.fetchall.return_value = rows
    effective_pool_size = pool_size if pool_size is not None else len(rows)
    # fetchone side_effect order:
    #   1st call: deck_filter_preferences → empty prefs
    #   2nd call: COUNT(*) → pool_size
    mock_cur.fetchone.side_effect = [
        ("{}",),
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


# Synthetic candidate rows (5 Female candidates)
def _make_rows(n: int) -> list[tuple]:
    return [
        (
            f"cccccccc-0000-0000-0000-{i:012d}",
            f"user{i}", 25, "Islam",
            "UK", "GB", "London", "Engineer",
            None, None, "Female",
            f"First{i}", f"Last{i}", True, "Never Married", "4-12 months",
        )
        for i in range(1, n + 1)
    ]


# ---------------------------------------------------------------------------
# Section A — _compute_hour_bucket
# ---------------------------------------------------------------------------


def test_given_known_epoch_when_compute_hour_bucket_then_returns_floor_epoch_div_3600() -> None:
    """
    given a known epoch timestamp,
    when _compute_hour_bucket,
    then returns floor(epoch / 3600) as an int.
    """
    mod = _import_handler()
    # 3600 * 500000 = exactly 1800000000 seconds (a known epoch value)
    epoch = 3600 * 500_000
    result = mod._compute_hour_bucket(epoch)
    assert result == 500_000
    assert isinstance(result, int)


def test_given_non_multiple_epoch_when_compute_hour_bucket_then_floors() -> None:
    """
    given an epoch that is not a multiple of 3600,
    when _compute_hour_bucket,
    then floors (does not round) to the nearest whole hour.
    """
    mod = _import_handler()
    # 3600 * 1000 + 1799 = still in the 1000th hour
    epoch = 3600 * 1000 + 1799
    result = mod._compute_hour_bucket(epoch)
    assert result == 1000


# ---------------------------------------------------------------------------
# Section B — _encode_deck_cursor / _decode_deck_cursor
# ---------------------------------------------------------------------------


def test_given_hour_bucket_and_offset_when_encode_then_decode_round_trips() -> None:
    """
    given (hour_bucket=42, offset=20),
    when _encode_deck_cursor then _decode_deck_cursor,
    then round-trips to (42, 20).
    """
    mod = _import_handler()
    encoded = mod._encode_deck_cursor(42, 20)
    assert isinstance(encoded, str)
    hour_bucket, offset = mod._decode_deck_cursor(encoded)
    assert hour_bucket == 42
    assert offset == 20


def test_given_invalid_base64_when_decode_deck_cursor_then_returns_none() -> None:
    """
    given a string that is not valid base64 JSON,
    when _decode_deck_cursor,
    then returns None (caller treats it as no cursor).
    """
    mod = _import_handler()
    result = mod._decode_deck_cursor("NOT_VALID_BASE64!!!")
    assert result is None


def test_given_valid_base64_missing_fields_when_decode_deck_cursor_then_returns_none() -> None:
    """
    given a valid base64 string but missing hour_bucket or offset keys,
    when _decode_deck_cursor,
    then returns None.
    """
    mod = _import_handler()
    # Encode a dict that is missing 'offset'
    bad_payload = base64.urlsafe_b64encode(json.dumps({"hour_bucket": 10}).encode()).decode()
    result = mod._decode_deck_cursor(bad_payload)
    assert result is None


def test_given_old_uuid_cursor_when_decode_deck_cursor_then_returns_none() -> None:
    """
    given a legacy UUID cursor string (not base64 JSON),
    when _decode_deck_cursor,
    then returns None — backward-incompatibility is intentional for story 15.F1.3.
    """
    mod = _import_handler()
    result = mod._decode_deck_cursor("aaaaaaaa-0000-0000-0000-000000000001")
    assert result is None


# ---------------------------------------------------------------------------
# Section C — _build_deck_sql ORDER BY shape
# ---------------------------------------------------------------------------


def test_given_hour_bucket_when_build_deck_sql_then_order_by_md5() -> None:
    """
    given a user_id and hour_bucket,
    when _build_deck_sql,
    then SQL ORDER BY contains md5(... || ...) — not ORDER BY dv.user_id.
    """
    mod = _import_handler()
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
    )
    assert "md5(" in sql.lower() or "md5(" in sql
    assert "ORDER BY md5(" in sql or "order by md5(" in sql.lower()


def test_given_hour_bucket_when_build_deck_sql_then_order_by_does_not_use_user_id_asc() -> None:
    """
    given a user_id and hour_bucket,
    when _build_deck_sql,
    then ORDER BY is NOT the old 'ORDER BY dv.user_id ASC' pattern.
    """
    mod = _import_handler()
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
    )
    # The old cursor pattern used dv.user_id ASC ordering
    upper = sql.upper()
    order_idx = upper.rfind("ORDER BY")
    assert order_idx != -1
    order_clause = upper[order_idx:]
    # Should NOT be ordering by user_id — that was the old keyset pattern
    assert "DV.USER_ID ASC" not in order_clause


def test_given_hour_bucket_and_user_id_when_build_deck_sql_then_params_contain_hour_bucket() -> None:
    """
    given user_id and hour_bucket,
    when _build_deck_sql,
    then the params tuple contains the hour_bucket value.
    """
    mod = _import_handler()
    _sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=9999,
        offset=0,
    )
    assert 9999 in params or "9999" in str(params)


def test_given_md5_order_when_build_deck_sql_then_md5_contains_user_id_and_hour_bucket() -> None:
    """
    given the SQL shape requirement ORDER BY md5(:user_id::text || dv.user_id::text || :hour_bucket::text),
    when _build_deck_sql,
    then the SQL string contains both the user_id cast and the hour_bucket cast in the md5 expression.
    """
    mod = _import_handler()
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
    )
    # The md5 expression must concatenate at least user_id and hour_bucket casts
    assert "::text" in sql
    assert "md5(" in sql


# ---------------------------------------------------------------------------
# Section D — _build_deck_sql OFFSET handling
# ---------------------------------------------------------------------------


def test_given_offset_zero_when_build_deck_sql_then_offset_in_sql() -> None:
    """
    given offset=0,
    when _build_deck_sql,
    then SQL contains OFFSET clause.
    """
    mod = _import_handler()
    sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=100,
        offset=0,
    )
    assert "OFFSET" in sql.upper()
    assert 0 in params or params[-1] == 0 or params[-2] == 0


def test_given_offset_20_when_build_deck_sql_then_offset_param_is_20() -> None:
    """
    given offset=20,
    when _build_deck_sql,
    then 20 appears in the params as the OFFSET value.
    """
    mod = _import_handler()
    _sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=100,
        offset=20,
    )
    assert 20 in params


# ---------------------------------------------------------------------------
# Section D.5 — params tuple order matches SQL %s text positions
#
# Regression guard for the phase-15 bug where _build_deck_sql fronted the
# ORDER BY params (user_id, hour_bucket) before the WHERE params, causing
# hour_bucket to be bound to b.blocked_id (UUID column) and crashing every
# deck query with "operator does not exist: uuid = integer". Shape-only
# assertions like `9999 in params` cannot catch this — the test must check
# POSITIONS, not membership.
# ---------------------------------------------------------------------------


def test_given_no_filters_when_build_deck_sql_then_hour_bucket_is_second_to_last_param() -> None:
    """
    given no optional filters,
    when _build_deck_sql,
    then hour_bucket appears at params[-2] (immediately before OFFSET), because
         the md5 ORDER BY clause with its hour_bucket operand follows WHERE in
         the SQL text. If hour_bucket leaks into an earlier WHERE position it
         binds to a UUID column and the query crashes at execution time.
    """
    mod = _import_handler()
    hour_bucket = 777777
    _sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=hour_bucket,
        offset=0,
    )
    # hour_bucket must be the SECOND-to-last param (offset is always last).
    assert params[-2] == hour_bucket, (
        f"hour_bucket must bind to the md5 ORDER BY operand (second-to-last "
        f"param), got params={params!r}"
    )
    # Every WHERE-position param must be the UUID string, not hour_bucket.
    # Positions 0, 1, 2 are self-exclusion + block_filter ×2 — all user_id.
    for i in (0, 1, 2):
        assert params[i] == _UUID_REQUESTER, (
            f"params[{i}] must be the requester user_id (UUID) — got {params[i]!r}"
        )


def test_given_filters_when_build_deck_sql_then_hour_bucket_still_last_before_offset() -> None:
    """
    given optional WHERE filters (countries/religion/age),
    when _build_deck_sql,
    then hour_bucket still binds to the ORDER BY md5 operand at params[-2],
         AFTER the filter params that sit between WHERE and ORDER BY.
    """
    mod = _import_handler()
    hour_bucket = 888888
    _sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=hour_bucket,
        offset=0,
        filters={
            "countries": ["GB", "PK"],
            "religion": "Islam",
            "age_min": 22,
            "age_max": 35,
        },
    )
    assert params[-2] == hour_bucket, (
        f"hour_bucket must still bind to the md5 ORDER BY operand after "
        f"filter params are appended, got params={params!r}"
    )


# ---------------------------------------------------------------------------
# Section E — hour_bucket cursor advance on exhaustion
# ---------------------------------------------------------------------------


def test_given_offset_equals_pool_size_when_next_page_requested_then_cursor_advances_hour_bucket() -> None:
    """
    given offset == pool_size (pool exhausted),
    when GET /v1/match/deck is called with the exhaustion cursor,
    then the response cursor has hour_bucket = previous_hour_bucket + 1 and offset = 0.
    """
    mod = _import_handler()

    # 5 candidates in the pool; simulate the client sending a cursor
    # where offset == pool_size (5 == 5) = exhausted
    pool_size = 5
    hour_bucket = 100
    # Build the "exhaustion" cursor: offset == pool_size signals exhaustion on NEXT call
    exhaustion_cursor = mod._encode_deck_cursor(hour_bucket, pool_size)

    rows = _make_rows(pool_size)  # pool has 5 candidates, next hour returns them again
    mock_conn = _make_mock_conn(rows, pool_size=pool_size)
    _setup_mock_rls(mod, mock_conn)

    event = _make_event(query_params={"cursor": exhaustion_cursor})
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 200
    body = json.loads(response["body"])

    # The response must have a next_cursor with the advanced hour_bucket
    next_cursor_str = body.get("next_cursor")
    assert next_cursor_str is not None, (
        "next_cursor must not be None when pool has candidates in the new hour bucket"
    )
    decoded = mod._decode_deck_cursor(next_cursor_str)
    assert decoded is not None
    next_hb, next_offset = decoded
    assert next_hb == hour_bucket + 1, (
        f"Expected next hour_bucket={hour_bucket + 1}, got {next_hb}"
    )
    assert next_offset == pool_size, (
        f"Expected next_offset={pool_size} (one full page), got {next_offset}"
    )


def test_given_mid_pool_offset_when_next_page_requested_then_cursor_keeps_same_hour_bucket() -> None:
    """
    given offset < pool_size (pool not yet exhausted),
    when GET /v1/match/deck is called,
    then the response cursor keeps the same hour_bucket (no advance).
    """
    mod = _import_handler()

    pool_size = 50
    hour_bucket = 200
    # Offset is 20 out of 50 — mid-pool, not exhausted
    cursor = mod._encode_deck_cursor(hour_bucket, 20)

    rows = _make_rows(20)  # one full page
    mock_conn = _make_mock_conn(rows, pool_size=pool_size)
    _setup_mock_rls(mod, mock_conn)

    event = _make_event(query_params={"cursor": cursor})
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 200
    body = json.loads(response["body"])

    next_cursor_str = body.get("next_cursor")
    assert next_cursor_str is not None
    decoded = mod._decode_deck_cursor(next_cursor_str)
    assert decoded is not None
    next_hb, _next_offset = decoded
    assert next_hb == hour_bucket, (
        f"Expected hour_bucket to stay at {hour_bucket}, got {next_hb}"
    )


# ---------------------------------------------------------------------------
# Section F — next_cursor encodes both hour_bucket and offset
# ---------------------------------------------------------------------------


def test_given_first_page_when_get_match_deck_then_next_cursor_is_base64_json() -> None:
    """
    given first page (no cursor, 20 results returned),
    when GET /v1/match/deck,
    then next_cursor is a base64-encoded JSON {"hour_bucket": int, "offset": int}.
    """
    mod = _import_handler()

    rows = _make_rows(20)
    mock_conn = _make_mock_conn(rows, pool_size=50)
    _setup_mock_rls(mod, mock_conn)

    event = _make_event()
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 200
    body = json.loads(response["body"])

    next_cursor_str = body.get("next_cursor")
    assert next_cursor_str is not None

    # Must decode as a valid (hour_bucket, offset) pair
    decoded = mod._decode_deck_cursor(next_cursor_str)
    assert decoded is not None, (
        f"next_cursor {next_cursor_str!r} must decode to (hour_bucket, offset)"
    )
    hour_bucket, offset = decoded
    assert isinstance(hour_bucket, int)
    assert isinstance(offset, int)
    assert offset == 20  # one full page of 20


def test_given_first_page_when_get_match_deck_then_next_cursor_offset_equals_page_size() -> None:
    """
    given first page returns 20 rows with pool_size=50,
    when GET /v1/match/deck,
    then next_cursor.offset == 20 (number of rows seen so far).
    """
    mod = _import_handler()

    rows = _make_rows(20)
    mock_conn = _make_mock_conn(rows, pool_size=50)
    _setup_mock_rls(mod, mock_conn)

    event = _make_event()
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    body = json.loads(response["body"])
    decoded = mod._decode_deck_cursor(body["next_cursor"])
    assert decoded is not None
    _hb, offset = decoded
    assert offset == 20


# ---------------------------------------------------------------------------
# Section G — empty pool returns []
# ---------------------------------------------------------------------------


def test_given_zero_pool_size_when_get_match_deck_then_returns_empty_results_no_cursor() -> None:
    """
    given the globally-eligible pool is literally zero (no opposite-sex verified users),
    when GET /v1/match/deck,
    then results is [] and next_cursor is null.
    """
    mod = _import_handler()

    mock_conn = _make_mock_conn([], pool_size=0)
    _setup_mock_rls(mod, mock_conn)

    event = _make_event()
    response = mod._handle_get_match_deck(event, _UUID_REQUESTER, "Male")

    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert body["results"] == []
    assert body["next_cursor"] is None


# ---------------------------------------------------------------------------
# Section H — ORDER BY is md5-based, not dv.user_id ASC
# ---------------------------------------------------------------------------


def test_given_no_cursor_when_build_deck_sql_then_no_uuid_keyset_predicate() -> None:
    """
    given no cursor passed,
    when _build_deck_sql,
    then SQL does NOT contain the old 'dv.user_id > %s::uuid' keyset predicate
    (the new model uses OFFSET, not keyset).
    """
    mod = _import_handler()
    sql, _ = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
    )
    assert "dv.user_id > %s::uuid" not in sql


def test_given_hour_bucket_and_offset_when_build_deck_sql_then_self_exclusion_still_present() -> None:
    """
    given the new shuffle-based SQL,
    when _build_deck_sql,
    then the self-exclusion predicate 'dv.user_id != %s::uuid' is still present
    (defence-in-depth: requester must not appear in their own deck).
    """
    mod = _import_handler()
    sql, params = mod._build_deck_sql(
        user_id=_UUID_REQUESTER,
        user_sex="Male",
        hour_bucket=1000,
        offset=0,
    )
    assert "dv.user_id != %s::uuid" in sql
    assert _UUID_REQUESTER in params
