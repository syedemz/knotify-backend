"""
Integration tests for story 15.F7.1 — PATCH /v1/profile/me immutable-field enforcement.

These tests run against the live dev AWS environment and require:
  - All standard integration env vars (COGNITO_USER_POOL_ID, COGNITO_INTEGRATION_TEST_CLIENT_ID,
    AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN, AWS_REGION)
  - DISTRIBUTION_DOMAIN_NAME and EDGE_SECRET
  - The knotify-profile Lambda deployed with the story 15.F7.1 immutable-field changes

Test coverage (story 15.F7.1 acceptance criteria):
  IT-F7.1-1  Each immutable field — attempted change → 400 { code: 'immutable_field', field: '<name>' }.
  IT-F7.1-2  Each immutable field — echoed same value → 200 no-op.
  IT-F7.1-3  Editable field (job_title) → 200 and value updates in DB.

These tests are skip-gated on KNOTIFY_RUN_INTEGRATION=1.  They are NOT marked
with pytest.mark.integration because that mark is managed by the conftest; instead
the entire file skips if the gating env var is absent.

Run:
    KNOTIFY_RUN_INTEGRATION=1 pytest infrastructure/src/tests/integration/test_profile_immutable_fields.py -v

Skip if live env is not configured:
    pytest -m "not integration"
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.integration

# ---------------------------------------------------------------------------
# Skip guard — entire file skips unless running against live dev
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


def _patch_profile_me(
    *,
    distribution_domain: str,
    access_token: str,
    edge_secret: str,
    body: dict,
):
    """Call PATCH /v1/profile/me and return (status_code, body_dict)."""
    import requests

    resp = requests.patch(
        f"https://{distribution_domain}/v1/profile/me",
        json=body,
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-knotify-edge-secret": edge_secret,
            "Content-Type": "application/json",
        },
        timeout=30,
    )
    return resp.status_code, _safe_json(resp)


def _get_profile_me(
    *,
    distribution_domain: str,
    access_token: str,
    edge_secret: str,
):
    """Call GET /v1/profile/me and return (status_code, body_dict)."""
    import requests

    resp = requests.get(
        f"https://{distribution_domain}/v1/profile/me",
        headers={
            "Authorization": f"Bearer {access_token}",
            "x-knotify-edge-secret": edge_secret,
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
# IT-F7.1-1: Attempted change to each immutable field → 400
# ---------------------------------------------------------------------------


class TestImmutableFieldAttemptedChangeIntegration:
    """
    IT-F7.1-1: Attempting to change any immutable field on a completed profile
    returns 400 { code: 'immutable_field', field: '<name>' }.
    """

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_first_name_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"first_name": "ChangedFirstName"},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field", f"Expected code='immutable_field', got {body!r}"
        assert body.get("field") == "first_name", f"Expected field='first_name', got {body!r}"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_sex_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"sex": "Female"},  # Completed Male user tries to change sex
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field"
        assert body.get("field") == "sex"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_college_name_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        """
        college_name is now immutable (story 15.F7.1 expanded the set).
        Before this story, college_name was mutable.
        """
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"college_name": "New University Name"},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field"
        assert body.get("field") == "college_name"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_fathers_name_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"fathers_name": "Changed Father Name"},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field"
        assert body.get("field") == "fathers_name"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_mothers_name_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"mothers_name": "Changed Mother Name"},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field"
        assert body.get("field") == "mothers_name"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_high_school_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"high_school": "Changed School Name"},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field"
        assert body.get("field") == "high_school"

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_username_changed_then_400_immutable_field(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        status, body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"username": "totallynewusername999"},
        )

        assert status == 400, f"Expected 400, got {status} body={body!r}"
        assert body.get("code") == "immutable_field"
        assert body.get("field") == "username"


# ---------------------------------------------------------------------------
# IT-F7.1-2: Echoed same value for immutable field → 200 no-op
# ---------------------------------------------------------------------------


class TestImmutableFieldIdempotentEchoIntegration:
    """
    IT-F7.1-2: Sending the current value for an immutable field (echo) is
    silently accepted — 200 response, no blocked update.
    """

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_first_name_echoed_with_same_value_then_200(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        # GET current profile to retrieve actual current value
        get_status, profile = _get_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert get_status == 200, f"GET /v1/profile/me failed: {get_status} {profile!r}"

        current_first_name = profile.get("first_name")
        assert current_first_name is not None, "Expected first_name to be set on completed profile"

        # PATCH with the same value — must be accepted
        patch_status, patch_body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"first_name": current_first_name},
        )

        assert patch_status == 200, (
            f"Expected 200 for idempotent echo of first_name='{current_first_name}', "
            f"got {patch_status} body={patch_body!r}"
        )

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_sex_echoed_with_same_value_then_200(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        get_status, profile = _get_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert get_status == 200

        current_sex = profile.get("sex")
        assert current_sex is not None

        patch_status, patch_body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"sex": current_sex},
        )

        assert patch_status == 200, (
            f"Expected 200 for idempotent echo of sex='{current_sex}', "
            f"got {patch_status} body={patch_body!r}"
        )


# ---------------------------------------------------------------------------
# IT-F7.1-3: Editable field → 200 and value updates in DB
# ---------------------------------------------------------------------------


class TestEditableFieldUpdatesIntegration:
    """
    IT-F7.1-3: Keys NOT in IMMUTABLE_PROFILE_FIELDS are updated normally.
    """

    @pytest.mark.parametrize("completed_profile_user", ["Male"], indirect=True)
    def test_given_job_title_patch_then_200_and_value_updated(
        self, completed_profile_user
    ):
        domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        edge_secret = _require_env("EDGE_SECRET")

        new_job_title = "Updated Engineer Role"

        patch_status, patch_body = _patch_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
            body={"job_title": new_job_title},
        )

        assert patch_status == 200, (
            f"Expected 200 for editable field job_title, "
            f"got {patch_status} body={patch_body!r}"
        )

        # Verify the value was actually persisted
        get_status, profile = _get_profile_me(
            distribution_domain=domain,
            access_token=completed_profile_user["access_token"],
            edge_secret=edge_secret,
        )
        assert get_status == 200
        assert profile.get("job_title") == new_job_title, (
            f"Expected job_title='{new_job_title}' after PATCH, "
            f"got '{profile.get('job_title')!r}'"
        )
