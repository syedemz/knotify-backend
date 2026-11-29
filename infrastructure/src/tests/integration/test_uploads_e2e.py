"""
End-to-end integration test for story 15.F8.6 — full upload + profile-read
round-trip exercised against the live dev AWS stack.

Four sub-tests:

  E2E-F8.6-1  Male happy path
                Sign up a user with sex=male, complete sign-in, request a
                presigned URL via POST /v1/profile/selfie, PUT a small JPEG,
                PATCH /v1/profile/me with the returned selfie_key, GET
                /v1/profile/me and verify the stored selfie_key matches
                exactly.  Also verify the object exists at
                <sha256(user_id)>/Selfie/<uuid>.jpg in the male bucket.

  E2E-F8.6-2  Female happy path
                Analogous to E2E-F8.6-1, but sex=female and the object must
                exist in the female bucket.

  E2E-F8.6-3  Cross-user attack
                User 2 (any sex) attempts to PATCH /v1/profile/me with
                User 1's selfie_key → 403 { code: 'invalid_key_ownership' }.

  E2E-F8.6-4  File-size enforcement
                A 20 MB PUT via a valid presigned URL is rejected by S3's
                Content-Length-Range policy with HTTP 400 or 403.

Prerequisites (operators only — CI does NOT run this by default):
  - Phase-15 infra fully deployed in the dev environment (S3 buckets, uploads
    Lambda, profile Lambda, CloudFront distribution, Cognito user pool).
  - AWS credentials with permissions to:
      cognito-idp: sign_up, admin_confirm_sign_up, admin_initiate_auth,
                   admin_delete_user
      s3: HeadObject, DeleteObject on both male and female photo buckets
      secretsmanager: GetSecretValue (Aurora master secret)

Required environment variables (all skip-gated — missing vars skip tests):
  KNOTIFY_RUN_INTEGRATION            — must be "1" to run; any other value
                                        or absence causes all tests to skip
  COGNITO_USER_POOL_ID               — e.g. eu-central-1_abc123
  COGNITO_INTEGRATION_TEST_CLIENT_ID — the dev-only client
  DISTRIBUTION_DOMAIN_NAME           — CloudFront FQDN (from .env.test)
  EDGE_SECRET                        — x-knotify-edge-secret header value
  MALE_BUCKET_NAME                   — male photo bucket name (TF output)
  FEMALE_BUCKET_NAME                 — female photo bucket name (TF output)
  AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN
  AWS_REGION

Run:
    KNOTIFY_RUN_INTEGRATION=1 \\
    pytest infrastructure/src/tests/integration/test_uploads_e2e.py -v -m integration -s

Skip without live AWS:
    pytest -m "not integration"
"""

from __future__ import annotations

import hashlib
import os

import pytest

from .conftest import build_profile_completion_payload

# ---------------------------------------------------------------------------
# Pytest marker
# ---------------------------------------------------------------------------

pytestmark = pytest.mark.integration

# ---------------------------------------------------------------------------
# Module-level KNOTIFY_RUN_INTEGRATION gate
#
# All four sub-tests are skipped unless the operator explicitly sets this flag
# to "1".  This prevents accidental live-AWS execution during regular CI runs.
# ---------------------------------------------------------------------------

_KNOTIFY_RUN_INTEGRATION = os.environ.get("KNOTIFY_RUN_INTEGRATION", "")


def _check_run_gate() -> None:
    """Skip unless KNOTIFY_RUN_INTEGRATION=1 is set."""
    if _KNOTIFY_RUN_INTEGRATION != "1":
        pytest.skip(
            "Uploads E2E tests require KNOTIFY_RUN_INTEGRATION=1 and all "
            "required env vars to be set against a live dev environment."
        )


def _require_env(name: str) -> str:
    """Return env var value; pytest.skip (not raise) if absent."""
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured. "
            "Set all required env vars to run uploads E2E tests."
        )
    return value


# ---------------------------------------------------------------------------
# HTTP helpers (stateless; no shared fixtures needed)
# ---------------------------------------------------------------------------


def _api_url(domain: str, path: str) -> str:
    return f"https://{domain}{path}"


def _authed_headers(access_token: str, edge_secret: str) -> dict:
    return {
        "Authorization": f"Bearer {access_token}",
        "x-knotify-edge-secret": edge_secret,
        "Content-Type": "application/json",
    }


def _safe_json(resp) -> dict:
    try:
        return resp.json()
    except Exception:
        return {"raw": resp.text}


def _presign_selfie(*, domain: str, access_token: str, edge_secret: str):
    """POST /v1/profile/selfie; return (status_code, json_body)."""
    import requests
    resp = requests.post(
        _api_url(domain, "/v1/profile/selfie"),
        json={"contentType": "image/jpeg", "fileName": "selfie.jpg"},
        headers=_authed_headers(access_token, edge_secret),
        timeout=20,
    )
    return resp.status_code, _safe_json(resp)


def _upload_small_jpeg(presigned_url: str) -> int:
    """PUT a minimal JPEG to *presigned_url*; return HTTP status code."""
    import requests
    # Minimal valid JPEG header + enough padding to clear 1 byte
    small_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 100
    resp = requests.put(
        presigned_url,
        data=small_jpeg,
        headers={
            "Content-Type": "image/jpeg",
            "x-amz-server-side-encryption": "AES256",
        },
        timeout=30,
    )
    return resp.status_code


def _patch_profile(
    *, domain: str, access_token: str, edge_secret: str, body: dict
):
    """PATCH /v1/profile/me; return (status_code, json_body)."""
    import requests
    resp = requests.patch(
        _api_url(domain, "/v1/profile/me"),
        json=body,
        headers=_authed_headers(access_token, edge_secret),
        timeout=20,
    )
    return resp.status_code, _safe_json(resp)


def _get_profile(*, domain: str, access_token: str, edge_secret: str):
    """GET /v1/profile/me; return (status_code, json_body)."""
    import requests
    resp = requests.get(
        _api_url(domain, "/v1/profile/me"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-knotify-edge-secret": edge_secret,
        },
        timeout=20,
    )
    return resp.status_code, _safe_json(resp)


# ---------------------------------------------------------------------------
# User lifecycle helpers
# ---------------------------------------------------------------------------


def _create_and_complete_user(
    *,
    cognito_client,
    integration_client_id: str,
    user_pool_id: str,
    domain: str,
    edge_secret: str,
    region: str,
    sex: str,
) -> dict:
    """
    Sign up a fresh Cognito user, confirm, sign in, complete the profile
    (so profile_complete_verified=true), then re-authenticate to get a fresh
    token pair with custom:profile_complete='true'.

    Returns a dict with:
        sub           — Cognito user sub
        email         — the unique per-run email address
        password      — the generated password (needed for teardown re-auth)
        access_token  — fresh post-PATCH access token
    """
    import uuid as _uuid
    import requests as http_requests

    run_id = str(_uuid.uuid4())
    email = f"knotify-test+{run_id}@example.com"
    password = f"Kn0tify!Test#{run_id[:8]}"

    # Sign up
    signup_resp = cognito_client.sign_up(
        ClientId=integration_client_id,
        Username=email,
        Password=password,
    )
    user_sub = signup_resp["UserSub"]

    # Confirm
    cognito_client.admin_confirm_sign_up(
        UserPoolId=user_pool_id,
        Username=email,
    )

    # First sign-in (tokens without profile_complete yet)
    auth_resp = cognito_client.admin_initiate_auth(
        UserPoolId=user_pool_id,
        ClientId=integration_client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": email, "PASSWORD": password},
    )
    initial_access_token = auth_resp["AuthenticationResult"]["AccessToken"]

    # Complete the profile
    username = f"test_{_uuid.uuid4().hex[:12]}"
    completion_payload = build_profile_completion_payload(sex=sex, username=username)
    patch_resp = http_requests.patch(
        _api_url(domain, "/v1/profile/me"),
        json=completion_payload,
        headers=_authed_headers(initial_access_token, edge_secret),
    )
    assert patch_resp.status_code == 200, (
        f"Profile completion PATCH failed: HTTP {patch_resp.status_code} "
        f"body={patch_resp.text!r}"
    )

    # Re-authenticate so PreTokenGeneration fires and mints updated tokens
    fresh_auth = cognito_client.admin_initiate_auth(
        UserPoolId=user_pool_id,
        ClientId=integration_client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": email, "PASSWORD": password},
    )
    fresh_access_token = fresh_auth["AuthenticationResult"]["AccessToken"]

    return {
        "sub": user_sub,
        "email": email,
        "password": password,
        "access_token": fresh_access_token,
    }


def _teardown_user(
    *,
    cognito_client,
    sm_client,
    user_pool_id: str,
    email: str,
    user_sub: str,
    aurora_host: str,
    aurora_port: int,
    aurora_dbname: str,
    master_secret_arn: str,
) -> None:
    """
    Delete a synthetic test user from Cognito and Aurora.
    Errors are printed to stderr but never re-raised so a teardown failure
    never masks the actual test result.
    """
    import sys
    import json

    # Cognito delete
    try:
        cognito_client.admin_delete_user(
            UserPoolId=user_pool_id,
            Username=email,
        )
    except cognito_client.exceptions.UserNotFoundException:
        pass
    except Exception as exc:
        print(f"WARN: teardown admin_delete_user failed: {exc}", file=sys.stderr)

    # Aurora delete
    try:
        import psycopg2
        secret_resp = sm_client.get_secret_value(SecretId=master_secret_arn)
        creds = json.loads(secret_resp["SecretString"])
        conn = psycopg2.connect(
            host=aurora_host,
            port=aurora_port,
            dbname=aurora_dbname,
            user=creds["username"],
            password=creds["password"],
        )
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM users WHERE user_id = %s::uuid",
                (user_sub,),
            )
        conn.close()
    except Exception as exc:
        print(f"WARN: teardown Aurora DELETE failed for sub={user_sub!r}: {exc}", file=sys.stderr)


# ---------------------------------------------------------------------------
# E2E-F8.6-1 — Male happy path
# ---------------------------------------------------------------------------


def test_given_male_user_when_upload_selfie_and_patch_then_profile_stores_key_and_object_in_male_bucket():
    """
    E2E-F8.6-1: Full end-to-end male selfie upload cycle.

    Given a freshly signed-up male user,
    when POST /v1/profile/selfie is called to get a presigned URL,
    and a small JPEG is PUT to that URL,
    and PATCH /v1/profile/me { selfie_key } is called with the returned key,
    then:
      - GET /v1/profile/me returns the same selfie_key (exact match).
      - The S3 object exists in the male bucket at
        <sha256(user_id)>/Selfie/<uuid>.jpg.
      - The object has server-side encryption AES256.
    """
    _check_run_gate()

    try:
        import boto3
        import requests  # noqa: F401 — imported to validate it's available
    except ImportError:
        pytest.skip("boto3 or requests not installed")

    region = _require_env("AWS_REGION")
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    male_bucket = _require_env("MALE_BUCKET_NAME")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")

    cognito_client = boto3.client("cognito-idp", region_name=region)
    sm_client = boto3.client("secretsmanager", region_name=region)
    s3 = boto3.client("s3", region_name=region)

    user: dict | None = None
    uploaded_key: str | None = None

    try:
        # Step 1: sign up + complete profile as male
        user = _create_and_complete_user(
            cognito_client=cognito_client,
            integration_client_id=integration_client_id,
            user_pool_id=user_pool_id,
            domain=domain,
            edge_secret=edge_secret,
            region=region,
            sex="Male",
        )

        # Step 2: request presigned selfie URL
        presign_status, presign_body = _presign_selfie(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
        )
        assert presign_status == 200, (
            f"Expected 200 from POST /v1/profile/selfie, got {presign_status}. "
            f"Body: {presign_body!r}"
        )
        upload_url: str = presign_body["uploadUrl"]
        object_key: str = presign_body["objectKey"]
        assert "expiresAt" in presign_body, "Response missing expiresAt field"

        # Verify key format matches the expected sha256 prefix
        expected_prefix = hashlib.sha256(user["sub"].encode()).hexdigest()
        assert object_key.startswith(f"{expected_prefix}/Selfie/"), (
            f"objectKey {object_key!r} does not start with {expected_prefix}/Selfie/"
        )
        assert object_key.endswith(".jpg"), (
            f"objectKey {object_key!r} does not end with .jpg"
        )

        # Step 3: PUT small JPEG via presigned URL
        put_status = _upload_small_jpeg(upload_url)
        assert put_status in (200, 204), (
            f"Expected S3 PUT to succeed (200/204), got {put_status}"
        )
        uploaded_key = object_key

        # Step 4: PATCH profile with the selfie key
        patch_status, patch_body = _patch_profile(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
            body={"selfie_key": object_key},
        )
        assert patch_status == 200, (
            f"Expected 200 from PATCH /v1/profile/me, got {patch_status}. "
            f"Body: {patch_body!r}"
        )

        # Step 5: GET profile and verify the stored selfie_key matches exactly
        get_status, profile = _get_profile(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
        )
        assert get_status == 200, f"GET /v1/profile/me returned {get_status}"
        assert profile.get("selfie_key") == object_key, (
            f"Expected selfie_key={object_key!r} in profile, "
            f"got {profile.get('selfie_key')!r}"
        )

        # Step 6: verify the object actually exists in the MALE bucket (not female)
        head = s3.head_object(Bucket=male_bucket, Key=object_key)
        assert head["ServerSideEncryption"] == "AES256", (
            f"Expected AES256 SSE on object, got {head.get('ServerSideEncryption')!r}"
        )

    finally:
        # Best-effort cleanup
        if uploaded_key:
            try:
                s3.delete_object(Bucket=male_bucket, Key=uploaded_key)
            except Exception:
                pass
        if user:
            _teardown_user(
                cognito_client=cognito_client,
                sm_client=sm_client,
                user_pool_id=user_pool_id,
                email=user["email"],
                user_sub=user["sub"],
                aurora_host=aurora_host,
                aurora_port=aurora_port,
                aurora_dbname=aurora_dbname,
                master_secret_arn=master_secret_arn,
            )


# ---------------------------------------------------------------------------
# E2E-F8.6-2 — Female happy path
# ---------------------------------------------------------------------------


def test_given_female_user_when_upload_selfie_and_patch_then_profile_stores_key_and_object_in_female_bucket():
    """
    E2E-F8.6-2: Full end-to-end female selfie upload cycle.

    Analogous to E2E-F8.6-1 but with sex=female.  After upload and PATCH, the
    S3 object must exist in the female bucket (not the male bucket), and
    GET /v1/profile/me returns the same selfie_key.
    """
    _check_run_gate()

    try:
        import boto3
        import requests  # noqa: F401
    except ImportError:
        pytest.skip("boto3 or requests not installed")

    region = _require_env("AWS_REGION")
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    female_bucket = _require_env("FEMALE_BUCKET_NAME")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")

    cognito_client = boto3.client("cognito-idp", region_name=region)
    sm_client = boto3.client("secretsmanager", region_name=region)
    s3 = boto3.client("s3", region_name=region)

    user: dict | None = None
    uploaded_key: str | None = None

    try:
        # Step 1: sign up + complete profile as female
        user = _create_and_complete_user(
            cognito_client=cognito_client,
            integration_client_id=integration_client_id,
            user_pool_id=user_pool_id,
            domain=domain,
            edge_secret=edge_secret,
            region=region,
            sex="Female",
        )

        # Step 2: request presigned selfie URL
        presign_status, presign_body = _presign_selfie(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
        )
        assert presign_status == 200, (
            f"Expected 200 from POST /v1/profile/selfie, got {presign_status}. "
            f"Body: {presign_body!r}"
        )
        upload_url: str = presign_body["uploadUrl"]
        object_key: str = presign_body["objectKey"]

        # Verify key format
        expected_prefix = hashlib.sha256(user["sub"].encode()).hexdigest()
        assert object_key.startswith(f"{expected_prefix}/Selfie/"), (
            f"objectKey {object_key!r} does not start with {expected_prefix}/Selfie/"
        )
        assert object_key.endswith(".jpg")

        # Step 3: PUT small JPEG
        put_status = _upload_small_jpeg(upload_url)
        assert put_status in (200, 204), (
            f"Expected S3 PUT to succeed (200/204), got {put_status}"
        )
        uploaded_key = object_key

        # Step 4: PATCH profile
        patch_status, patch_body = _patch_profile(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
            body={"selfie_key": object_key},
        )
        assert patch_status == 200, (
            f"Expected 200 from PATCH /v1/profile/me, got {patch_status}. "
            f"Body: {patch_body!r}"
        )

        # Step 5: GET profile and verify stored selfie_key
        get_status, profile = _get_profile(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
        )
        assert get_status == 200, f"GET /v1/profile/me returned {get_status}"
        assert profile.get("selfie_key") == object_key, (
            f"Expected selfie_key={object_key!r}, got {profile.get('selfie_key')!r}"
        )

        # Step 6: verify the object exists in the FEMALE bucket
        head = s3.head_object(Bucket=female_bucket, Key=object_key)
        assert head["ServerSideEncryption"] == "AES256", (
            f"Expected AES256 SSE on object, got {head.get('ServerSideEncryption')!r}"
        )

    finally:
        if uploaded_key:
            try:
                s3.delete_object(Bucket=female_bucket, Key=uploaded_key)
            except Exception:
                pass
        if user:
            _teardown_user(
                cognito_client=cognito_client,
                sm_client=sm_client,
                user_pool_id=user_pool_id,
                email=user["email"],
                user_sub=user["sub"],
                aurora_host=aurora_host,
                aurora_port=aurora_port,
                aurora_dbname=aurora_dbname,
                master_secret_arn=master_secret_arn,
            )


# ---------------------------------------------------------------------------
# E2E-F8.6-3 — Cross-user ownership attack
# ---------------------------------------------------------------------------


def test_given_user2_patches_with_user1_selfie_key_then_403_invalid_key_ownership():
    """
    E2E-F8.6-3: Cross-user key ownership attack.

    Given user 1 (any sex) whose user_id hash defines their S3 key prefix,
    when user 2 (a different user) attempts to PATCH /v1/profile/me with
    a selfie_key that carries user 1's hash prefix,
    then the response is 403 { code: 'invalid_key_ownership' }.

    The ownership check is a pure prefix comparison performed before the S3
    headObject call, so no actual S3 upload is needed to trigger the 403.
    """
    _check_run_gate()

    try:
        import boto3
        import uuid as _uuid
    except ImportError:
        pytest.skip("boto3 not installed")

    region = _require_env("AWS_REGION")
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")

    cognito_client = boto3.client("cognito-idp", region_name=region)
    sm_client = boto3.client("secretsmanager", region_name=region)

    user1: dict | None = None
    user2: dict | None = None

    try:
        # Create two independent users (sex does not matter for this test)
        user1 = _create_and_complete_user(
            cognito_client=cognito_client,
            integration_client_id=integration_client_id,
            user_pool_id=user_pool_id,
            domain=domain,
            edge_secret=edge_secret,
            region=region,
            sex="Male",
        )
        user2 = _create_and_complete_user(
            cognito_client=cognito_client,
            integration_client_id=integration_client_id,
            user_pool_id=user_pool_id,
            domain=domain,
            edge_secret=edge_secret,
            region=region,
            sex="Male",
        )

        # Build a key that uses User 1's hash prefix (synthetic — no upload needed
        # because the ownership check fires before headObject)
        user1_hash = hashlib.sha256(user1["sub"].encode()).hexdigest()
        user1_selfie_key = f"{user1_hash}/Selfie/{_uuid.uuid4()}.jpg"

        # User 2 attempts to claim User 1's key
        patch_status, patch_body = _patch_profile(
            domain=domain,
            access_token=user2["access_token"],
            edge_secret=edge_secret,
            body={"selfie_key": user1_selfie_key},
        )

        assert patch_status == 403, (
            f"Expected 403 for cross-user key attack, got {patch_status}. "
            f"Body: {patch_body!r}"
        )
        assert patch_body.get("code") == "invalid_key_ownership", (
            f"Expected code='invalid_key_ownership', got {patch_body!r}"
        )

    finally:
        for user in (user1, user2):
            if user:
                _teardown_user(
                    cognito_client=cognito_client,
                    sm_client=sm_client,
                    user_pool_id=user_pool_id,
                    email=user["email"],
                    user_sub=user["sub"],
                    aurora_host=aurora_host,
                    aurora_port=aurora_port,
                    aurora_dbname=aurora_dbname,
                    master_secret_arn=master_secret_arn,
                )


# ---------------------------------------------------------------------------
# E2E-F8.6-4 — File-size enforcement via Content-Length-Range
# ---------------------------------------------------------------------------


def test_given_20mb_payload_via_presigned_url_then_s3_rejects_with_400_or_403():
    """
    E2E-F8.6-4: File-size enforcement.

    Given a valid presigned upload URL for a selfie (Content-Length-Range
    allows up to 10 MiB, as configured in story 15.F1.5),
    when a 20 MiB payload is PUT to that URL,
    then S3 rejects the request with HTTP 400 (EntityTooLarge) or HTTP 403
    (SignatureDoesNotMatch when the content-length exceeds the signed range).

    A fresh male user is created so we have a valid JWT for POST /v1/profile/selfie.
    The 20 MiB payload is never stored (S3 rejects it at receipt).
    """
    _check_run_gate()

    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed")

    region = _require_env("AWS_REGION")
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    male_bucket = _require_env("MALE_BUCKET_NAME")
    user_pool_id = _require_env("COGNITO_USER_POOL_ID")
    integration_client_id = _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")
    aurora_host = _require_env("AURORA_HOST")
    aurora_port = int(_require_env("AURORA_PORT"))
    aurora_dbname = _require_env("AURORA_DBNAME")
    master_secret_arn = _require_env("AURORA_MASTER_SECRET_ARN")

    cognito_client = boto3.client("cognito-idp", region_name=region)
    sm_client = boto3.client("secretsmanager", region_name=region)
    s3 = boto3.client("s3", region_name=region)

    user: dict | None = None

    try:
        # Create a male user to obtain a valid JWT for the presign endpoint
        user = _create_and_complete_user(
            cognito_client=cognito_client,
            integration_client_id=integration_client_id,
            user_pool_id=user_pool_id,
            domain=domain,
            edge_secret=edge_secret,
            region=region,
            sex="Male",
        )

        # Request a presigned selfie URL
        presign_status, presign_body = _presign_selfie(
            domain=domain,
            access_token=user["access_token"],
            edge_secret=edge_secret,
        )
        assert presign_status == 200, (
            f"Expected 200 from POST /v1/profile/selfie, got {presign_status}. "
            f"Body: {presign_body!r}"
        )
        upload_url: str = presign_body["uploadUrl"]
        object_key: str = presign_body["objectKey"]

        # Attempt a 20 MiB PUT — S3 must reject it
        twenty_mib = b"\x00" * (20 * 1024 * 1024)
        put_resp = http_requests.put(
            upload_url,
            data=twenty_mib,
            headers={
                "Content-Type": "image/jpeg",
                "x-amz-server-side-encryption": "AES256",
            },
            timeout=120,
        )

        # S3 returns 400 (EntityTooLarge / content-length-range violation)
        # or 403 (SignatureDoesNotMatch when the signed policy is violated).
        assert put_resp.status_code in (400, 403), (
            f"Expected S3 to reject 20 MiB upload with 400 or 403, "
            f"got {put_resp.status_code}. Body: {put_resp.text[:300]}"
        )

    finally:
        # Attempt to clean up the object in case S3 partially accepted it
        if user:
            try:
                presign_body_local = locals().get("presign_body") or {}
                key = presign_body_local.get("objectKey") or locals().get("object_key")
                if key:
                    s3.delete_object(Bucket=male_bucket, Key=key)
            except Exception:
                pass
            _teardown_user(
                cognito_client=cognito_client,
                sm_client=sm_client,
                user_pool_id=user_pool_id,
                email=user["email"],
                user_sub=user["sub"],
                aurora_host=aurora_host,
                aurora_port=aurora_port,
                aurora_dbname=aurora_dbname,
                master_secret_arn=master_secret_arn,
            )
