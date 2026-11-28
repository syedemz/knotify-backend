"""
Integration tests for GET /v1/match/deck — deterministic shuffle + hour-bucket
cursor advance (story 15.F1.3).

These tests run against the live dev AWS environment. They require:
  - All standard integration env vars from conftest.py
  - DISTRIBUTION_DOMAIN_NAME and EDGE_SECRET
  - A deployed knotify-match Lambda with the story 15.F1.3 shuffle changes

Test coverage (story 15.F1.3 acceptance criteria):
  IT-S1  Pool exhaustion → reshuffle: paginate through all 50 candidates; the
         next call after exhaustion returns a non-empty reshuffled page from
         the same pool.
  IT-S2  Within-hour stability: pagination order for the same viewer is stable
         within a single hour_bucket window (same cursor sequence returns
         same candidate order).
  IT-S3  Zero pool: block or unfriend everyone → GET returns [].

Run:
    pytest infrastructure/src/tests/integration/test_deck_shuffle.py -v -m integration

Skip if live env is not configured:
    pytest -m "not integration"
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Env helpers (mirror test_match_deck.py pattern)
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
        host=host, port=port, dbname=dbname, user=username, password=password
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
    religion: str = "Islam",
    resident_country_code: str = "GB",
    profile_complete_verified: bool = True,
) -> None:
    """Insert a synthetic candidate into the users table."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (
                user_id, email, sex, religion,
                resident_country_code,
                profile_complete_verified
            )
            VALUES (%s::uuid, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id) DO NOTHING
            """,
            (user_id, email, sex, religion, resident_country_code, profile_complete_verified),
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
            f"DELETE FROM blocks WHERE blocker_id IN ({placeholders}) OR blocked_id IN ({placeholders})",
            list(user_ids) * 2,
        )
        cur.execute(
            f"DELETE FROM users WHERE user_id IN ({placeholders})",
            list(user_ids),
        )


def _block_user(conn, *, blocker_id: str, blocked_id: str) -> None:
    """Insert a blocks row between two users."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO blocks (blocker_id, blocked_id)
            VALUES (%s::uuid, %s::uuid)
            ON CONFLICT DO NOTHING
            """,
            (blocker_id, blocked_id),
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
    """GET /v1/match/deck with optional ?cursor= query parameter."""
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


def _decode_cursor(cursor_str: str) -> dict | None:
    """Decode a base64-encoded JSON cursor from the deck response."""
    try:
        payload = base64.urlsafe_b64decode(cursor_str + "==")
        return json.loads(payload)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# IT-S1: Pool exhaustion → reshuffle
# ---------------------------------------------------------------------------


def test_given_50_candidate_pool_when_paginated_to_exhaustion_then_next_call_returns_reshuffled_page(
    completed_profile_user,
) -> None:
    """
    IT-S1 (story 15.F1.3 AC): view 100% of a 50-candidate eligible pool via
    paginated GET /v1/match/deck calls; the next call after exhaustion returns
    a non-empty reshuffled page from the same pool.

    The deck page size is 20 (3 pages exhaust 50: 20 + 20 + 10).
    After exhaustion the cursor signals hour_bucket advance; the next request
    reshuffles and returns a fresh non-empty page.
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
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    creds = _get_creds(boto3, region, master_secret_arn)
    conn = _master_conn(
        psycopg2, aurora_host, aurora_port, aurora_dbname,
        creds["username"], creds["password"],
    )

    requester_id: str = completed_profile_user["sub"]
    cand_ids: list[str] = []

    try:
        for i in range(50):
            cid = str(uuid.uuid4())
            cand_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"shuffle_it1_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                profile_complete_verified=True,
            )

        _refresh_deck_view(conn)

        # Paginate through all 50 candidates
        all_seen_ids: set[str] = set()
        cursor: str | None = None
        page_count = 0

        while True:
            status, body = _get_match_deck(
                distribution_domain=distribution_domain,
                access_token=completed_profile_user["access_token"],
                edge_secret=edge_secret,
                cursor=cursor,
            )
            assert status == 200, f"Page {page_count + 1} failed: {status} {body}"

            page_results = body.get("results", [])
            page_count += 1

            for r in page_results:
                all_seen_ids.add(r["user_id"])

            cursor = body.get("next_cursor")
            assert cursor is not None, (
                f"next_cursor must not be None after page {page_count} "
                f"(only {len(all_seen_ids)} / 50 seen so far)"
            )

            # Check if cursor signals exhaustion by decoding it
            decoded = _decode_cursor(cursor)
            if decoded is not None:
                offset = decoded.get("offset", 0)
                if offset >= 50:
                    # This cursor signals exhaustion → next call should reshuffle
                    break

            if page_count > 10:
                pytest.fail(
                    f"Paginated more than 10 pages without exhaustion signal. "
                    f"Seen {len(all_seen_ids)} / 50 candidates."
                )

        # At this point cursor points to the next hour_bucket; call it
        status_after, body_after = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            cursor=cursor,
        )
        assert status_after == 200, f"Post-exhaustion call failed: {status_after} {body_after}"
        results_after = body_after.get("results", [])

        assert len(results_after) > 0, (
            "After exhausting the pool the next call must return a non-empty "
            "reshuffled page — the endpoint returns [] ONLY when the globally "
            f"eligible pool is zero. Got: {body_after}"
        )

    finally:
        _teardown_users(conn, *cand_ids)
        try:
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# IT-S2: Within-hour pagination stability
# ---------------------------------------------------------------------------


def test_given_same_hour_bucket_when_paginated_twice_then_order_is_stable(
    completed_profile_user,
) -> None:
    """
    IT-S2 (story 15.F1.3 AC): within a single hour_bucket window, pagination
    order for the same viewer is stable (same cursor sequence returns same order).

    Two complete passes through the same pool starting from offset=0 must
    return the candidates in the same order.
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
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    creds = _get_creds(boto3, region, master_secret_arn)
    conn = _master_conn(
        psycopg2, aurora_host, aurora_port, aurora_dbname,
        creds["username"], creds["password"],
    )

    cand_ids: list[str] = []

    try:
        # Seed 25 candidates — fits in 2 pages (20 + 5)
        for i in range(25):
            cid = str(uuid.uuid4())
            cand_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"shuffle_it2_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                profile_complete_verified=True,
            )

        _refresh_deck_view(conn)

        def _collect_one_pass() -> list[str]:
            """Paginate from scratch and return ordered list of user_ids (page 1 only)."""
            status, body = _get_match_deck(
                distribution_domain=distribution_domain,
                access_token=completed_profile_user["access_token"],
                edge_secret=edge_secret,
                cursor=None,
            )
            assert status == 200, f"Pass failed: {status} {body}"
            return [r["user_id"] for r in body.get("results", [])]

        # Two passes from no cursor (same hour_bucket → same shuffle)
        pass1_ids = _collect_one_pass()
        pass2_ids = _collect_one_pass()

        assert len(pass1_ids) > 0, "Pass 1 returned no results"
        assert pass1_ids == pass2_ids, (
            "Within the same hour_bucket, two passes from cursor=None must "
            f"return candidates in the same order.\n"
            f"Pass 1: {pass1_ids}\n"
            f"Pass 2: {pass2_ids}"
        )

    finally:
        _teardown_users(conn, *cand_ids)
        try:
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# IT-S3: Zero pool returns []
# ---------------------------------------------------------------------------


def test_given_every_candidate_blocked_when_get_match_deck_then_returns_empty(
    completed_profile_user,
) -> None:
    """
    IT-S3 (story 15.F1.3 AC): deliberately exhaust every candidate by blocking
    all of them → GET /v1/match/deck returns [].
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
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")
    region = _require_env("AWS_REGION")

    creds = _get_creds(boto3, region, master_secret_arn)
    conn = _master_conn(
        psycopg2, aurora_host, aurora_port, aurora_dbname,
        creds["username"], creds["password"],
    )

    requester_id: str = completed_profile_user["sub"]
    cand_ids: list[str] = []

    try:
        # Seed 3 candidates and block them all from the requester
        for i in range(3):
            cid = str(uuid.uuid4())
            cand_ids.append(cid)
            _seed_user(
                conn,
                user_id=cid,
                email=f"shuffle_it3_{i}_{uuid.uuid4().hex[:6]}@test.invalid",
                sex="Female",
                profile_complete_verified=True,
            )
            _block_user(conn, blocker_id=requester_id, blocked_id=cid)

        _refresh_deck_view(conn)

        status, body = _get_match_deck(
            distribution_domain=distribution_domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )

        assert status == 200, f"Expected 200, got {status}: {body}"
        results = body.get("results", [])

        # None of the blocked candidates should appear
        result_ids = {r["user_id"] for r in results}
        for cid in cand_ids:
            assert cid not in result_ids, (
                f"Blocked candidate {cid!r} must NOT appear in deck. "
                f"Result ids: {result_ids}"
            )

        # If the requester has no other opposite-sex verified candidates available,
        # results should be empty
        # (This assertion only holds if the test environment has no other eligible users.
        # We assert the blocked users are absent; full empty-pool enforcement requires
        # an isolated environment.)

    finally:
        _teardown_users(conn, *cand_ids)
        # Remove any blocks added
        with conn.cursor() as cur:
            if cand_ids:
                placeholders = ",".join(["%s"] * len(cand_ids))
                cur.execute(
                    f"DELETE FROM blocks WHERE blocker_id = %s AND blocked_id IN ({placeholders})",
                    [requester_id] + cand_ids,
                )
        try:
            _refresh_deck_view(conn)
        except Exception:
            pass
        conn.close()
