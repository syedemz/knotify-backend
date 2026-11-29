"""
Integration tests for story 15.F4.2 — POST /v1/friend-requests block gate.

Acceptance criteria covered:
  IT-F4.2-1  Recipient blocks sender → sender's POST returns 403 code='blocked'.
  IT-F4.2-2  Sender blocks recipient → POST returns 403 code='blocked'.
  IT-F4.2-3  Non-blocked sender → POST returns 201 (normal happy path).

The error body is deliberately opaque: {"code": "blocked", "message": ""}.
No identity information about which direction caused the block is exposed.

These tests require:
  - A deployed dev HTTP API + CloudFront stack (phase 5)
  - The friends Lambda deployed with story 15.F4.2 code changes
  - The blocks Lambda deployed (story 6.4)
  - AWS credentials with Cognito and SecretsManager access
  - The .env.test file written by terraform apply

Required env vars:
  COGNITO_USER_POOL_ID
  COGNITO_INTEGRATION_TEST_CLIENT_ID
  AURORA_HOST, AURORA_PORT, AURORA_DBNAME
  AWS_REGION
  DISTRIBUTION_DOMAIN_NAME
  EDGE_SECRET

Run:
    pytest infrastructure/src/tests/integration/test_f4_2_block_gate_integration.py -v -m integration

Skip without live AWS access:
    pytest -m "not integration"

NOTE (drift advisory):
  These tests are authored with skip guards on all required env vars.
  They will be skipped when the dev environment is not configured.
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
) -> dict:
    """
    Create a Cognito user, complete their profile, return access credentials.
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


def _teardown_user(cognito_client, user_pool_id: str, email: str, sub: str, aurora_conn) -> None:
    """Remove a test user from Cognito and Aurora; errors are suppressed."""
    import sys
    try:
        cognito_client.admin_delete_user(UserPoolId=user_pool_id, Username=email)
    except Exception as exc:
        print(f"WARN: teardown admin_delete_user({email!r}) failed: {exc}", file=sys.stderr)
    try:
        with aurora_conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = %s::uuid", (sub,))
    except Exception as exc:
        print(f"WARN: teardown Aurora DELETE({sub!r}) failed: {exc}", file=sys.stderr)


def _seed_friendship(aurora_conn, id_a: str, id_b: str) -> None:
    """Insert a friendships row (canonical ordering)."""
    user_a, user_b = _canonical_pair(id_a, id_b)
    with aurora_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO friendships (user_a, user_b, created_at) "
            "VALUES (%s::uuid, %s::uuid, NOW()) "
            "ON CONFLICT (user_a, user_b) DO NOTHING",
            (user_a, user_b),
        )


def _delete_friendship(aurora_conn, id_a: str, id_b: str) -> None:
    """Delete a friendships row (teardown helper, errors suppressed)."""
    try:
        user_a, user_b = _canonical_pair(id_a, id_b)
        with aurora_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM friendships WHERE user_a = %s::uuid AND user_b = %s::uuid",
                (user_a, user_b),
            )
    except Exception:
        pass


def _delete_blocks(aurora_conn, id_a: str, id_b: str) -> None:
    """Delete any blocks rows between the pair (teardown helper)."""
    try:
        with aurora_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM blocks WHERE "
                "(blocker_id = %s::uuid AND blocked_id = %s::uuid) "
                "OR (blocker_id = %s::uuid AND blocked_id = %s::uuid)",
                (id_a, id_b, id_b, id_a),
            )
    except Exception:
        pass


def _delete_friend_requests(aurora_conn, id_a: str, id_b: str) -> None:
    """Delete friend_request rows in both directions (teardown helper)."""
    try:
        with aurora_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM friend_requests WHERE "
                "(from_user_id = %s::uuid AND to_user_id = %s::uuid) OR "
                "(from_user_id = %s::uuid AND to_user_id = %s::uuid)",
                (id_a, id_b, id_b, id_a),
            )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# IT-F4.2-1: Recipient blocks sender → sender's POST returns 403 code='blocked'
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_2_1_recipient_blocks_sender_post_friend_request_returns_403(
    completed_profile_user,
):
    """
    IT-F4.2-1 (story 15.F4.2 AC):

      1. A=Male (fixture) exists.
      2. B=Female is minted.
      3. Seed a friendship between A and B (required for the blocks Lambda to accept).
      4. B blocks A via POST /v1/blocks (recipient blocks sender).
      5. A attempts POST /v1/friend-requests {toUserId: B}.
      6. Assert: HTTP 403 {"code": "blocked", "message": ""}.
    """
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
    aurora_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # Seed friendship so B can block A (blocks Lambda requires existing friendship)
        _seed_friendship(aurora_conn, a_id, b_id)

        # B blocks A (recipient blocks sender)
        headers_b = _authed_headers(user_b["access_token"], edge_secret)
        block_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/blocks"),
            json={"userId": a_id},
            headers=headers_b,
        )
        assert block_resp.status_code == 200, (
            f"POST /v1/blocks (B blocks A) returned HTTP {block_resp.status_code}: "
            f"{block_resp.text!r}"
        )

        # A tries to send a friend-request to B — must be rejected with 403
        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 403, (
            f"IT-F4.2-1: Expected HTTP 403 when recipient blocks sender; "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )
        body = fr_resp.json()
        assert body.get("code") == "blocked", (
            f"IT-F4.2-1: Expected body.code == 'blocked'; got {body!r}"
        )
        assert body.get("message") == "", (
            f"IT-F4.2-1: Expected body.message == '' (opaque); got {body!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_blocks(aurora_conn, a_id, b_id)
            _delete_friendship(aurora_conn, a_id, b_id)
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn)


# ---------------------------------------------------------------------------
# IT-F4.2-2: Sender blocks recipient → POST returns 403 code='blocked'
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_2_2_sender_blocks_recipient_post_friend_request_returns_403(
    completed_profile_user,
):
    """
    IT-F4.2-2 (story 15.F4.2 AC):

      1. A=Male (fixture) exists.
      2. B=Female is minted.
      3. Seed a friendship between A and B.
      4. A blocks B via POST /v1/blocks (sender blocks recipient).
      5. A attempts POST /v1/friend-requests {toUserId: B}.
      6. Assert: HTTP 403 {"code": "blocked", "message": ""}.
    """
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
    aurora_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # Seed friendship so A can block B
        _seed_friendship(aurora_conn, a_id, b_id)

        # A blocks B (sender blocks recipient)
        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        block_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/blocks"),
            json={"userId": b_id},
            headers=headers_a,
        )
        assert block_resp.status_code == 200, (
            f"POST /v1/blocks (A blocks B) returned HTTP {block_resp.status_code}: "
            f"{block_resp.text!r}"
        )

        # A tries to send a friend-request to B — blocked in both directions
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 403, (
            f"IT-F4.2-2: Expected HTTP 403 when sender blocks recipient; "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )
        body = fr_resp.json()
        assert body.get("code") == "blocked", (
            f"IT-F4.2-2: Expected body.code == 'blocked'; got {body!r}"
        )
        assert body.get("message") == "", (
            f"IT-F4.2-2: Expected body.message == '' (opaque); got {body!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_blocks(aurora_conn, a_id, b_id)
            _delete_friendship(aurora_conn, a_id, b_id)
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn)


# ---------------------------------------------------------------------------
# IT-F4.2-3: Non-blocked sender → POST returns 201
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f4_2_3_non_blocked_sender_post_friend_request_returns_201(
    completed_profile_user,
):
    """
    IT-F4.2-3 (story 15.F4.2 AC — happy path, may already be covered by existing tests):

      1. A=Male (fixture) exists.
      2. B=Female is minted.
      3. No block in either direction.
      4. A POST /v1/friend-requests {toUserId: B} → 201 with new request row.
    """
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
    aurora_conn = user_a["_aurora_conn"]

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b: dict | None = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # No block seeded — A sends a friend-request to B
        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 201, (
            f"IT-F4.2-3: Expected HTTP 201 (non-blocked create); "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )
        body = fr_resp.json()
        # Verify the response body contains the new request's fields
        assert "request_id" in body or "from_user_id" in body, (
            f"IT-F4.2-3: Expected response body with request fields; got {body!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_blocks(aurora_conn, a_id, b_id)
            _delete_friendship(aurora_conn, a_id, b_id)
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn)
