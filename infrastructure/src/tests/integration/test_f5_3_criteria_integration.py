"""
Integration tests for story 15.F5.3 — POST /v1/friend-requests defense-in-depth
inbound-profession filter.

Acceptance criteria covered:
  IT-F5.3-1  Sender's profession IN recipient's inbound list → 201 (normal create).
  IT-F5.3-2  Sender's profession NOT in recipient's inbound list → 403 criteria_not_met.
  IT-F5.3-3  Recipient has inbound_profession_filter_enabled = FALSE → any profession
             passes (201), regardless of inbound_profession_filter_values.
  IT-F5.3-4  Recipient has enabled=TRUE but empty inbound_profession_filter_values
             → 403 criteria_not_met (all professions blocked — defensive edge case).

These tests require a deployed dev HTTP API + CloudFront stack and AWS credentials.

Required env vars (all set by terraform apply .env.test output):
  COGNITO_USER_POOL_ID
  COGNITO_INTEGRATION_TEST_CLIENT_ID
  AWS_REGION
  DISTRIBUTION_DOMAIN_NAME
  EDGE_SECRET

Run against live dev:
    KNOTIFY_RUN_INTEGRATION=1 pytest \\
        infrastructure/src/tests/integration/test_f5_3_criteria_integration.py -v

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

_DOCTOR_PROFESSION = "Medicine — Doctor (MBBS / MD / MS / DM)"
_ENGINEER_PROFESSION = "Engineering — Software / IT"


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
        pytest.skip(
            "Live integration tests skipped — set KNOTIFY_RUN_INTEGRATION=1 to run."
        )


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
    profession: str,
    http_requests,
) -> dict:
    """
    Create a Cognito user, complete their profile with the given profession,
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


def _teardown_user(
    cognito_client, user_pool_id: str, email: str, sub: str, aurora_conn
) -> None:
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


def _set_inbound_profession_filter(
    aurora_conn,
    user_id: str,
    enabled: bool,
    values: list,
) -> None:
    """
    Directly write inbound_profession_filter_enabled and
    inbound_profession_filter_values for a user (test setup helper).
    """
    with aurora_conn.cursor() as cur:
        cur.execute(
            "UPDATE users "
            "SET inbound_profession_filter_enabled = %s, "
            "    inbound_profession_filter_values  = %s "
            "WHERE user_id = %s::uuid",
            (enabled, values, user_id),
        )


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
# IT-F5.3-1: Sender's profession in recipient's inbound list → 201
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f5_3_1_sender_profession_in_list_returns_201(
    completed_profile_user,
):
    """
    IT-F5.3-1 (story 15.F5.3 AC):

      1. A=Male (fixture) exists.
      2. B=Female is minted with _DOCTOR_PROFESSION.
      3. B sets inbound filter: enabled=TRUE, values=[_DOCTOR_PROFESSION].
      4. A (doctor) POST /v1/friend-requests {toUserId: B} → 201.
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
    aurora_conn = user_a["_aurora_conn"]

    # Ensure A (the sender) has the doctor profession set
    with aurora_conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET professional_category = %s WHERE user_id = %s::uuid",
            (_DOCTOR_PROFESSION, a_id),
        )

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            profession=_DOCTOR_PROFESSION,
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # B sets inbound filter — only doctors allowed
        _set_inbound_profession_filter(
            aurora_conn, b_id, enabled=True, values=[_DOCTOR_PROFESSION]
        )

        # A (doctor) sends a friend-request to B
        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 201, (
            f"IT-F5.3-1: Expected 201 when profession matches; "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(
                cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn
            )


# ---------------------------------------------------------------------------
# IT-F5.3-2: Sender's profession NOT in recipient's inbound list → 403
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f5_3_2_sender_profession_not_in_list_returns_403(
    completed_profile_user,
):
    """
    IT-F5.3-2 (story 15.F5.3 AC):

      1. A=Male exists with _ENGINEER_PROFESSION.
      2. B=Female is minted with _DOCTOR_PROFESSION.
      3. B sets inbound filter: enabled=TRUE, values=[_DOCTOR_PROFESSION].
      4. A (engineer) POST /v1/friend-requests {toUserId: B}
         → 403 {"code": "criteria_not_met", "message": ""}.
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
    aurora_conn = user_a["_aurora_conn"]

    # Set A's profession to engineer
    with aurora_conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET professional_category = %s WHERE user_id = %s::uuid",
            (_ENGINEER_PROFESSION, a_id),
        )

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            profession=_DOCTOR_PROFESSION,
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # B sets inbound filter — only doctors allowed
        _set_inbound_profession_filter(
            aurora_conn, b_id, enabled=True, values=[_DOCTOR_PROFESSION]
        )

        # A (engineer) tries to send a friend-request to B
        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 403, (
            f"IT-F5.3-2: Expected 403 when profession not in list; "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )
        body = fr_resp.json()
        assert body.get("code") == "criteria_not_met", (
            f"IT-F5.3-2: Expected code='criteria_not_met'; got {body!r}"
        )
        assert body.get("message") == "", (
            f"IT-F5.3-2: Expected message='' (opaque); got {body!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(
                cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn
            )


# ---------------------------------------------------------------------------
# IT-F5.3-3: Recipient has filter disabled → any profession passes (201)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f5_3_3_filter_disabled_any_profession_passes(
    completed_profile_user,
):
    """
    IT-F5.3-3 (story 15.F5.3 AC):

      1. A=Male exists with _ENGINEER_PROFESSION.
      2. B=Female is minted.
      3. B sets inbound filter: enabled=FALSE (even with non-empty values).
      4. A (engineer) POST /v1/friend-requests {toUserId: B} → 201
         (filter is disabled so any profession passes).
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
    aurora_conn = user_a["_aurora_conn"]

    with aurora_conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET professional_category = %s WHERE user_id = %s::uuid",
            (_ENGINEER_PROFESSION, a_id),
        )

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            profession=_DOCTOR_PROFESSION,
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # B sets inbound filter — DISABLED (even though doctors-only is listed)
        _set_inbound_profession_filter(
            aurora_conn, b_id, enabled=False, values=[_DOCTOR_PROFESSION]
        )

        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 201, (
            f"IT-F5.3-3: Expected 201 when filter disabled; "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(
                cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn
            )


# ---------------------------------------------------------------------------
# IT-F5.3-4: Recipient has enabled=TRUE and empty values → 403 for any sender
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_it_f5_3_4_filter_enabled_empty_values_returns_403(
    completed_profile_user,
):
    """
    IT-F5.3-4 (story 15.F5.3 AC — defensive edge case):

      1. A=Male exists with _DOCTOR_PROFESSION.
      2. B=Female is minted.
      3. B sets inbound filter: enabled=TRUE, values=[] (empty — all blocked).
      4. A (doctor) POST /v1/friend-requests {toUserId: B}
         → 403 {"code": "criteria_not_met", "message": ""}
         because an empty allowlist blocks every profession.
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
    aurora_conn = user_a["_aurora_conn"]

    with aurora_conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET professional_category = %s WHERE user_id = %s::uuid",
            (_DOCTOR_PROFESSION, a_id),
        )

    cognito_client = boto3.client("cognito-idp", region_name=region)
    user_b = None

    try:
        user_b = _mint_completed_user(
            cognito_client,
            distribution_domain,
            edge_secret,
            integration_client_id,
            user_pool_id,
            sex="Female",
            profession=_DOCTOR_PROFESSION,
            http_requests=http_requests,
        )
        b_id = user_b["sub"]

        # B sets inbound filter: enabled but no values (all professions blocked)
        _set_inbound_profession_filter(aurora_conn, b_id, enabled=True, values=[])

        headers_a = _authed_headers(user_a["access_token"], edge_secret)
        fr_resp = http_requests.post(
            _api_url(distribution_domain, "/v1/friend-requests"),
            json={"toUserId": b_id},
            headers=headers_a,
        )

        assert fr_resp.status_code == 403, (
            f"IT-F5.3-4: Expected 403 when filter enabled but values list is empty; "
            f"got {fr_resp.status_code}: {fr_resp.text!r}"
        )
        body = fr_resp.json()
        assert body.get("code") == "criteria_not_met", (
            f"IT-F5.3-4: Expected code='criteria_not_met'; got {body!r}"
        )

    finally:
        if user_b:
            b_id = user_b["sub"]
            _delete_friend_requests(aurora_conn, a_id, b_id)
            _teardown_user(
                cognito_client, user_pool_id, user_b["email"], b_id, aurora_conn
            )
