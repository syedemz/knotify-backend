"""
Integration tests for story 15.F8.2 — PATCH /v1/profile/me accepts
selfie_key + profile_image_keys with S3 ownership validation.

These tests run against the live dev AWS stack and require:
  DISTRIBUTION_DOMAIN_NAME   — CloudFront FQDN (from .env.test)
  EDGE_SECRET                — x-knotify-edge-secret value
  MALE_BUCKET_NAME           — male photo bucket name (Terraform output)
  FEMALE_BUCKET_NAME         — female photo bucket name (Terraform output)
  COGNITO_USER_POOL_ID
  COGNITO_INTEGRATION_TEST_CLIENT_ID
  AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN
  AWS_REGION

Test scenarios (story 15.F8.2 acceptance criteria):
  IT-F8.2-1  User uploads selfie via F1.5, PATCHes with returned key,
             GET /profile/me returns the same selfie_key.
  IT-F8.2-2  User 2 PATCHes with User 1's selfie_key → 403 invalid_key_ownership.
  IT-F8.2-3  User PATCHes with a well-formed key that was never uploaded → 400 key_not_uploaded.
  IT-F8.2-4  User PATCHes with 3 valid profile_image_keys → GET returns all 3 in order.

Skip gating: entire file skips unless KNOTIFY_RUN_INTEGRATION=1 and all required
env vars are set.

Run:
    KNOTIFY_RUN_INTEGRATION=1 pytest \
        infrastructure/src/tests/integration/test_profile_image_keys.py -v
"""

from __future__ import annotations

import hashlib
import os
import uuid

import pytest

pytestmark = pytest.mark.integration


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured."
        )
    return value


# ---------------------------------------------------------------------------
# HTTP helpers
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


def _presign_selfie(*, domain, access_token, edge_secret):
    """
    Call POST /v1/profile/selfie and return (status_code, json_body).
    """
    import requests
    resp = requests.post(
        _api_url(domain, "/v1/profile/selfie"),
        json={"contentType": "image/jpeg", "fileName": "selfie.jpg"},
        headers=_authed_headers(access_token, edge_secret),
        timeout=20,
    )
    return resp.status_code, _safe_json(resp)


def _presign_profile_photo(*, domain, access_token, edge_secret):
    """
    Call POST /v1/profile/photos and return (status_code, json_body).
    """
    import requests
    resp = requests.post(
        _api_url(domain, "/v1/profile/photos"),
        json={"contentType": "image/jpeg", "fileName": "photo.jpg"},
        headers=_authed_headers(access_token, edge_secret),
        timeout=20,
    )
    return resp.status_code, _safe_json(resp)


def _upload_via_presigned_url(presigned_url: str) -> int:
    """
    PUT a minimal JPEG to the presigned URL and return the HTTP status code.
    """
    import requests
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


def _patch_profile_me(*, domain, access_token, edge_secret, body: dict):
    """PATCH /v1/profile/me and return (status_code, json_body)."""
    import requests
    resp = requests.patch(
        _api_url(domain, "/v1/profile/me"),
        json=body,
        headers=_authed_headers(access_token, edge_secret),
        timeout=20,
    )
    return resp.status_code, _safe_json(resp)


def _get_profile_me(*, domain, access_token, edge_secret):
    """GET /v1/profile/me and return (status_code, json_body)."""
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
# IT-F8.2-1: Upload selfie, PATCH with returned key, GET confirms key stored
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_given_male_user_when_upload_selfie_then_patch_then_get_returns_same_selfie_key(
    completed_profile_user,
):
    """
    IT-F8.2-1: User uploads a selfie via POST /v1/profile/selfie, PATCHes with
    the returned objectKey, GET /v1/profile/me returns the same selfie_key.

    Covers the happy-path acceptance criterion from story 15.F8.2.
    """
    try:
        import requests  # noqa: F401 — imported for side effect check
        import boto3
    except ImportError:
        pytest.skip("requests or boto3 not installed")

    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    male_bucket = _require_env("MALE_BUCKET_NAME")
    region = _require_env("AWS_REGION")

    access_token = completed_profile_user["access_token"]

    # Step 1: request presigned selfie URL
    presign_status, presign_body = _presign_selfie(
        domain=domain,
        access_token=access_token,
        edge_secret=edge_secret,
    )
    assert presign_status == 200, (
        f"Expected 200 from POST /v1/profile/selfie, got {presign_status}. "
        f"Body: {presign_body!r}"
    )
    upload_url = presign_body["uploadUrl"]
    object_key = presign_body["objectKey"]

    # Step 2: PUT the JPEG via the presigned URL
    put_status = _upload_via_presigned_url(upload_url)
    assert put_status in (200, 204), (
        f"Expected S3 PUT to succeed, got {put_status}"
    )

    # Step 3: PATCH profile with the returned key
    patch_status, patch_body = _patch_profile_me(
        domain=domain,
        access_token=access_token,
        edge_secret=edge_secret,
        body={"selfie_key": object_key},
    )
    assert patch_status == 200, (
        f"Expected 200 from PATCH /v1/profile/me with selfie_key, "
        f"got {patch_status}. Body: {patch_body!r}"
    )

    # Step 4: GET profile and confirm selfie_key matches
    get_status, profile = _get_profile_me(
        domain=domain,
        access_token=access_token,
        edge_secret=edge_secret,
    )
    assert get_status == 200, f"GET /v1/profile/me returned {get_status}"
    assert profile.get("selfie_key") == object_key, (
        f"Expected selfie_key={object_key!r} in profile, "
        f"got {profile.get('selfie_key')!r}"
    )

    # Cleanup: delete the uploaded object
    s3 = boto3.client("s3", region_name=region)
    try:
        s3.delete_object(Bucket=male_bucket, Key=object_key)
    except Exception:
        pass  # Best-effort cleanup; test already asserted what it needs


# ---------------------------------------------------------------------------
# IT-F8.2-2: User 2 PATCHes with User 1's selfie_key → 403
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_given_other_users_selfie_key_when_patched_then_403_invalid_key_ownership(
    completed_profile_user,
    signed_in_user,
):
    """
    IT-F8.2-2: User 2 (signed_in_user) attempts to PATCH with User 1's
    (completed_profile_user) selfie_key → 403 invalid_key_ownership.

    The signed_in_user fixture provides a second user (User 2). User 1's
    selfie_key is built synthetically using User 1's hash — no actual upload
    is needed because the prefix check is pure and fires before headObject.
    """
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")

    # User 1's key (built from User 1's user_id hash)
    user1_id = completed_profile_user["sub"]
    user1_hash = hashlib.sha256(user1_id.encode()).hexdigest()
    user1_selfie_key = f"{user1_hash}/Selfie/{uuid.uuid4()}.jpg"

    # User 2's access token (a fresh, non-completed user)
    user2_access_token = signed_in_user["access_token"]

    # User 2 tries to PATCH with User 1's selfie key
    patch_status, patch_body = _patch_profile_me(
        domain=domain,
        access_token=user2_access_token,
        edge_secret=edge_secret,
        body={"selfie_key": user1_selfie_key},
    )

    assert patch_status == 403, (
        f"Expected 403 for cross-user key, got {patch_status}. Body: {patch_body!r}"
    )
    assert patch_body.get("code") == "invalid_key_ownership", (
        f"Expected code='invalid_key_ownership', got {patch_body!r}"
    )


# ---------------------------------------------------------------------------
# IT-F8.2-3: Well-formed key that was never uploaded → 400 key_not_uploaded
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_given_valid_prefix_key_never_uploaded_when_patched_then_400_key_not_uploaded(
    completed_profile_user,
):
    """
    IT-F8.2-3: User PATCHes with a well-formed selfie_key (correct prefix,
    correct user hash) that was never uploaded to S3 → 400 key_not_uploaded.
    """
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")

    access_token = completed_profile_user["access_token"]
    user_id = completed_profile_user["sub"]

    # Build a syntactically valid key that was never uploaded (random uuid)
    user_hash = hashlib.sha256(user_id.encode()).hexdigest()
    never_uploaded_key = f"{user_hash}/Selfie/{uuid.uuid4()}.jpg"

    patch_status, patch_body = _patch_profile_me(
        domain=domain,
        access_token=access_token,
        edge_secret=edge_secret,
        body={"selfie_key": never_uploaded_key},
    )

    assert patch_status == 400, (
        f"Expected 400 for unuploaded key, got {patch_status}. Body: {patch_body!r}"
    )
    assert patch_body.get("code") == "key_not_uploaded", (
        f"Expected code='key_not_uploaded', got {patch_body!r}"
    )


# ---------------------------------------------------------------------------
# IT-F8.2-4: PATCH with 3 valid profile_image_keys → GET returns all 3 in order
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
def test_given_three_valid_profile_image_keys_when_patched_then_get_returns_all_three_in_order(
    completed_profile_user,
):
    """
    IT-F8.2-4: User PATCHes with 3 valid profile_image_keys (uploaded to S3),
    GET /v1/profile/me returns all 3 in the same order.
    """
    try:
        import requests  # noqa: F401
        import boto3
    except ImportError:
        pytest.skip("requests or boto3 not installed")

    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    edge_secret = _require_env("EDGE_SECRET")
    male_bucket = _require_env("MALE_BUCKET_NAME")
    region = _require_env("AWS_REGION")

    access_token = completed_profile_user["access_token"]

    # Upload 3 profile images and collect their keys
    uploaded_keys: list[str] = []
    for _ in range(3):
        presign_status, presign_body = _presign_profile_photo(
            domain=domain,
            access_token=access_token,
            edge_secret=edge_secret,
        )
        assert presign_status == 200, (
            f"Expected 200 from POST /v1/profile/photos, got {presign_status}. "
            f"Body: {presign_body!r}"
        )
        upload_url = presign_body["uploadUrl"]
        object_key = presign_body["objectKey"]

        put_status = _upload_via_presigned_url(upload_url)
        assert put_status in (200, 204), (
            f"S3 PUT failed with {put_status}"
        )
        uploaded_keys.append(object_key)

    # PATCH profile with all 3 keys
    patch_status, patch_body = _patch_profile_me(
        domain=domain,
        access_token=access_token,
        edge_secret=edge_secret,
        body={"profile_image_keys": uploaded_keys},
    )
    assert patch_status == 200, (
        f"Expected 200 from PATCH with profile_image_keys, "
        f"got {patch_status}. Body: {patch_body!r}"
    )

    # GET profile and confirm all 3 keys are present in order
    get_status, profile = _get_profile_me(
        domain=domain,
        access_token=access_token,
        edge_secret=edge_secret,
    )
    assert get_status == 200, f"GET /v1/profile/me returned {get_status}"
    stored_keys = profile.get("profile_image_keys") or []
    assert stored_keys == uploaded_keys, (
        f"Expected profile_image_keys={uploaded_keys!r}, "
        f"got {stored_keys!r}"
    )

    # Cleanup: delete uploaded objects
    s3 = boto3.client("s3", region_name=region)
    for key in uploaded_keys:
        try:
            s3.delete_object(Bucket=male_bucket, Key=key)
        except Exception:
            pass
