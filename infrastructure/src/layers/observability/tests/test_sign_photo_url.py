"""
Unit tests for knotify_obs._sign_url.sign_photo_url

Story 15.F1.6 — TDD RED step (written before implementation).

Acceptance criteria covered:
  T1  sign_photo_url returns a string
  T2  the returned URL contains the expected CloudFront domain for 'male'
  T3  the returned URL contains the expected CloudFront domain for 'female'
  T4  the returned URL contains the object_key
  T5  the returned URL contains a 'Signature=' query param (CloudFront signed URL)
  T6  the returned URL contains a 'Key-Pair-Id=' query param
  T7  the returned URL contains an 'Expires=' query param set ~1 hour in the future
  T8  'male' bucket_owner uses the male distribution domain and key pair id
  T9  'female' bucket_owner uses the female distribution domain and key pair id
  T10 Secrets Manager is called with the correct secret name for 'male'
  T11 Secrets Manager is called with the correct secret name for 'female'
  T12 sign_photo_url raises ValueError on unknown bucket_owner

Design:
  sign_photo_url(object_key, bucket_owner) reads env vars:
    MALE_CF_DOMAIN         — CloudFront domain for the male distribution
    FEMALE_CF_DOMAIN       — CloudFront domain for the female distribution
    MALE_CF_KEY_PAIR_ID    — CloudFront public key pair ID for male
    FEMALE_CF_KEY_PAIR_ID  — CloudFront public key pair ID for female
    MALE_CF_SIGNING_KEY_SECRET   — Secrets Manager secret name for male private key
    FEMALE_CF_SIGNING_KEY_SECRET — Secrets Manager secret name for female private key

  It retrieves the PEM private key from Secrets Manager, signs the URL using
  botocore.signers.CloudFrontSigner, and returns the signed HTTPS URL.

  Expiry is computed as: now + 3600 seconds (1 hour).

The tests mock:
  - boto3.client('secretsmanager') via unittest.mock.patch
  - datetime.datetime.now (via patch of the module's datetime reference)
  - botocore.signers.CloudFrontSigner (to avoid needing a real RSA key)

RSA signing is exercised through a real 2048-bit key pair generated inside
the test module for determinism without network access.
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch, call

# ---------------------------------------------------------------------------
# Path bootstrap — allows running from any working directory
# ---------------------------------------------------------------------------

_layer_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _layer_root not in sys.path:
    sys.path.insert(0, _layer_root)

# ---------------------------------------------------------------------------
# Generate a real RSA-2048 test key pair once at module level.
# Used to exercise the actual signing path without hitting Secrets Manager.
# ---------------------------------------------------------------------------

try:
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization

    _TEST_PRIVATE_KEY = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
    _TEST_PRIVATE_KEY_PEM: str = _TEST_PRIVATE_KEY.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    _CRYPTO_AVAILABLE = True
except ImportError:
    _TEST_PRIVATE_KEY_PEM = ""
    _CRYPTO_AVAILABLE = False


# ---------------------------------------------------------------------------
# Shared env-var defaults
# ---------------------------------------------------------------------------

_ENV_BASE = {
    "MALE_CF_DOMAIN": "d111male.cloudfront.net",
    "FEMALE_CF_DOMAIN": "d222female.cloudfront.net",
    "MALE_CF_KEY_PAIR_ID": "MALEKPID001",
    "FEMALE_CF_KEY_PAIR_ID": "FEMALEKPID002",
    "MALE_CF_SIGNING_KEY_SECRET": "knotify/dev/cf-signing-key-male",
    "FEMALE_CF_SIGNING_KEY_SECRET": "knotify/dev/cf-signing-key-female",
}


def _make_sm_client(pem: str = _TEST_PRIVATE_KEY_PEM) -> MagicMock:
    """Return a mock Secrets Manager client whose get_secret_value returns pem."""
    sm = MagicMock()
    sm.get_secret_value.return_value = {"SecretString": pem}
    return sm


# ---------------------------------------------------------------------------
# T1-T12 unit tests
# ---------------------------------------------------------------------------


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlReturnType(unittest.TestCase):
    """
    Given valid env vars and a mocked Secrets Manager,
    when sign_photo_url is called,
    then it returns a str.
    """

    def test_given_male_bucket_when_sign_then_returns_str(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                result = _sign_url.sign_photo_url("some/key/photo.jpg", "male")
        self.assertIsInstance(result, str)

    def test_given_female_bucket_when_sign_then_returns_str(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                result = _sign_url.sign_photo_url("some/key/photo.jpg", "female")
        self.assertIsInstance(result, str)


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlContainsDomain(unittest.TestCase):
    """
    Given valid env vars,
    when sign_photo_url is called with 'male',
    then the returned URL contains the male CloudFront domain.
    """

    def _sign(self, bucket_owner: str, key: str = "hash/Selfie/abc.jpg") -> str:
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                return _sign_url.sign_photo_url(key, bucket_owner)

    def test_male_url_contains_male_domain(self):
        url = self._sign("male")
        self.assertIn("d111male.cloudfront.net", url, f"URL was: {url}")

    def test_female_url_contains_female_domain(self):
        url = self._sign("female")
        self.assertIn("d222female.cloudfront.net", url, f"URL was: {url}")

    def test_male_url_does_not_contain_female_domain(self):
        url = self._sign("male")
        self.assertNotIn("d222female.cloudfront.net", url, f"URL was: {url}")

    def test_female_url_does_not_contain_male_domain(self):
        url = self._sign("female")
        self.assertNotIn("d111male.cloudfront.net", url, f"URL was: {url}")


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlContainsObjectKey(unittest.TestCase):
    """
    Given a specific object_key,
    when sign_photo_url is called,
    then the returned URL contains that object_key path.
    """

    def test_object_key_is_embedded_in_url(self):
        from knotify_obs import _sign_url

        object_key = "abc123/Selfie/unique-uuid.jpg"
        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                url = _sign_url.sign_photo_url(object_key, "male")
        # The object key appears in the URL path (URL-encoded or raw)
        self.assertIn("abc123", url, f"User hash not found in URL: {url}")
        self.assertIn("Selfie", url, f"Selfie prefix not found in URL: {url}")
        self.assertIn("unique-uuid.jpg", url, f"Filename not found in URL: {url}")


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlContainsSignedQueryParams(unittest.TestCase):
    """
    Given a signed CloudFront URL,
    when the query params are inspected,
    then Signature=, Key-Pair-Id=, and Expires= are all present.
    """

    def _sign(self, bucket_owner: str = "male") -> str:
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                return _sign_url.sign_photo_url("hash/Selfie/f.jpg", bucket_owner)

    def test_url_contains_signature_param(self):
        url = self._sign()
        self.assertIn("Signature=", url, f"'Signature=' not found in URL: {url}")

    def test_url_contains_key_pair_id_param(self):
        url = self._sign()
        self.assertIn("Key-Pair-Id=", url, f"'Key-Pair-Id=' not found in URL: {url}")

    def test_url_contains_expires_param(self):
        url = self._sign()
        self.assertIn("Expires=", url, f"'Expires=' not found in URL: {url}")

    def test_male_url_contains_male_key_pair_id(self):
        url = self._sign("male")
        self.assertIn("MALEKPID001", url, f"Male key pair ID not in URL: {url}")

    def test_female_url_contains_female_key_pair_id(self):
        url = self._sign("female")
        self.assertIn("FEMALEKPID002", url, f"Female key pair ID not in URL: {url}")


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlExpiryIs1Hour(unittest.TestCase):
    """
    Given a known 'now',
    when sign_photo_url is called,
    then the Expires= query param is now + 3600 seconds.
    """

    def test_expires_param_is_now_plus_3600(self):
        from knotify_obs import _sign_url
        from urllib.parse import urlparse, parse_qs

        # Fix 'now' to a known epoch: 2026-01-01 00:00:00 UTC
        fixed_now_epoch = 1767225600  # datetime(2026,1,1,0,0,0, tzinfo=timezone.utc)
        expected_expires = fixed_now_epoch + 3600

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_now_utc_epoch", return_value=fixed_now_epoch):
                with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                    url = _sign_url.sign_photo_url("hash/Selfie/f.jpg", "male")

        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        self.assertIn("Expires", qs, f"'Expires' not in query string of: {url}")
        actual_expires = int(qs["Expires"][0])
        self.assertEqual(
            actual_expires,
            expected_expires,
            f"Expected Expires={expected_expires}, got {actual_expires}",
        )


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlSecretsManagerCalls(unittest.TestCase):
    """
    Given valid env vars,
    when sign_photo_url is called,
    then Secrets Manager get_secret_value is called with the correct secret name.
    """

    def test_male_uses_male_signing_key_secret(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                _sign_url.sign_photo_url("key.jpg", "male")

        sm.get_secret_value.assert_called_once_with(SecretId="knotify/dev/cf-signing-key-male")

    def test_female_uses_female_signing_key_secret(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                _sign_url.sign_photo_url("key.jpg", "female")

        sm.get_secret_value.assert_called_once_with(SecretId="knotify/dev/cf-signing-key-female")


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlInvalidBucketOwner(unittest.TestCase):
    """
    Given an unknown bucket_owner value,
    when sign_photo_url is called,
    then ValueError is raised.
    """

    def test_unknown_bucket_owner_raises_value_error(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                with self.assertRaises(ValueError):
                    _sign_url.sign_photo_url("key.jpg", "other")  # type: ignore[arg-type]

    def test_empty_string_bucket_owner_raises_value_error(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                with self.assertRaises(ValueError):
                    _sign_url.sign_photo_url("key.jpg", "")  # type: ignore[arg-type]


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography package not installed")
class TestSignPhotoUrlUsesHttps(unittest.TestCase):
    """
    Given a signed URL,
    when the scheme is inspected,
    then the URL uses https://.
    """

    def test_url_scheme_is_https(self):
        from knotify_obs import _sign_url

        sm = _make_sm_client()
        with patch.dict(os.environ, _ENV_BASE):
            with patch.object(_sign_url, "_get_sm_client", return_value=sm):
                url = _sign_url.sign_photo_url("hash/Selfie/f.jpg", "male")

        self.assertTrue(url.startswith("https://"), f"URL does not start with https://: {url}")


if __name__ == "__main__":
    unittest.main()
