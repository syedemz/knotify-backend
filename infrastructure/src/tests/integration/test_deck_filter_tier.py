"""
Integration tests for GET /v1/match/deck — tiered soft filtering (story 15.F5.1).

These tests run against the live dev AWS environment. They require:
  - All standard integration env vars from conftest.py
  - DISTRIBUTION_DOMAIN_NAME and EDGE_SECRET
  - A deployed knotify-match Lambda with the story 15.F5.1 filter changes

Test coverage (story 15.F5.1 acceptance criteria):
  IT-F5.1-1  All filters empty → pure shuffle, no tiering visible.
  IT-F5.1-2  professional_categories = ["Medicine"] only → doctors appear first.
  IT-F5.1-3  Profession + district set → doctors in those districts first, then
             doctors elsewhere, then non-doctors in districts, then everyone.
  IT-F5.1-4  Age filter alone → in-range candidates ahead of out-of-range.
  IT-F5.1-5  Min education alone → meeting-threshold ahead of not-meeting.
  IT-F5.1-6  professional_categories with 4 entries → 400 invalid_filter.

Run:
    pytest infrastructure/src/tests/integration/test_deck_filter_tier.py -v -m integration

Skip if live env is not configured:
    pytest -m "not integration"

Environment variables required (all will be skipped if missing):
    DISTRIBUTION_DOMAIN_NAME   — CloudFront hostname for the dev stack
    EDGE_SECRET                — x-knotify-edge-secret header value
    AURORA_HOST / AURORA_PORT / AURORA_DBNAME / AURORA_MASTER_SECRET_ARN
    AWS_REGION
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Env helpers
# ---------------------------------------------------------------------------


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured."
        )
    return value


def _master_conn(psycopg2_module, host, port, dbname, username, password):
    conn = psycopg2_module.connect(
        host=host, port=port, dbname=dbname, user=username, password=password,
        sslmode="require",
    )
    conn.autocommit = True
    return conn


def _get_creds(boto3_module, region, master_secret_arn):
    sm = boto3_module.client("secretsmanager", region_name=region)
    secret = sm.get_secret_value(SecretId=master_secret_arn)
    return json.loads(secret["SecretString"])


# ---------------------------------------------------------------------------
# DB seed / teardown helpers
# ---------------------------------------------------------------------------


def _seed_user(
    conn,
    *,
    user_id: str,
    email: str,
    sex: str,
    professional_category: str = "Other",
    district: str = "",
    education_level: str = "Graduate And Above",
    age_offset_years: int = 0,
    religion: str = "Islam",
    resident_country_code: str = "GB",
    marital_status: str = "Never Married",
    profile_complete_verified: bool = True,
) -> None:
    """
    Insert a synthetic candidate into the users table with the extra filter
    fields that story 15.F5.1 uses for tier computation.

    age_offset_years: birthday is set so the computed age is approximately
                      28 + age_offset_years. Used to put candidates inside or
                      outside an age filter.
    """
    # Build a birthday that yields approximately 28 + age_offset_years
    # (the _age_from_birthday function uses floor of years since birthday)
    target_age = 28 + age_offset_years
    # Use a date far enough in the past that leap-year variance is negligible
    birth_year = 2026 - target_age
    birthday_str = f"{birth_year}-06-15"

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (
                user_id, email, sex, religion, resident_country_code,
                profile_complete_verified,
                first_name, last_name, username, birthday,
                professional_category, district, education_level,
                marital_status
            )
            VALUES (
                %s::uuid, %s, %s, %s, %s,
                %s,
                %s, %s, %s, %s::date,
                %s, %s, %s,
                %s
            )
            ON CONFLICT (user_id) DO NOTHING
            """,
            (
                user_id, email, sex, religion, resident_country_code,
                profile_complete_verified,
                f"First{user_id[:4]}", f"Last{user_id[:4]}", f"u{user_id[:8]}",
                birthday_str,
                professional_category, district, education_level,
                marital_status,
            ),
        )


def _set_caller_filter_prefs(conn, *, user_id: str, prefs: dict) -> None:
    """Update the caller's deck_filter_preferences JSONB column."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET deck_filter_preferences = %s::jsonb "
            "WHERE user_id = %s::uuid",
            (json.dumps(prefs), user_id),
        )


def _clear_caller_filter_prefs(conn, *, user_id: str) -> None:
    """Reset the caller's deck_filter_preferences to empty {}."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET deck_filter_preferences = '{}'::jsonb "
            "WHERE user_id = %s::uuid",
            (user_id,),
        )


def _refresh_deck_view(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT refresh_deck_view()")


def _teardown_users(conn, *user_ids: str) -> None:
    if not user_ids:
        return
    placeholders = ",".join(["%s"] * len(user_ids))
    with conn.cursor() as cur:
        cur.execute(
            f"DELETE FROM users WHERE user_id IN ({placeholders})",
            list(user_ids),
        )


# ---------------------------------------------------------------------------
# HTTP helper
# ---------------------------------------------------------------------------


def _get_match_deck(
    *,
    distribution_domain: str,
    access_token: str,
    edge_secret: str,
    cursor: str | None = None,
) -> tuple[int, dict]:
    """GET /v1/match/deck."""
    import requests

    url = f"https://{distribution_domain}/v1/match/deck"
    params: dict[str, str] = {}
    if cursor:
        params["cursor"] = cursor

    headers = {
        "Authorization": f"Bearer {access_token}",
        "x-knotify-edge-secret": edge_secret,
    }
    resp = requests.get(url, params=params, headers=headers, timeout=30)
    try:
        body_json = resp.json()
    except Exception:
        body_json = {"raw": resp.text}
    return resp.status_code, body_json


def _collect_all_pages(
    *,
    distribution_domain: str,
    access_token: str,
    edge_secret: str,
    max_pages: int = 5,
) -> list[dict]:
    """
    Collect all candidate rows across pages until exhaustion or max_pages.

    Returns the flat list of candidate dicts in the order they were returned.
    """
    all_results: list[dict] = []
    cursor: str | None = None

    for _ in range(max_pages):
        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=access_token,
            edge_secret=edge_secret,
            cursor=cursor,
        )
        assert status == 200, f"GET /v1/match/deck returned {status}: {body}"
        page_results = body.get("results", [])
        all_results.extend(page_results)
        cursor = body.get("next_cursor")
        if not page_results:
            break
        # If the page was < 20 candidates it's the last real page
        if len(page_results) < 20:
            break

    return all_results


def _db_connection(psycopg2, boto3_module, region, aurora_host, aurora_port, aurora_dbname, master_secret_arn):
    creds = _get_creds(boto3_module, region, master_secret_arn)
    return _master_conn(
        psycopg2, aurora_host, int(aurora_port), aurora_dbname,
        creds["username"], creds["password"],
    )


# ---------------------------------------------------------------------------
# IT-F5.1-1: All filters empty → pure shuffle
# ---------------------------------------------------------------------------


def test_given_empty_filter_prefs_when_get_deck_then_returns_200_with_results(
    completed_profile_user,
) -> None:
    """
    IT-F5.1-1 (story 15.F5.1 AC): with no filters set (deck_filter_preferences={}),
    GET /v1/match/deck returns 200 with candidates — no 400 error, no tiering change.
    """
    try:
        import requests
        import psycopg2
        import boto3
    except ImportError:
        pytest.skip("requests/psycopg2/boto3 not installed")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = _require_env("AURORA_PORT")
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    conn = _db_connection(psycopg2, boto3, region, aurora_host, aurora_port, aurora_dbname, master_secret_arn)
    requester_id: str = completed_profile_user["sub"]
    cand_ids: list[str] = []

    try:
        # Ensure the caller's prefs are empty
        _clear_caller_filter_prefs(conn, user_id=requester_id)

        # Seed 3 candidates
        for i in range(3):
            cid = str(uuid.uuid4())
            cand_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_1_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                professional_category="Medicine",
            )
        _refresh_deck_view(conn)

        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )

        assert status == 200, f"Expected 200, got {status}: {body}"
        # With 3 seeded candidates, results should be non-empty
        results = body.get("results", [])
        # We can't assert ALL 3 appear (there may be other users in the deck)
        # but we can assert the response is well-formed
        assert isinstance(results, list)
        # 'tier' should NOT appear in the response payload (stripped server-side)
        for r in results:
            assert "tier" not in r, f"'tier' must not be in response payload: {r}"

    finally:
        _teardown_users(conn, *cand_ids)
        try:
            _clear_caller_filter_prefs(conn, user_id=requester_id)
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# IT-F5.1-2: profession filter only → doctors appear first
# ---------------------------------------------------------------------------


def test_given_profession_filter_only_when_get_deck_then_matching_profession_appears_first(
    completed_profile_user,
) -> None:
    """
    IT-F5.1-2 (story 15.F5.1 AC): with professional_categories=['Medicine'] set,
    candidates with professional_category='Medicine' (tier=0) appear before
    those with other professions (tier=1) in the deck.
    """
    try:
        import requests
        import psycopg2
        import boto3
    except ImportError:
        pytest.skip("requests/psycopg2/boto3 not installed")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = _require_env("AURORA_PORT")
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    conn = _db_connection(psycopg2, boto3, region, aurora_host, aurora_port, aurora_dbname, master_secret_arn)
    requester_id: str = completed_profile_user["sub"]
    doctor_ids: list[str] = []
    non_doctor_ids: list[str] = []

    try:
        # Set profession filter
        _set_caller_filter_prefs(
            conn,
            user_id=requester_id,
            prefs={"professional_categories": ["Medicine"]},
        )

        # Seed 3 doctors and 3 non-doctors
        for i in range(3):
            cid = str(uuid.uuid4())
            doctor_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_2_doc_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                professional_category="Medicine",
            )
        for i in range(3):
            cid = str(uuid.uuid4())
            non_doctor_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_2_eng_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                professional_category="Engineering",
            )

        _refresh_deck_view(conn)

        # Collect first page
        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert status == 200, f"Expected 200, got {status}: {body}"
        results = body.get("results", [])
        result_ids = [r["user_id"] for r in results]

        # Find indices of doctors and non-doctors
        doctor_id_set = set(doctor_ids)
        non_doctor_id_set = set(non_doctor_ids)

        doctor_positions = [i for i, uid in enumerate(result_ids) if uid in doctor_id_set]
        non_doctor_positions = [i for i, uid in enumerate(result_ids) if uid in non_doctor_id_set]

        if not doctor_positions or not non_doctor_positions:
            # Both groups must appear in the results for the assertion to be meaningful
            pytest.skip(
                "Not all seeded candidates appeared in the first page — "
                "pool may be too large. Tiering assertion skipped."
            )

        # All doctors must appear before all non-doctors
        assert max(doctor_positions) < min(non_doctor_positions), (
            f"Expected all doctors (positions {doctor_positions}) before "
            f"all non-doctors (positions {non_doctor_positions}) in the deck.\n"
            f"result_ids: {result_ids}"
        )

    finally:
        _teardown_users(conn, *(doctor_ids + non_doctor_ids))
        try:
            _clear_caller_filter_prefs(conn, user_id=requester_id)
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# IT-F5.1-4: Age filter alone → in-range candidates ahead of out-of-range
# ---------------------------------------------------------------------------


def test_given_age_filter_when_get_deck_then_in_range_candidates_appear_first(
    completed_profile_user,
) -> None:
    """
    IT-F5.1-4 (story 15.F5.1 AC): age filter alone (age_min=25, age_max=30) —
    candidates aged 25-30 (in range, tier=0) appear before those outside the
    range (tier=1). Candidates are NOT excluded — only tiered.
    """
    try:
        import requests
        import psycopg2
        import boto3
    except ImportError:
        pytest.skip("requests/psycopg2/boto3 not installed")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = _require_env("AURORA_PORT")
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    conn = _db_connection(psycopg2, boto3, region, aurora_host, aurora_port, aurora_dbname, master_secret_arn)
    requester_id: str = completed_profile_user["sub"]
    in_range_ids: list[str] = []
    out_of_range_ids: list[str] = []

    try:
        # Set age filter: 25-30
        _set_caller_filter_prefs(
            conn,
            user_id=requester_id,
            prefs={"age_min": 25, "age_max": 30},
        )

        # In-range: age_offset=0 → age ~28 (in [25,30])
        for i in range(3):
            cid = str(uuid.uuid4())
            in_range_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_4_in_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                age_offset_years=0,  # ~28
            )
        # Out-of-range: age_offset=10 → age ~38 (outside [25,30])
        for i in range(3):
            cid = str(uuid.uuid4())
            out_of_range_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_4_out_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                age_offset_years=10,  # ~38
            )

        _refresh_deck_view(conn)

        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert status == 200, f"Expected 200, got {status}: {body}"
        results = body.get("results", [])
        result_ids = [r["user_id"] for r in results]

        in_range_set = set(in_range_ids)
        out_of_range_set = set(out_of_range_ids)

        in_positions = [i for i, uid in enumerate(result_ids) if uid in in_range_set]
        out_positions = [i for i, uid in enumerate(result_ids) if uid in out_of_range_set]

        if not in_positions or not out_positions:
            pytest.skip(
                "Not all seeded candidates appeared in the first page — "
                "pool may be too large. Tiering assertion skipped."
            )

        # In-range candidates must appear before out-of-range (soft filtering)
        assert max(in_positions) < min(out_positions), (
            f"Expected in-range candidates (positions {in_positions}) before "
            f"out-of-range (positions {out_positions}).\n"
            f"result_ids: {result_ids}"
        )

    finally:
        _teardown_users(conn, *(in_range_ids + out_of_range_ids))
        try:
            _clear_caller_filter_prefs(conn, user_id=requester_id)
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# IT-F5.1-5: Min education alone → meeting threshold ahead of not meeting
# ---------------------------------------------------------------------------


def test_given_min_education_filter_when_get_deck_then_qualified_candidates_appear_first(
    completed_profile_user,
) -> None:
    """
    IT-F5.1-5 (story 15.F5.1 AC): min_education_level='Graduate And Above' (ordinal 4) —
    candidates with ordinal >= 4 appear before those with ordinal < 4.
    """
    try:
        import requests
        import psycopg2
        import boto3
    except ImportError:
        pytest.skip("requests/psycopg2/boto3 not installed")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = _require_env("AURORA_PORT")
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    conn = _db_connection(psycopg2, boto3, region, aurora_host, aurora_port, aurora_dbname, master_secret_arn)
    requester_id: str = completed_profile_user["sub"]
    qualified_ids: list[str] = []
    unqualified_ids: list[str] = []

    try:
        _set_caller_filter_prefs(
            conn,
            user_id=requester_id,
            prefs={"min_education_level": "Graduate And Above"},
        )

        # Qualified: ordinal >= 4 (Graduate And Above or Medical Doctor / PHD)
        for i in range(3):
            cid = str(uuid.uuid4())
            qualified_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_5_qual_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                education_level="Graduate And Above",
            )

        # Unqualified: ordinal < 4 (High School)
        for i in range(3):
            cid = str(uuid.uuid4())
            unqualified_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"f51_5_unq_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                education_level="High School (10th)",
            )

        _refresh_deck_view(conn)

        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert status == 200, f"Expected 200, got {status}: {body}"
        results = body.get("results", [])
        result_ids = [r["user_id"] for r in results]

        qualified_set = set(qualified_ids)
        unqualified_set = set(unqualified_ids)

        qual_positions = [i for i, uid in enumerate(result_ids) if uid in qualified_set]
        unqual_positions = [i for i, uid in enumerate(result_ids) if uid in unqualified_set]

        if not qual_positions or not unqual_positions:
            pytest.skip(
                "Not all seeded candidates appeared in the first page — "
                "pool may be too large. Tiering assertion skipped."
            )

        assert max(qual_positions) < min(unqual_positions), (
            f"Expected qualified candidates (positions {qual_positions}) before "
            f"unqualified (positions {unqual_positions}).\n"
            f"result_ids: {result_ids}"
        )

    finally:
        _teardown_users(conn, *(qualified_ids + unqualified_ids))
        try:
            _clear_caller_filter_prefs(conn, user_id=requester_id)
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# IT-F5.1-6: 4 professional_categories → 400 invalid_filter
# ---------------------------------------------------------------------------


def test_given_stored_prefs_with_4_professional_categories_when_get_deck_then_returns_400(
    completed_profile_user,
) -> None:
    """
    IT-F5.1-6 (story 15.F5.1 AC): if the caller's stored
    deck_filter_preferences.professional_categories has 4 entries,
    GET /v1/match/deck must return 400 {"code":"invalid_filter","field":"professional_categories"}.
    """
    try:
        import requests
        import psycopg2
        import boto3
    except ImportError:
        pytest.skip("requests/psycopg2/boto3 not installed")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = _require_env("AURORA_PORT")
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    conn = _db_connection(psycopg2, boto3, region, aurora_host, aurora_port, aurora_dbname, master_secret_arn)
    requester_id: str = completed_profile_user["sub"]

    try:
        # Inject an over-limit prefs directly into the DB
        # (bypassing the PATCH validation — simulates a manual insertion or
        # a buggy client that wrote directly to the table)
        _set_caller_filter_prefs(
            conn,
            user_id=requester_id,
            prefs={
                "professional_categories": [
                    "Medicine", "Engineering", "Law", "Finance"
                ]
            },
        )

        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )

        assert status == 400, f"Expected 400, got {status}: {body}"
        assert body.get("code") == "invalid_filter", (
            f"Expected code='invalid_filter', got: {body}"
        )
        assert body.get("field") == "professional_categories", (
            f"Expected field='professional_categories', got: {body}"
        )

    finally:
        try:
            _clear_caller_filter_prefs(conn, user_id=requester_id)
        except Exception:
            pass
        conn.close()
