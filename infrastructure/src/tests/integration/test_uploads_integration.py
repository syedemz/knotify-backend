"""
Integration tests for story 15.F1.5 — knotify-uploads Lambda with per-sex
presigned URLs.

Tests run against the live dev AWS stack.  They require:

  MALE_BUCKET_NAME        — name of the male photo bucket (TF output)
  FEMALE_BUCKET_NAME      — name of the female photo bucket (TF output)
  DISTRIBUTION_DOMAIN_NAME — CloudFront FQDN (from .env.test)
  EDGE_SECRET             — x-knotify-edge-secret value (from .env.test)
  COGNITO_USER_POOL_ID
  COGNITO_INTEGRATION_TEST_CLIENT_ID
  AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN
  AWS_REGION

Skip when these env vars are absent (live dev environment not configured).

Test scenarios:
  T1  Male user presigns a selfie URL → PUT a small JPEG → confirms object in
      male bucket at <sha256(user_id)>/Selfie/<uuid>.jpg.
  T2  Female user presigns a profile image URL → confirms object in female
      bucket at <sha256(user_id)>/ProfileImages/<uuid>.jpg.
  T3  20 MB rejection — a 20 MB PUT via the presigned URL fails with 400/403
      (Content-Length-Range enforcement from S3).
  T4  Cross-sex impossibility — male user's presigned URL host contains the
      male bucket domain, not the female bucket domain.

Run:
    pytest infrastructure/src/tests/integration/test_uploads_integration.py -v -m integration
"""

from __future__ import annotations

import hashlib
import io
import os
import re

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
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def male_bucket_name():
    return _require_env("MALE_BUCKET_NAME")


@pytest.fixture(scope="module")
def female_bucket_name():
    return _require_env("FEMALE_BUCKET_NAME")


@pytest.fixture(scope="module")
def api_base_url():
    """CloudFront base URL (no trailing slash)."""
    domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
    return f"https://{domain}"


@pytest.fixture(scope="module")
def edge_secret():
    return _require_env("EDGE_SECRET")


@pytest.fixture(scope="module")
def male_auth_token(signed_in_user_male):
    """Access token for a male user (relies on signed_in_user_male fixture)."""
    return signed_in_user_male["access_token"]


@pytest.fixture(scope="module")
def female_auth_token(signed_in_user_female):
    """Access token for a female user (relies on signed_in_user_female fixture)."""
    return signed_in_user_female["access_token"]


@pytest.fixture(scope="module")
def male_user_id(signed_in_user_male):
    return signed_in_user_male["user_id"]


@pytest.fixture(scope="module")
def female_user_id(signed_in_user_female):
    return signed_in_user_female["user_id"]


# ---------------------------------------------------------------------------
# T1 — Male user selfie happy path
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_male_user_when_presign_selfie_then_object_in_male_bucket(
    api_base_url, edge_secret, male_auth_token, male_user_id, male_bucket_name
):
    """
    Given a male user with a valid JWT,
    when POST /v1/profile/selfie is called,
    then the returned uploadUrl presigns into the male bucket,
    and after a PUT of a small JPEG, the object exists at
    <sha256(user_id)>/Selfie/<uuid>.jpg in the male bucket.
    """
    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed")

    region = _require_env("AWS_REGION")

    # Step 1: request presigned URL
    resp = http_requests.post(
        f"{api_base_url}/v1/profile/selfie",
        json={"contentType": "image/jpeg", "fileName": "selfie.jpg"},
        headers={
            "Authorization": f"Bearer {male_auth_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code == 200, (
        f"Expected 200 from POST /v1/profile/selfie, got {resp.status_code}. "
        f"Body: {resp.text[:300]}"
    )

    data = resp.json()
    upload_url: str = data["uploadUrl"]
    object_key: str = data["objectKey"]
    assert "uploadUrl" in data
    assert "objectKey" in data
    assert "expiresAt" in data

    # Step 2: verify object key format
    expected_hash = hashlib.sha256(male_user_id.encode()).hexdigest()
    assert object_key.startswith(f"{expected_hash}/Selfie/"), (
        f"objectKey {object_key!r} does not start with expected prefix "
        f"{expected_hash}/Selfie/"
    )
    assert object_key.endswith(".jpg"), f"objectKey {object_key!r} does not end with .jpg"

    # Step 3: upload a small JPEG via the presigned URL
    small_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 100  # minimal JPEG header + padding
    put_resp = http_requests.put(
        upload_url,
        data=small_jpeg,
        headers={
            "Content-Type": "image/jpeg",
            "x-amz-server-side-encryption": "AES256",
        },
        timeout=30,
    )
    assert put_resp.status_code in (200, 204), (
        f"Expected 200/204 from S3 PUT, got {put_resp.status_code}. "
        f"Body: {put_resp.text[:300]}"
    )

    # Step 4: verify object exists in the male bucket
    s3 = boto3.client("s3", region_name=region)
    head = s3.head_object(Bucket=male_bucket_name, Key=object_key)
    assert head["ServerSideEncryption"] == "AES256"

    # Cleanup
    s3.delete_object(Bucket=male_bucket_name, Key=object_key)


# ---------------------------------------------------------------------------
# T2 — Female user profile image happy path
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_female_user_when_presign_profile_photo_then_object_in_female_bucket(
    api_base_url, edge_secret, female_auth_token, female_user_id, female_bucket_name
):
    """
    Given a female user with a valid JWT,
    when POST /v1/profile/photos is called,
    then the returned uploadUrl presigns into the female bucket,
    and after a PUT of a small JPEG, the object exists at
    <sha256(user_id)>/ProfileImages/<uuid>.jpg in the female bucket.
    """
    try:
        import boto3
        import requests as http_requests
    except ImportError:
        pytest.skip("boto3 or requests not installed")

    region = _require_env("AWS_REGION")

    resp = http_requests.post(
        f"{api_base_url}/v1/profile/photos",
        json={"contentType": "image/jpeg", "fileName": "photo.jpg"},
        headers={
            "Authorization": f"Bearer {female_auth_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code == 200, (
        f"Expected 200 from POST /v1/profile/photos, got {resp.status_code}. "
        f"Body: {resp.text[:300]}"
    )

    data = resp.json()
    upload_url: str = data["uploadUrl"]
    object_key: str = data["objectKey"]

    expected_hash = hashlib.sha256(female_user_id.encode()).hexdigest()
    assert object_key.startswith(f"{expected_hash}/ProfileImages/"), (
        f"objectKey {object_key!r} does not start with expected prefix"
    )
    assert object_key.endswith(".jpg")

    small_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 100
    put_resp = http_requests.put(
        upload_url,
        data=small_jpeg,
        headers={
            "Content-Type": "image/jpeg",
            "x-amz-server-side-encryption": "AES256",
        },
        timeout=30,
    )
    assert put_resp.status_code in (200, 204), (
        f"Expected 200/204 from S3 PUT, got {put_resp.status_code}."
    )

    s3 = boto3.client("s3", region_name=region)
    s3.head_object(Bucket=female_bucket_name, Key=object_key)

    # Cleanup
    s3.delete_object(Bucket=female_bucket_name, Key=object_key)


# ---------------------------------------------------------------------------
# T3 — 20 MB rejection by Content-Length-Range
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_20mb_payload_when_put_via_presigned_url_then_s3_rejects(
    api_base_url, edge_secret, male_auth_token
):
    """
    Given a presigned URL for a selfie,
    when a 20 MB PUT payload is sent,
    then S3 rejects the request (400 EntityTooLarge or 403).
    The Content-Length-Range signed condition limits uploads to 10 MiB.
    """
    try:
        import requests as http_requests
    except ImportError:
        pytest.skip("requests not installed")

    # Request a presigned URL
    resp = http_requests.post(
        f"{api_base_url}/v1/profile/selfie",
        json={"contentType": "image/jpeg", "fileName": "big.jpg"},
        headers={
            "Authorization": f"Bearer {male_auth_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code == 200

    upload_url: str = resp.json()["uploadUrl"]

    # Attempt a 20 MB PUT
    twenty_mb = b"\x00" * (20 * 1024 * 1024)
    put_resp = http_requests.put(
        upload_url,
        data=twenty_mb,
        headers={
            "Content-Type": "image/jpeg",
            "x-amz-server-side-encryption": "AES256",
        },
        timeout=120,
    )
    # S3 returns 400 (EntityTooLarge) or 403 (SignatureDoesNotMatch when
    # content-length exceeds the signed range) for oversized uploads.
    assert put_resp.status_code in (400, 403), (
        f"Expected S3 to reject 20 MB upload with 400 or 403, "
        f"got {put_resp.status_code}. Body: {put_resp.text[:300]}"
    )


# ---------------------------------------------------------------------------
# T4 — Cross-sex impossibility: male user gets male bucket URL
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_male_user_when_presign_selfie_then_upload_url_host_is_male_bucket(
    api_base_url, edge_secret, male_auth_token, male_bucket_name
):
    """
    Given a male user,
    when POST /v1/profile/selfie is called,
    then the returned uploadUrl's host contains the male bucket name.
    The Lambda hard-codes sex→bucket; there is no request parameter to pick
    the bucket, so a male user is architecturally unable to presign into the
    female bucket via this endpoint.
    """
    try:
        import requests as http_requests
    except ImportError:
        pytest.skip("requests not installed")

    resp = http_requests.post(
        f"{api_base_url}/v1/profile/selfie",
        json={"contentType": "image/jpeg", "fileName": "selfie.jpg"},
        headers={
            "Authorization": f"Bearer {male_auth_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    assert resp.status_code == 200

    upload_url: str = resp.json()["uploadUrl"]

    # The presigned URL host contains the bucket name as a subdomain of S3
    # (virtual-hosted style) or as a path component (path style).
    assert male_bucket_name in upload_url, (
        f"Expected male bucket name {male_bucket_name!r} in uploadUrl {upload_url!r}, "
        "but it was not present. The Lambda may have routed to the wrong bucket."
    )
