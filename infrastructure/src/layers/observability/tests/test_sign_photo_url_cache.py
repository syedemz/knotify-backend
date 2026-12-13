"""
Signer cache tests (story 16.F2.6).

A 20-card deck signs 40 URLs (thumb + card per card); the private key must be
fetched from Secrets Manager and parsed at most once per key, not per URL.
"""

from __future__ import annotations

import os
import time
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

from knotify_obs import _sign_url  # noqa: E402

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PEM = _KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.TraditionalOpenSSL,
    serialization.NoEncryption(),
).decode()

_ENV = {
    "MALE_CF_DOMAIN": "d111male.cloudfront.net",
    "FEMALE_CF_DOMAIN": "d222female.cloudfront.net",
    "MALE_CF_KEY_PAIR_ID": "MALEKPID001",
    "FEMALE_CF_KEY_PAIR_ID": "FEMALEKPID002",
    "MALE_CF_SIGNING_KEY_SECRET": "knotify/dev/cf-signing-key-male",
    "FEMALE_CF_SIGNING_KEY_SECRET": "knotify/dev/cf-signing-key-female",
}


def _sm() -> MagicMock:
    sm = MagicMock()
    sm.get_secret_value.return_value = {"SecretString": _PEM}
    return sm


def test_twenty_card_deck_makes_one_secrets_manager_call_per_key():
    sm = _sm()
    with patch.dict(os.environ, _ENV), patch.object(_sign_url, "_get_sm_client", return_value=sm):
        for card in range(20):
            for size in ("thumb", "card"):
                _sign_url.sign_photo_url(f"h{card}/MainProfilePic/p/blur_{size}.webp", "female")
    assert sm.get_secret_value.call_count == 1


def test_each_distribution_key_is_fetched_once():
    sm = _sm()
    with patch.dict(os.environ, _ENV), patch.object(_sign_url, "_get_sm_client", return_value=sm):
        for _ in range(5):
            _sign_url.sign_photo_url("a/b.webp", "male")
            _sign_url.sign_photo_url("a/b.webp", "female")
    assert sm.get_secret_value.call_count == 2
    secrets = {c.kwargs["SecretId"] for c in sm.get_secret_value.call_args_list}
    assert secrets == {_ENV["MALE_CF_SIGNING_KEY_SECRET"], _ENV["FEMALE_CF_SIGNING_KEY_SECRET"]}


def test_failed_secret_fetch_is_not_cached():
    sm = MagicMock()
    sm.get_secret_value.side_effect = [RuntimeError("throttled"), {"SecretString": _PEM}]
    with patch.dict(os.environ, _ENV), patch.object(_sign_url, "_get_sm_client", return_value=sm):
        with pytest.raises(RuntimeError):
            _sign_url.sign_photo_url("a/b.webp", "male")
        assert "Signature=" in _sign_url.sign_photo_url("a/b.webp", "male")
    assert sm.get_secret_value.call_count == 2


def test_explicit_expiry_is_used_and_signing_is_deterministic():
    sm = _sm()
    with patch.dict(os.environ, _ENV), patch.object(_sign_url, "_get_sm_client", return_value=sm):
        first = _sign_url.sign_photo_url("a/b.webp", "male", expires_epoch=1_800_000_000)
        second = _sign_url.sign_photo_url("a/b.webp", "male", expires_epoch=1_800_000_000)
    assert "Expires=1800000000" in first
    assert first == second  # same path + same expiry = same URL, so caches can reuse it


def test_default_expiry_is_still_one_hour():
    sm = _sm()
    with patch.dict(os.environ, _ENV), patch.object(_sign_url, "_get_sm_client", return_value=sm):
        url = _sign_url.sign_photo_url("a/b.webp", "male")
    expires = int(url.split("Expires=")[1].split("&")[0])
    assert abs(expires - (int(time.time()) + 3600)) <= 5


def test_signing_time_for_a_twenty_card_deck_is_measured():
    """Prints the timings recorded in the PRD and context; asserts a loose ceiling."""
    sm = _sm()
    keys = [f"h{c}/MainProfilePic/p/blur_{s}.webp" for c in range(20) for s in ("thumb", "card")]
    with patch.dict(os.environ, _ENV), patch.object(_sign_url, "_get_sm_client", return_value=sm):
        started = time.perf_counter()
        for key in keys:
            _sign_url.sign_photo_url(key, "female", expires_epoch=1_800_000_000)
        cold = time.perf_counter() - started  # includes the one key parse
        started = time.perf_counter()
        for key in keys:
            _sign_url.sign_photo_url(key, "female", expires_epoch=1_800_000_000)
        warm = time.perf_counter() - started
    print(f"\nSIGNING 20 cards x 2 sizes = {len(keys)} URLs: cold {cold * 1000:.1f} ms, warm {warm * 1000:.1f} ms")
    assert warm < 1.0
