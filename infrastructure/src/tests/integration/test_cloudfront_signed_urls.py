"""
Integration tests for story 15.F1.6 — CloudFront signed-URL helper.

Tests run against the live dev AWS stack.  They require:

  MALE_CF_DOMAIN                — d*.cloudfront.net for the male distribution
  FEMALE_CF_DOMAIN              — d*.cloudfront.net for the female distribution
  MALE_CF_KEY_PAIR_ID           — CloudFront key pair ID for male distribution
  FEMALE_CF_KEY_PAIR_ID         — CloudFront key pair ID for female distribution
  MALE_CF_SIGNING_KEY_SECRET    — Secrets Manager secret name for male private key
  FEMALE_CF_SIGNING_KEY_SECRET  — Secrets Manager secret name for female private key
  MALE_BUCKET_NAME              — S3 male photo bucket name
  FEMALE_BUCKET_NAME            — S3 female photo bucket name
  AWS_REGION                    — e.g. eu-central-1

Skip when these env vars are absent (live dev environment not configured).

Test scenarios:
  T1  sign_photo_url('male') generates a signed URL → GET object returns bytes.
  T2  sign_photo_url('female') generates a signed URL → GET object returns bytes.
  T3  The same URL after 1-hour expiry (simulated by setting expire to 1 second
      in the past) returns 403 from CloudFront.
  T4  A validly signed URL for a Selfie/ key returns 403: the bucket policy
      (story 16.F2.2) only lets CloudFront read ProfileImages/ and
      MainProfilePic/. Runs after the group A merge applies the policy to dev.

Run:
    KNOTIFY_RUN_INTEGRATION=1 pytest \
        infrastructure/src/tests/integration/test_cloudfront_signed_urls.py \
        -v -m integration
"""

from __future__ import annotations

import hashlib
import os
import sys
import time
import uuid

import pytest

_OBSERVABILITY_LAYER = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "layers", "observability")
)
if _OBSERVABILITY_LAYER not in sys.path:
    sys.path.insert(0, _OBSERVABILITY_LAYER)

pytestmark = pytest.mark.integration


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured."
        )
    return value


def _skip_unless_integration() -> None:
    """Skip unless KNOTIFY_RUN_INTEGRATION=1 is set."""
    if not os.environ.get("KNOTIFY_RUN_INTEGRATION"):
        pytest.skip("Set KNOTIFY_RUN_INTEGRATION=1 to run live integration tests.")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def male_bucket_name() -> str:
    return _require_env("MALE_BUCKET_NAME")


@pytest.fixture(scope="module")
def female_bucket_name() -> str:
    return _require_env("FEMALE_BUCKET_NAME")


@pytest.fixture(scope="module")
def aws_region() -> str:
    return _require_env("AWS_REGION")


@pytest.fixture(scope="module")
def cf_env_vars() -> dict:
    """Return all required CloudFront env vars."""
    return {
        "MALE_CF_DOMAIN": _require_env("MALE_CF_DOMAIN"),
        "FEMALE_CF_DOMAIN": _require_env("FEMALE_CF_DOMAIN"),
        "MALE_CF_KEY_PAIR_ID": _require_env("MALE_CF_KEY_PAIR_ID"),
        "FEMALE_CF_KEY_PAIR_ID": _require_env("FEMALE_CF_KEY_PAIR_ID"),
        "MALE_CF_SIGNING_KEY_SECRET": _require_env("MALE_CF_SIGNING_KEY_SECRET"),
        "FEMALE_CF_SIGNING_KEY_SECRET": _require_env("FEMALE_CF_SIGNING_KEY_SECRET"),
    }


@pytest.fixture(scope="module")
def male_test_object_key(male_bucket_name, aws_region) -> str:
    """
    Upload a small test object to the male bucket and return its key.
    Object is uploaded directly via boto3 (bypasses CloudFront for setup).
    """
    try:
        import boto3
    except ImportError:
        pytest.skip("boto3 not installed")

    user_id = str(uuid.uuid4())
    user_hash = hashlib.sha256(user_id.encode()).hexdigest()
    object_key = f"{user_hash}/ProfileImages/{uuid.uuid4()}-integration-test.jpg"
    small_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 100

    s3 = boto3.client("s3", region_name=aws_region)
    s3.put_object(
        Bucket=male_bucket_name,
        Key=object_key,
        Body=small_jpeg,
        ContentType="image/jpeg",
        ServerSideEncryption="AES256",
    )

    yield object_key

    # Cleanup
    try:
        s3.delete_object(Bucket=male_bucket_name, Key=object_key)
    except Exception:
        pass


@pytest.fixture(scope="module")
def male_selfie_object_key(male_bucket_name, aws_region) -> str:
    """
    Upload a small test object to the male bucket and return its key.
    Object is uploaded directly via boto3 (bypasses CloudFront for setup).
    """
    try:
        import boto3
    except ImportError:
        pytest.skip("boto3 not installed")

    user_id = str(uuid.uuid4())
    user_hash = hashlib.sha256(user_id.encode()).hexdigest()
    object_key = f"{user_hash}/Selfie/{uuid.uuid4()}-integration-selfie.jpg"
    small_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 100

    s3 = boto3.client("s3", region_name=aws_region)
    s3.put_object(
        Bucket=male_bucket_name,
        Key=object_key,
        Body=small_jpeg,
        ContentType="image/jpeg",
        ServerSideEncryption="AES256",
    )

    yield object_key

    # Cleanup
    try:
        s3.delete_object(Bucket=male_bucket_name, Key=object_key)
    except Exception:
        pass


@pytest.fixture(scope="module")
def female_test_object_key(female_bucket_name, aws_region) -> str:
    """
    Upload a small test object to the female bucket and return its key.
    """
    try:
        import boto3
    except ImportError:
        pytest.skip("boto3 not installed")

    user_id = str(uuid.uuid4())
    user_hash = hashlib.sha256(user_id.encode()).hexdigest()
    object_key = f"{user_hash}/ProfileImages/{uuid.uuid4()}-integration-test.jpg"
    small_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 100

    s3 = boto3.client("s3", region_name=aws_region)
    s3.put_object(
        Bucket=female_bucket_name,
        Key=object_key,
        Body=small_jpeg,
        ContentType="image/jpeg",
        ServerSideEncryption="AES256",
    )

    yield object_key

    try:
        s3.delete_object(Bucket=female_bucket_name, Key=object_key)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# T1 — male distribution: sign + fetch returns object bytes
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_male_object_when_signed_url_generated_then_get_returns_bytes(
    male_test_object_key, cf_env_vars
):
    """
    Given an object in the male S3 bucket,
    when sign_photo_url(object_key, 'male') is called,
    then an HTTP GET to the signed URL returns the object bytes (HTTP 200).
    """
    _skip_unless_integration()

    try:
        import requests as http_requests
    except ImportError:
        pytest.skip("requests not installed")

    from knotify_obs._sign_url import sign_photo_url

    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        os.environ, cf_env_vars
    ):
        signed_url = sign_photo_url(male_test_object_key, "male")

    assert signed_url.startswith("https://"), f"Expected https URL, got: {signed_url}"
    assert "Signature=" in signed_url, f"Expected Signature param in URL: {signed_url}"

    resp = http_requests.get(signed_url, timeout=30)
    assert resp.status_code == 200, (
        f"Expected 200 from signed URL GET, got {resp.status_code}. "
        f"URL: {signed_url[:200]} Body: {resp.text[:300]}"
    )
    assert len(resp.content) > 0, "Expected non-empty response body"


# ---------------------------------------------------------------------------
# T2 — female distribution: sign + fetch returns object bytes
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_female_object_when_signed_url_generated_then_get_returns_bytes(
    female_test_object_key, cf_env_vars
):
    """
    Given an object in the female S3 bucket,
    when sign_photo_url(object_key, 'female') is called,
    then an HTTP GET to the signed URL returns the object bytes (HTTP 200).
    """
    _skip_unless_integration()

    try:
        import requests as http_requests
    except ImportError:
        pytest.skip("requests not installed")

    from knotify_obs._sign_url import sign_photo_url

    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        os.environ, cf_env_vars
    ):
        signed_url = sign_photo_url(female_test_object_key, "female")

    resp = http_requests.get(signed_url, timeout=30)
    assert resp.status_code == 200, (
        f"Expected 200 from signed URL GET for female, got {resp.status_code}. "
        f"URL: {signed_url[:200]} Body: {resp.text[:300]}"
    )
    assert len(resp.content) > 0, "Expected non-empty response body"


# ---------------------------------------------------------------------------
# T3 — expired URL returns 403
#
# CloudFront signed-URL expiry is enforced by CloudFront using the Expires
# parameter.  We simulate an expired URL by patching _now_utc_epoch to return
# a timestamp 7201 seconds in the past, which produces an Expires value
# 3600 seconds in the past (now - 7201 + 3600 = now - 3601 = already expired).
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_expired_signed_url_when_get_then_cloudfront_returns_403(
    male_test_object_key, cf_env_vars
):
    """
    Given a signed URL whose Expires timestamp is in the past,
    when an HTTP GET is made,
    then CloudFront returns 403 Access Denied.
    """
    _skip_unless_integration()

    try:
        import requests as http_requests
    except ImportError:
        pytest.skip("requests not installed")

    from unittest.mock import patch
    from knotify_obs import _sign_url

    # Set 'now' to 7201 seconds in the past.  The URL will be signed with
    # Expires = (now_in_past + 3600) = (real_now - 7201 + 3600) = (real_now - 3601)
    # which is 3601 seconds before the actual current time — CloudFront will
    # reject it as expired.
    past_epoch = int(time.time()) - 7201

    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        os.environ, cf_env_vars
    ):
        with patch.object(_sign_url, "_now_utc_epoch", return_value=past_epoch):
            expired_url = _sign_url.sign_photo_url(male_test_object_key, "male")

    assert "Expires=" in expired_url, f"Expected Expires param in URL: {expired_url}"

    resp = http_requests.get(expired_url, timeout=30)
    assert resp.status_code == 403, (
        f"Expected 403 from expired signed URL, got {resp.status_code}. "
        f"URL: {expired_url[:200]} Body: {resp.text[:300]}"
    )


# ---------------------------------------------------------------------------
# T4 � Selfie/ is not served through CloudFront even with a valid signature
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_given_a_selfie_object_when_signed_url_requested_then_cloudfront_returns_403(
    male_selfie_object_key, cf_env_vars
):
    """
    Given an object under <hash>/Selfie/ in the male bucket,
    when a correctly signed CloudFront URL for it is fetched,
    then the response is 403 because the bucket policy does not allow Selfie/.
    """
    _skip_unless_integration()

    try:
        import requests as http_requests
    except ImportError:
        pytest.skip("requests not installed")

    from knotify_obs._sign_url import sign_photo_url

    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        os.environ, cf_env_vars
    ):
        signed_url = sign_photo_url(male_selfie_object_key, "male")

    assert "Signature=" in signed_url, f"Expected a signed URL, got: {signed_url}"

    resp = http_requests.get(signed_url, timeout=30)
    assert resp.status_code == 403, (
        f"Expected 403 for a signed Selfie/ URL, got {resp.status_code}. "
        f"Body: {resp.text[:300]}"
    )
