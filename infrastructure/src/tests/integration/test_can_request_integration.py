"""
Integration tests for story 15.F4.3 — GET /v1/users/{userId}/can-request.

Acceptance criteria covered:
  IT-F4.3-1  Block exists (either direction) → {can_request: false, reason: 'blocked'}.
  IT-F4.3-2  Recipient has inbound profession filter, caller not in list
             → {can_request: false, reason: 'criteria_not_met'}.
  IT-F4.3-3  Friendship exists → {can_request: false, reason: 'already_friends'}.
  IT-F4.3-4  Pending friend_requests row (either direction)
             → {can_request: false, reason: 'request_pending'}.
  IT-F4.3-5  None of the above match → {can_request: true}.
  IT-F4.3-6  Ladder ordering: user who is BOTH blocked AND fails criteria
             sees 'blocked', not 'criteria_not_met'.

These tests require a deployed dev HTTP API + CloudFront stack and AWS credentials.

Required env vars (all set by terraform apply .env.test output):
  COGNITO_USER_POOL_ID
  COGNITO_INTEGRATION_TEST_CLIENT_ID
  AWS_REGION
  DISTRIBUTION_DOMAIN_NAME
  EDGE_SECRET
  DB_SECRET_NAME  (or direct AURORA_HOST / SUPABASE_HOST access)

Run against live dev:
    KNOTIFY_RUN_INTEGRATION=1 pytest \\
        infrastructure/src/tests/integration/test_can_request_integration.py -v

Skip when env not configured (default):
    pytest -m "not integration"

NOTE: All tests are skip-gated on KNOTIFY_RUN_INTEGRATION=1 and required env vars
so the CI unit-only run is not affected.
"""

from __future__ import annotations

import os
import uuid

import pytest

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — live dev environment not configured."
        )
    return value


def _skip_unless_integration() -> None:
    if not os.environ.get("KNOTIFY_RUN_INTEGRATION"):
        pytest.skip("KNOTIFY_RUN_INTEGRATION not set — skipping live integration test.")


def _api_url(domain: str, path: str) -> str:
    return f"https://{domain}{path}"


def _authed_headers(access_token: str, edge_secret: str) -> dict:
    return {
        "Authorization": f"Bearer {access_token}",
        "x-knotify-edge-secret": edge_secret,
        "Content-Type": "application/json",
    }


def _canonical_pair(id_a: str, id_b: str) -> tuple[str, str]:
    return (min(id_a, id_b), max(id_a, id_b))


def _mint_completed_user(
    cognito_client,
    distribution_domain: str,
    edge_secret: str,
    integration_client_id: str,
    user_pool_id: str,
    sex: str,
    http_requests,
    profession: str = "Software Engineering",
) -> dict:
    """
    Create a Cognito user, complete their profile (including professional_category),
    return access credentials.

    Returns: {"sub": ..., "email": ..., "password": ..., "access_token": ...}
    """
    run_id = str(uuid.uuid4())
    email = f"knotify-test+{run_id}@example.com"
    password = f"Kn0tify!Test#{run_id[:8]}"
    username = f"test_{uuid.uuid4().hex[:12]}"

    signup_resp = cognito_client.sign_up(
        ClientId=integration_client_id,
        Username=email,
        Password=password,
    )
    sub = signup_resp["UserSub"]
    cognito_client.admin_confirm_sign_up(UserPoolId=user_pool_id, Username=email)

    auth_resp = cognito_client.admin_initiate_auth(
        UserPoolId=user_pool_id,
        ClientId=integration_client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": email, "PASSWORD": password},
    )
    initial_token = auth_resp["AuthenticationResult"]["AccessToken"]

    patch_resp = http_requests.patch(
        f"https://{distribution_domain}/v1/profile/me",
        json={
            "first_name": "Test",
            "last_name": "User",
            "sex": sex,
            "birthday": "2000-01-01",
            "username": username,
            "religion": "Other",
            "professional_category": profession,
        },
        headers={
            "Authorization": f"Bearer {initial_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
    )
    assert patch_resp.status_code == 200, (
        f"Profile PATCH failed for {sex}: HTTP {patch_resp.status_code} {patch_resp.text!r}"
    )

    # Re-auth to get a token with updated custom claims.
    auth_resp2 = cognito_client.admin_initiate_auth(
        UserPoolId=user_pool_id,
        ClientId=integration_client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": email, "PASSWORD": password},
    )
    access_token = auth_resp2["AuthenticationResult"]["AccessToken"]

    return {
        "sub": sub,
        "email": email,
        "password": password,
        "access_token": access_token,
    }


def _teardown_user(cognito_client, user_pool_id: str, email: str, sub: str, db_conn) -> None:
    """Remove a test user from Cognito and the DB; errors are suppressed."""
    import sys
    try:
        cognito_client.admin_delete_user(UserPoolId=user_pool_id, Username=email)
    except Exception as exc:
        print(f"WARN: teardown admin_delete_user({email!r}) failed: {exc}", file=sys.stderr)
    try:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = %s::uuid", (sub,))
    except Exception as exc:
        print(f"WARN: teardown DB DELETE({sub!r}) failed: {exc}", file=sys.stderr)


def _seed_block(db_conn, blocker_id: str, blocked_id: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO blocks (blocker_id, blocked_id, created_at) "
            "VALUES (%s::uuid, %s::uuid, NOW()) ON CONFLICT DO NOTHING",
            (blocker_id, blocked_id),
        )


def _delete_block(db_conn, blocker_id: str, blocked_id: str) -> None:
    try:
        with db_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM blocks WHERE blocker_id = %s::uuid AND blocked_id = %s::uuid",
                (blocker_id, blocked_id),
            )
    except Exception:
        pass


def _seed_friendship(db_conn, id_a: str, id_b: str) -> None:
    user_a, user_b = _canonical_pair(id_a, id_b)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO friendships (user_a, user_b, created_at) "
            "VALUES (%s::uuid, %s::uuid, NOW()) ON CONFLICT DO NOTHING",
            (user_a, user_b),
        )


def _delete_friendship(db_conn, id_a: str, id_b: str) -> None:
    try:
        user_a, user_b = _canonical_pair(id_a, id_b)
        with db_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM friendships WHERE user_a = %s::uuid AND user_b = %s::uuid",
                (user_a, user_b),
            )
    except Exception:
        pass


def _seed_pending_request(db_conn, from_id: str, to_id: str) -> None:
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO friend_requests (from_user_id, to_user_id, status, created_at) "
            "VALUES (%s::uuid, %s::uuid, 'pending', NOW()) ON CONFLICT DO NOTHING",
            (from_id, to_id),
        )


def _delete_friend_requests(db_conn, id_a: str, id_b: str) -> None:
    try:
        with db_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM friend_requests WHERE "
                "(from_user_id = %s::uuid AND to_user_id = %s::uuid) OR "
                "(from_user_id = %s::uuid AND to_user_id = %s::uuid)",
                (id_a, id_b, id_b, id_a),
            )
    except Exception:
        pass


def _set_inbound_profession_filter(
    db_conn,
    user_id: str,
    enabled: bool,
    values: list[str],
) -> None:
    """Update a user's inbound profession filter settings directly in the DB."""
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE users "
            "SET inbound_profession_filter_enabled = %s, "
            "    inbound_profession_filter_values  = %s "
            "WHERE user_id = %s::uuid",
            (enabled, values, user_id),
        )


def _clear_inbound_profession_filter(db_conn, user_id: str) -> None:
    try:
        _set_inbound_profession_filter(db_conn, user_id, False, [])
    except Exception:
        pass


# ---------------------------------------------------------------------------
# IT-F4.3-1: Block exists → {can_request: false, reason: 'blocked'}
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_3_1_block_exists_returns_blocked(completed_profile_user):
    """
    IT-F4.3-1 (story 15.F4.3 AC):
      1. A=Male (fixture) exists.
      2. B=Female is minted.
      3. Seed a block: A blocks B (or B blocks A — both directions covered by is_blocked).
      4. A calls GET /v1/users/{B}/can-request.
      5. Assert: {can_request: false, reason: 'blocked'}.
    """
    _skip_unless_integration()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed — live AWS environment required")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    region = _require_env("AWS_REGION")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")

    user_a = completed_profile_user
    a_id = user_a["sub"]
    db_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client, distribution_domain, edge_secret,
            integration_client_id, user_pool_id, "Female", http_requests,
        )
        b_id = user_b["sub"]

        # Seed a block: A blocks B
        _seed_block(db_conn, a_id, b_id)

        resp = http_requests.get(
            _api_url(distribution_domain, f"/v1/users/{b_id}/can-request"),
            headers=_authed_headers(user_a["access_token"], edge_secret),
        )

        assert resp.status_code == 200, (
            f"IT-F4.3-1: Expected 200, got {resp.status_code}: {resp.text!r}"
        )
        body = resp.json()
        assert body == {"can_request": False, "reason": "blocked"}, (
            f"IT-F4.3-1: Expected blocked reason; got {body!r}"
        )

    finally:
        if user_b:
            _delete_block(db_conn, a_id, user_b["sub"])
            _delete_friendship(db_conn, a_id, user_b["sub"])
            _teardown_user(cognito_client, user_pool_id, user_b["email"], user_b["sub"], db_conn)


# ---------------------------------------------------------------------------
# IT-F4.3-2: Inbound profession filter fails → criteria_not_met
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_3_2_criteria_not_met(completed_profile_user):
    """
    IT-F4.3-2 (story 15.F4.3 AC):
      1. A=Male caller exists.
      2. B=Female is minted with profession "Software Engineering".
      3. Set B's inbound filter: enabled=True, values=["Doctor"].
      4. A calls GET /v1/users/{B}/can-request.
      5. Assert: {can_request: false, reason: 'criteria_not_met'}.
    """
    _skip_unless_integration()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed — live AWS environment required")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    region = _require_env("AWS_REGION")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")

    user_a = completed_profile_user
    a_id = user_a["sub"]
    db_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        # A is minted with profession "Software Engineering" (default in fixture).
        # B will only accept requests from "Doctor" professions.
        user_b = _mint_completed_user(
            cognito_client, distribution_domain, edge_secret,
            integration_client_id, user_pool_id, "Female", http_requests,
        )
        b_id = user_b["sub"]

        # Set B's inbound filter to only allow Doctors
        _set_inbound_profession_filter(db_conn, b_id, True, ["Doctor"])

        resp = http_requests.get(
            _api_url(distribution_domain, f"/v1/users/{b_id}/can-request"),
            headers=_authed_headers(user_a["access_token"], edge_secret),
        )

        assert resp.status_code == 200, (
            f"IT-F4.3-2: Expected 200, got {resp.status_code}: {resp.text!r}"
        )
        body = resp.json()
        assert body == {"can_request": False, "reason": "criteria_not_met"}, (
            f"IT-F4.3-2: Expected criteria_not_met; got {body!r}"
        )

    finally:
        if user_b:
            _clear_inbound_profession_filter(db_conn, user_b["sub"])
            _delete_friendship(db_conn, a_id, user_b["sub"])
            _teardown_user(cognito_client, user_pool_id, user_b["email"], user_b["sub"], db_conn)


# ---------------------------------------------------------------------------
# IT-F4.3-3: Friendship exists → already_friends
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_3_3_already_friends(completed_profile_user):
    """
    IT-F4.3-3 (story 15.F4.3 AC):
      1. A=Male caller exists.
      2. B=Female is minted.
      3. Seed a friendship between A and B.
      4. A calls GET /v1/users/{B}/can-request.
      5. Assert: {can_request: false, reason: 'already_friends'}.
    """
    _skip_unless_integration()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed — live AWS environment required")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    region = _require_env("AWS_REGION")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")

    user_a = completed_profile_user
    a_id = user_a["sub"]
    db_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client, distribution_domain, edge_secret,
            integration_client_id, user_pool_id, "Female", http_requests,
        )
        b_id = user_b["sub"]

        _seed_friendship(db_conn, a_id, b_id)

        resp = http_requests.get(
            _api_url(distribution_domain, f"/v1/users/{b_id}/can-request"),
            headers=_authed_headers(user_a["access_token"], edge_secret),
        )

        assert resp.status_code == 200, (
            f"IT-F4.3-3: Expected 200, got {resp.status_code}: {resp.text!r}"
        )
        body = resp.json()
        assert body == {"can_request": False, "reason": "already_friends"}, (
            f"IT-F4.3-3: Expected already_friends; got {body!r}"
        )

    finally:
        if user_b:
            _delete_friendship(db_conn, a_id, user_b["sub"])
            _teardown_user(cognito_client, user_pool_id, user_b["email"], user_b["sub"], db_conn)


# ---------------------------------------------------------------------------
# IT-F4.3-4: Pending request (either direction) → request_pending
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_3_4_request_pending(completed_profile_user):
    """
    IT-F4.3-4 (story 15.F4.3 AC):
      1. A=Male caller exists.
      2. B=Female is minted.
      3. Seed a pending friend_requests row: A → B.
      4. A calls GET /v1/users/{B}/can-request.
      5. Assert: {can_request: false, reason: 'request_pending'}.

    Sub-test for the incoming direction is covered by the same DB query
    (both directions covered in a single SELECT with OR) — no separate
    Lambda invocation is needed; the unit tests cover the other direction.
    """
    _skip_unless_integration()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed — live AWS environment required")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    region = _require_env("AWS_REGION")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")

    user_a = completed_profile_user
    a_id = user_a["sub"]
    db_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client, distribution_domain, edge_secret,
            integration_client_id, user_pool_id, "Female", http_requests,
        )
        b_id = user_b["sub"]

        _seed_pending_request(db_conn, a_id, b_id)

        resp = http_requests.get(
            _api_url(distribution_domain, f"/v1/users/{b_id}/can-request"),
            headers=_authed_headers(user_a["access_token"], edge_secret),
        )

        assert resp.status_code == 200, (
            f"IT-F4.3-4: Expected 200, got {resp.status_code}: {resp.text!r}"
        )
        body = resp.json()
        assert body == {"can_request": False, "reason": "request_pending"}, (
            f"IT-F4.3-4: Expected request_pending; got {body!r}"
        )

    finally:
        if user_b:
            _delete_friend_requests(db_conn, a_id, user_b["sub"])
            _teardown_user(cognito_client, user_pool_id, user_b["email"], user_b["sub"], db_conn)


# ---------------------------------------------------------------------------
# IT-F4.3-5: Happy path → can_request: true
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_3_5_can_request_true(completed_profile_user):
    """
    IT-F4.3-5 (story 15.F4.3 AC):
      1. A=Male caller exists.
      2. B=Female is minted, no filter, no block, no friendship, no pending request.
      3. A calls GET /v1/users/{B}/can-request.
      4. Assert: {can_request: true}.
    """
    _skip_unless_integration()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed — live AWS environment required")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    region = _require_env("AWS_REGION")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")

    user_a = completed_profile_user
    a_id = user_a["sub"]
    db_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client, distribution_domain, edge_secret,
            integration_client_id, user_pool_id, "Female", http_requests,
        )
        b_id = user_b["sub"]

        resp = http_requests.get(
            _api_url(distribution_domain, f"/v1/users/{b_id}/can-request"),
            headers=_authed_headers(user_a["access_token"], edge_secret),
        )

        assert resp.status_code == 200, (
            f"IT-F4.3-5: Expected 200, got {resp.status_code}: {resp.text!r}"
        )
        body = resp.json()
        assert body == {"can_request": True}, (
            f"IT-F4.3-5: Expected {{can_request: true}}; got {body!r}"
        )

    finally:
        if user_b:
            _teardown_user(cognito_client, user_pool_id, user_b["email"], user_b["sub"], db_conn)


# ---------------------------------------------------------------------------
# IT-F4.3-6: Ladder ordering — blocked AND criteria_not_met → sees 'blocked'
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_3_6_blocked_wins_over_criteria_not_met(completed_profile_user):
    """
    IT-F4.3-6 (story 15.F4.3 AC — ladder ordering):
      A is BOTH blocked by B AND fails B's inbound profession filter.
      The response must be 'blocked', not 'criteria_not_met'.
    """
    _skip_unless_integration()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed — live AWS environment required")

    distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    region = _require_env("AWS_REGION")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")

    user_a = completed_profile_user
    a_id = user_a["sub"]
    db_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client, distribution_domain, edge_secret,
            integration_client_id, user_pool_id, "Female", http_requests,
        )
        b_id = user_b["sub"]

        # Both conditions: block + profession filter mismatch
        _seed_block(db_conn, b_id, a_id)                                 # B blocks A
        _set_inbound_profession_filter(db_conn, b_id, True, ["Doctor"])  # B only accepts Doctors

        resp = http_requests.get(
            _api_url(distribution_domain, f"/v1/users/{b_id}/can-request"),
            headers=_authed_headers(user_a["access_token"], edge_secret),
        )

        assert resp.status_code == 200, (
            f"IT-F4.3-6: Expected 200, got {resp.status_code}: {resp.text!r}"
        )
        body = resp.json()
        assert body.get("reason") == "blocked", (
            f"IT-F4.3-6: 'blocked' must win over 'criteria_not_met'; got {body!r}"
        )

    finally:
        if user_b:
            _delete_block(db_conn, user_b["sub"], a_id)
            _clear_inbound_profession_filter(db_conn, user_b["sub"])
            _teardown_user(cognito_client, user_pool_id, user_b["email"], user_b["sub"], db_conn)
