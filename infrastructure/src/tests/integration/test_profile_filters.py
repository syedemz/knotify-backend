"""
Integration tests for GET /v1/profile/filters and PATCH /v1/profile/filters.

Story 15.F5.2.

These tests run against the live dev AWS environment and require:
  - All standard integration env vars (COGNITO_USER_POOL_ID, COGNITO_INTEGRATION_TEST_CLIENT_ID,
    AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN, AWS_REGION)
  - DISTRIBUTION_DOMAIN_NAME and EDGE_SECRET
  - The knotify-profile Lambda deployed with the story 15.F5.2 filters routes

Test coverage (story 15.F5.2 acceptance criteria):
  IT-F5.2-1  GET /v1/profile/filters — happy path, returns three columns.
  IT-F5.2-2  PATCH /v1/profile/filters — happy path round-trip; subsequent GET reflects updates.
  IT-F5.2-3  PATCH validation — age_min below 23 → 400 invalid_filter age_range.
  IT-F5.2-4  PATCH validation — age_max above 65 → 400 invalid_filter age_range.
  IT-F5.2-5  PATCH validation — age_min > age_max → 400 invalid_filter age_range.
  IT-F5.2-6  PATCH validation — 4 professional_categories → 400 invalid_filter.
  IT-F5.2-7  PATCH validation — 4 inbound_profession_filter_values → 400 invalid_filter.
  IT-F5.2-8  PATCH validation — invalid religion enum → 400 invalid_filter_value.
  IT-F5.2-9  PATCH validation — invalid country code → 400 invalid_filter_value.
  IT-F5.2-10 Idempotent PATCH — same body twice returns 200 both times.

Run:
    pytest infrastructure/src/tests/integration/test_profile_filters.py -v -m integration

Skip if live env is not configured:
    pytest -m "not integration"
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Env helper
# ---------------------------------------------------------------------------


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


def _get_filters(*, distribution_domain: str, access_token: str, edge_secret: str):
    """Call GET /v1/profile/filters and return (status_code, body_dict)."""
    import requests

    resp = requests.get(
        f"https://{distribution_domain}/v1/profile/filters",
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-knotify-edge-secret": edge_secret,
        },
        timeout=30,
    )
    return resp.status_code, _safe_json(resp)


def _patch_filters(
    *,
    distribution_domain: str,
    access_token: str,
    edge_secret: str,
    body: dict,
):
    """Call PATCH /v1/profile/filters and return (status_code, body_dict)."""
    import requests

    resp = requests.patch(
        f"https://{distribution_domain}/v1/profile/filters",
        json=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
        timeout=30,
    )
    return resp.status_code, _safe_json(resp)


def _safe_json(resp) -> dict:
    try:
        return resp.json()
    except Exception:
        return {"raw": resp.text}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetProfileFilters:
    """IT-F5.2-1: GET /v1/profile/filters returns the three filter columns."""

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_authenticated_user_when_get_filters_then_returns_three_columns(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _get_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )

        assert status == 200, f"Expected 200, got {status} body={body!r}"
        assert "deck_filter_preferences" in body, f"Missing key in {body!r}"
        assert "inbound_profession_filter_enabled" in body, f"Missing key in {body!r}"
        assert "inbound_profession_filter_values" in body, f"Missing key in {body!r}"
        # On a fresh user the defaults are empty / false
        assert isinstance(body["deck_filter_preferences"], dict)
        assert isinstance(body["inbound_profession_filter_enabled"], bool)
        assert isinstance(body["inbound_profession_filter_values"], list)


class TestPatchProfileFiltersHappyPath:
    """IT-F5.2-2: PATCH round-trip — stored values are reflected by subsequent GET."""

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_valid_patch_body_when_patch_then_get_reflects_updated_values(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        new_prefs = {
            "age_min": 25,
            "age_max": 45,
            "religions": ["Islam"],
            "sects": ["Sunni"],
            "countries": ["GB"],
            "districts": ["Srinagar"],
            "min_education_level": "Graduate And Above",
            "marital_statuses": ["Never Married"],
            "professional_categories": ["Healthcare"],
        }
        patch_body = {
            "deck_filter_preferences": new_prefs,
            "inbound_profession_filter_enabled": True,
            "inbound_profession_filter_values": ["Healthcare"],
        }

        patch_status, patch_resp = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body=patch_body,
        )
        assert patch_status == 200, f"PATCH failed: {patch_status} body={patch_resp!r}"

        # Verify via GET
        get_status, get_body = _get_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert get_status == 200
        assert get_body["deck_filter_preferences"]["age_min"] == 25
        assert get_body["deck_filter_preferences"]["age_max"] == 45
        assert get_body["inbound_profession_filter_enabled"] is True
        assert get_body["inbound_profession_filter_values"] == ["Healthcare"]


class TestPatchProfileFiltersValidation:
    """IT-F5.2-3 to IT-F5.2-9: validation error branches all return 400."""

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_age_min_below_23_when_patch_then_400_age_range(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"deck_filter_preferences": {"age_min": 20, "age_max": 50}},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "invalid_filter"
        assert body.get("field") == "age_range"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_age_max_above_65_when_patch_then_400_age_range(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"deck_filter_preferences": {"age_min": 25, "age_max": 70}},
        )

        assert status == 400
        assert body.get("code") == "invalid_filter"
        assert body.get("field") == "age_range"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_age_min_greater_than_age_max_when_patch_then_400_age_range(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"deck_filter_preferences": {"age_min": 50, "age_max": 30}},
        )

        assert status == 400
        assert body.get("code") == "invalid_filter"
        assert body.get("field") == "age_range"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_4_professional_categories_when_patch_then_400_invalid_filter(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={
                "deck_filter_preferences": {
                    "professional_categories": [
                        "Healthcare", "Engineering", "Finance", "Law"
                    ]
                }
            },
        )

        assert status == 400
        assert body.get("code") == "invalid_filter"
        assert body.get("field") == "professional_categories"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_4_inbound_profession_values_when_patch_then_400_invalid_filter(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={
                "inbound_profession_filter_values": [
                    "Healthcare", "Engineering", "Finance", "Law"
                ]
            },
        )

        assert status == 400
        assert body.get("code") == "invalid_filter"
        assert body.get("field") == "inbound_profession_filter_values"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_invalid_religion_enum_when_patch_then_400_invalid_filter_value(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"deck_filter_preferences": {"religions": ["Jediism"]}},
        )

        assert status == 400
        assert body.get("code") == "invalid_filter_value"
        assert body.get("field") == "religions"
        assert body.get("value") == "Jediism"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_invalid_country_code_when_patch_then_400_invalid_filter_value(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_filters(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"deck_filter_preferences": {"countries": ["GB", "NOTACODE"]}},
        )

        assert status == 400
        assert body.get("code") == "invalid_filter_value"
        assert body.get("field") == "countries"
        assert body.get("value") == "NOTACODE"


class TestPatchProfileFiltersIdempotent:
    """IT-F5.2-10: Idempotent — sending same body twice returns 200 both times."""

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_same_valid_patch_body_sent_twice_then_200_both_times(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        body = {
            "deck_filter_preferences": {
                "age_min": 25,
                "age_max": 55,
                "religions": ["Islam"],
            },
            "inbound_profession_filter_enabled": False,
            "inbound_profession_filter_values": [],
        }

        for attempt in range(1, 3):
            status, resp_body = _patch_filters(
                distribution_domain=domain,
                access_token=completed_profile_user["access_token"],
                edge_secret=edge_secret,
                body=body,
            )
            assert status == 200, (
                f"Attempt {attempt}: Expected 200 on idempotent PATCH, "
                f"got {status} body={resp_body!r}"
            )
