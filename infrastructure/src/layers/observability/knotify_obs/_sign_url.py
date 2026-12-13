"""
CloudFront signed-URL helper for Knotify photo buckets.

Story 15.F1.6 (spec §4.1 F1.6).

Public API:
  sign_photo_url(object_key: str, bucket_owner: Literal['male','female']) -> str

The helper generates a CloudFront canned-policy signed URL with a 1-hour expiry.
It reads the RSA private key from AWS Secrets Manager on every call (the key
material is small and rarely changes; caching secrets adds complexity for
minimal gain here — if profiling reveals this as a hotspot, caching can be
added in a follow-up).

Environment variables consumed (all required):
  MALE_CF_DOMAIN            — d*.cloudfront.net hostname for the male distribution
  FEMALE_CF_DOMAIN          — d*.cloudfront.net hostname for the female distribution
  MALE_CF_KEY_PAIR_ID       — CloudFront public key pair ID for the male key group
  FEMALE_CF_KEY_PAIR_ID     — CloudFront public key pair ID for the female key group
  MALE_CF_SIGNING_KEY_SECRET   — Secrets Manager secret name for male RSA private key (PEM)
  FEMALE_CF_SIGNING_KEY_SECRET — Secrets Manager secret name for female RSA private key (PEM)

Signing uses botocore.signers.CloudFrontSigner, which applies the
RSA-SHA1 canned-policy algorithm expected by CloudFront.

The cryptography package (available in this layer) provides the RSA
signing backend.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Callable, Literal

import boto3
from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

# ---------------------------------------------------------------------------
# Signed URL lifetime
# ---------------------------------------------------------------------------

_SIGNED_URL_TTL_SECONDS: int = 3600  # 1 hour


# ---------------------------------------------------------------------------
# Testable time hook
#
# Extracted as a module-level function so tests can patch it without
# touching datetime internals.
# ---------------------------------------------------------------------------


def _now_utc_epoch() -> int:
    """Return the current UTC time as a Unix epoch integer."""
    return int(time.time())


# ---------------------------------------------------------------------------
# Secrets Manager client factory
#
# Extracted so unit tests can substitute a mock client via
# patch.object(knotify_obs._sign_url, '_get_sm_client', ...).
# ---------------------------------------------------------------------------

_sm_client = None


def _get_sm_client():
    """
    Return a (possibly cached) boto3 Secrets Manager client.

    Module-level singleton: created once per Lambda cold start, reused across
    warm invocations.  Tests replace the module-level attribute with a mock.
    """
    global _sm_client
    if _sm_client is None:
        _sm_client = boto3.client("secretsmanager")
    return _sm_client


# ---------------------------------------------------------------------------
# RSA signing function builder
#
# botocore.signers.CloudFrontSigner requires a callable(message: bytes) -> bytes
# that performs RSA-SHA1 signing.  We build this function from the PEM private
# key string fetched from Secrets Manager.
# ---------------------------------------------------------------------------


_signer_cache: dict[tuple[str, str], CloudFrontSigner] = {}


def _clear_signer_cache() -> None:
    """Forget cached signers (tests, and a deliberate key refresh)."""
    _signer_cache.clear()


def _get_cf_signer(secret_name: str, key_pair_id: str) -> CloudFrontSigner:
    """Return the CloudFront signer for a secret, loading and parsing it once."""
    cache_key = (secret_name, key_pair_id)
    cached = _signer_cache.get(cache_key)
    if cached is not None:
        return cached
    secret_resp = _get_sm_client().get_secret_value(SecretId=secret_name)
    signer = CloudFrontSigner(key_pair_id, _make_rsa_signer(secret_resp["SecretString"]))
    _signer_cache[cache_key] = signer
    return signer


def _make_rsa_signer(private_key_pem: str) -> Callable[[bytes], bytes]:
    """
    Build an RSA-SHA1 signing callable from a PEM-encoded private key string.

    Args:
        private_key_pem: PEM-encoded RSA private key (PKCS#1 or PKCS#8 format).

    Returns:
        A callable(message: bytes) -> bytes that signs using RSA-SHA1
        with PKCS1v15 padding, as required by CloudFront's canned-policy
        URL signing algorithm.
    """
    private_key = serialization.load_pem_private_key(
        private_key_pem.encode(),
        password=None,
    )

    def rsa_signer(message: bytes) -> bytes:
        return private_key.sign(message, padding.PKCS1v15(), hashes.SHA1())  # noqa: S303

    return rsa_signer


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def sign_photo_url(
    object_key: str,
    bucket_owner: Literal["male", "female"],
    expires_epoch: int | None = None,
) -> str:
    """
    Generate a CloudFront canned-policy signed URL for a photo object.

    The signed URL is valid for 1 hour from the time of calling.  After
    expiry, CloudFront returns HTTP 403 to any client that presents the URL.

    Args:
        object_key:   S3 object key (e.g. 'abc123.../Selfie/uuid.jpg').
                      Must NOT include a leading slash.
        bucket_owner: 'male' or 'female' — selects which CloudFront
                      distribution and key pair to use.

    Returns:
        A fully-qualified HTTPS signed CloudFront URL.

    Raises:
        ValueError:   If bucket_owner is not 'male' or 'female'.
        KeyError:     If a required env var is not set.
        botocore.exceptions.ClientError:  If Secrets Manager access fails.
    """
    if bucket_owner == "male":
        cf_domain = os.environ["MALE_CF_DOMAIN"]
        key_pair_id = os.environ["MALE_CF_KEY_PAIR_ID"]
        secret_name = os.environ["MALE_CF_SIGNING_KEY_SECRET"]
    elif bucket_owner == "female":
        cf_domain = os.environ["FEMALE_CF_DOMAIN"]
        key_pair_id = os.environ["FEMALE_CF_KEY_PAIR_ID"]
        secret_name = os.environ["FEMALE_CF_SIGNING_KEY_SECRET"]
    else:
        raise ValueError(
            f"bucket_owner must be 'male' or 'female', got {bucket_owner!r}"
        )

    cf_signer = _get_cf_signer(secret_name, key_pair_id)

    if expires_epoch is None:
        expires_epoch = _now_utc_epoch() + _SIGNED_URL_TTL_SECONDS

    # Construct the base URL for the object
    url = f"https://{cf_domain}/{object_key}"

    # Generate the canned-policy signed URL
    # CloudFrontSigner.generate_presigned_url expects a datetime object for
    # date_less_than when using custom policies; for the canned policy we
    # use generate_presigned_url with the expire_date kwarg.
    expire_dt = datetime.fromtimestamp(expires_epoch, tz=timezone.utc)
    signed_url: str = cf_signer.generate_presigned_url(url, date_less_than=expire_dt)
    return signed_url
