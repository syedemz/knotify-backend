"""
Integration tests for story 15.F2.2 — notifications read endpoints.

Covers:
  IT-F2.2-1  Empty result for a new user (no rows in Notifications table).
  IT-F2.2-2  GET returns newest 10 when 15 notifications exist (default limit).
  IT-F2.2-3  GET with ?limit=5 returns exactly 5 rows.
  IT-F2.2-4  ?limit=0 is clamped to 1 → returns 1 row.
  IT-F2.2-5  ?limit=100 is clamped to 50 → returns at most 50 rows (seeded 15).
  IT-F2.2-6  POST mark-all-read sets read_at on all unread rows.
  IT-F2.2-7  Second POST mark-all-read returns {marked: 0} (idempotent).

Test environment:
  - Live dev Notifications DynamoDB table.
  - Direct boto3 DynamoDB writes are used to seed notification rows — no
    friends Lambda call needed.
  - HTTP requests hit the live CloudFront → API Gateway → Lambda chain.

Required env vars (all skip-gated if absent):
  AWS_REGION
  TABLE_NOTIFICATIONS        (optional — defaults to "Notifications")
  DISTRIBUTION_DOMAIN_NAME   — CloudFront FQDN for the dev API
  KNOTIFY_RUN_INTEGRATION    — set to "1" to opt-in to live AWS calls

The env-var guard pattern is identical to other integration tests in this suite
(e.g. test_notifications_publisher.py, test_deck_shuffle.py).

Run:
    KNOTIFY_RUN_INTEGRATION=1 pytest \\
        infrastructure/src/tests/integration/test_notifications_read.py -v -m integration

Skip without live AWS access:
    pytest -m "not integration"
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone

import pytest

# ---------------------------------------------------------------------------
# skip-gate
# ---------------------------------------------------------------------------

pytestmark = pytest.mark.integration

_RUN_INTEGRATION = os.environ.get("KNOTIFY_RUN_INTEGRATION") == "1"

# Skip the entire module if KNOTIFY_RUN_INTEGRATION is not set.
# This mirrors the pattern used in test_notifications_publisher.py.
if not _RUN_INTEGRATION:
    pytest.skip(
        "KNOTIFY_RUN_INTEGRATION=1 not set — skipping live DynamoDB integration tests",
        allow_module_level=True,
    )

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_TABLE = os.environ.get("TABLE_NOTIFICATIONS", "Notifications")
_REGION = os.environ.get("AWS_REGION", "eu-central-1")


def _require_env(name: str) -> str:
    """Skip the test if the env var is absent (matches conftest.py pattern)."""
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured."
        )
    return value


def _now_sk(offset_seconds: int = 0) -> str:
    """Return a sort-key-compatible ISO timestamp with an optional offset."""
    ts = datetime.fromtimestamp(
        time.time() + offset_seconds, tz=timezone.utc
    )
    return ts.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _seed_notification(dynamo_client, *, user_id: str, index: int) -> dict:
    """
    Write one notification row to DynamoDB.

    Returns the DynamoDB item dict (wire format) so callers can record
    inserted keys for teardown.
    """
    n_id = str(uuid.uuid4())
    # Use a fixed reference timestamp and vary by index so SK ordering is deterministic.
    sk = f"2026-01-01T00:{index:02d}:00.000Z#{n_id}"
    item = {
        "user_id":                    {"S": user_id},
        "created_at_notification_id": {"S": sk},
        "notification_id":            {"S": n_id},
        "type":                       {"S": "friend_request_received"},
        "payload":                    {"S": json.dumps({"from_user_id": "seed_user"})},
        # TTL: 1 day from now so stale test data is auto-reaped even if teardown fails
        "ttl":                        {"N": str(int(time.time()) + 86400)},
    }
    dynamo_client.put_item(TableName=_TABLE, Item=item)
    return item


def _delete_notifications(dynamo_client, *, user_id: str, items: list[dict]) -> None:
    """Delete all seeded items — called in teardown."""
    for item in items:
        try:
            dynamo_client.delete_item(
                TableName=_TABLE,
                Key={
                    "user_id":                    item["user_id"],
                    "created_at_notification_id": item["created_at_notification_id"],
                },
            )
        except Exception as exc:  # noqa: BLE001 — teardown must not raise
            print(f"WARN: teardown failed to delete {item!r}: {exc}")


def _api_get(session, base_url: str, id_token: str, *, limit: str | None = None) -> object:
    """Call GET /v1/notifications via the live API."""
    url = f"{base_url}/v1/notifications"
    params = {}
    if limit is not None:
        params["limit"] = limit
    headers = {
        "Authorization": f"Bearer {id_token}",
        "Content-Type": "application/json",
    }
    return session.get(url, headers=headers, params=params, timeout=15)


def _api_mark_all_read(session, base_url: str, id_token: str) -> object:
    """Call POST /v1/notifications/mark-all-read via the live API."""
    url = f"{base_url}/v1/notifications/mark-all-read"
    headers = {
        "Authorization": f"Bearer {id_token}",
        "Content-Type": "application/json",
    }
    return session.post(url, headers=headers, timeout=15)


# ---------------------------------------------------------------------------
# Shared DynamoDB fixture
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def dynamo():
    """Return a module-scoped boto3 DynamoDB client."""
    try:
        import boto3
    except ImportError:
        pytest.skip("boto3 not installed — live AWS environment required")
    return boto3.client("dynamodb", region_name=_REGION)


# ---------------------------------------------------------------------------
# IT-F2.2-1  Empty result for a new user
# ---------------------------------------------------------------------------

class TestGetNotificationsEmptyUser:
    """IT-F2.2-1: a user with no notifications gets an empty list."""

    def test_given_new_user_then_get_returns_empty_list(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        GET /v1/notifications for a user with no rows in the Notifications table
        must return 200 with an empty JSON array.
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]
        user_id = completed_profile_user["sub"]

        # Ensure no stale notifications exist for this user (new test user, so this
        # should already be empty, but guard anyway).
        query_resp = dynamo.query(
            TableName=_TABLE,
            KeyConditionExpression="user_id = :uid",
            ExpressionAttributeValues={":uid": {"S": user_id}},
        )
        stale = query_resp.get("Items", [])
        _delete_notifications(dynamo, user_id=user_id, items=stale)

        session = http_requests.Session()
        response = _api_get(session, base_url, id_token)

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text!r}"
        )
        body = response.json()
        assert body == [], f"Expected empty list for new user, got {body!r}"


# ---------------------------------------------------------------------------
# IT-F2.2-2  Default limit=10 returns newest 10 of 15 rows
# IT-F2.2-3  limit=5 returns 5 rows
# IT-F2.2-4  limit=0 clamped to 1
# IT-F2.2-5  limit=100 clamped to 50 (returns all 15 since we seeded 15)
# ---------------------------------------------------------------------------

class TestGetNotificationsLimit:
    """IT-F2.2-2 through IT-F2.2-5: limit semantics and clamping."""

    @pytest.fixture(autouse=True)
    def _seed_and_teardown(self, dynamo, completed_profile_user):
        """Seed 15 notifications and tear them down after each test."""
        user_id = completed_profile_user["sub"]
        self._seeded_items: list[dict] = []
        try:
            for i in range(15):
                item = _seed_notification(dynamo, user_id=user_id, index=i)
                self._seeded_items.append(item)
            yield
        finally:
            _delete_notifications(dynamo, user_id=user_id, items=self._seeded_items)

    def test_given_15_rows_then_default_get_returns_10(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        IT-F2.2-2: GET /v1/notifications with no ?limit= must return exactly
        10 rows (the default) when 15 exist.
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]

        session = http_requests.Session()
        response = _api_get(session, base_url, id_token)

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text!r}"
        )
        body = response.json()
        assert isinstance(body, list), f"Expected list, got {type(body)}"
        assert len(body) == 10, (
            f"Expected 10 rows with default limit and 15 seeded; got {len(body)}"
        )

    def test_given_15_rows_then_limit_5_returns_5(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        IT-F2.2-3: GET /v1/notifications?limit=5 must return exactly 5 rows.
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]

        session = http_requests.Session()
        response = _api_get(session, base_url, id_token, limit="5")

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text!r}"
        )
        body = response.json()
        assert len(body) == 5, (
            f"Expected 5 rows with limit=5 and 15 seeded; got {len(body)}"
        )

    def test_given_limit_zero_then_clamped_to_1(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        IT-F2.2-4: GET /v1/notifications?limit=0 must be clamped to 1.
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]

        session = http_requests.Session()
        response = _api_get(session, base_url, id_token, limit="0")

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text!r}"
        )
        body = response.json()
        assert len(body) == 1, (
            f"Expected 1 row with limit=0 clamped to 1; got {len(body)}"
        )

    def test_given_limit_100_then_clamped_to_50(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        IT-F2.2-5: GET /v1/notifications?limit=100 must be clamped to 50.
        With only 15 rows seeded, the result is 15 (all rows, not 50).
        The key assertion is that the status is 200 and no more than 50 rows
        are returned (and all 15 seeded rows are present).
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]

        session = http_requests.Session()
        response = _api_get(session, base_url, id_token, limit="100")

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text!r}"
        )
        body = response.json()
        assert len(body) <= 50, (
            f"limit=100 must be clamped to 50; got {len(body)} rows"
        )
        # With 15 seeded and limit clamped to 50, all 15 should be returned.
        assert len(body) == 15, (
            f"Expected all 15 seeded rows with limit=100 clamped to 50; got {len(body)}"
        )


# ---------------------------------------------------------------------------
# IT-F2.2-6  mark-all-read sets read_at on all unread rows
# IT-F2.2-7  Second call returns {marked: 0} (idempotent)
# ---------------------------------------------------------------------------

class TestMarkAllRead:
    """IT-F2.2-6 and IT-F2.2-7: mark-all-read behaviour and idempotency."""

    @pytest.fixture(autouse=True)
    def _seed_and_teardown(self, dynamo, completed_profile_user):
        """Seed 5 unread notifications and tear them down after each test."""
        user_id = completed_profile_user["sub"]
        self._seeded_items: list[dict] = []
        try:
            for i in range(5):
                item = _seed_notification(dynamo, user_id=user_id, index=i)
                self._seeded_items.append(item)
            yield
        finally:
            _delete_notifications(dynamo, user_id=user_id, items=self._seeded_items)

    def test_given_unread_rows_then_mark_all_read_sets_read_at(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        IT-F2.2-6: POST /v1/notifications/mark-all-read must:
          - Return 200 {"marked": 5}
          - Set read_at on all 5 seeded rows in DynamoDB
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]
        user_id = completed_profile_user["sub"]

        session = http_requests.Session()
        response = _api_mark_all_read(session, base_url, id_token)

        assert response.status_code == 200, (
            f"Expected 200, got {response.status_code}: {response.text!r}"
        )
        body = response.json()
        assert body.get("marked") == 5, (
            f"Expected {{marked: 5}}, got {body!r}"
        )

        # Verify read_at is now set on all seeded rows via direct DynamoDB read.
        for item in self._seeded_items:
            sk = item["created_at_notification_id"]["S"]
            get_resp = dynamo.get_item(
                TableName=_TABLE,
                Key={
                    "user_id":                    {"S": user_id},
                    "created_at_notification_id": {"S": sk},
                },
            )
            row = get_resp.get("Item", {})
            assert "read_at" in row, (
                f"Expected read_at to be set on row SK={sk!r}; "
                f"got attributes: {sorted(row.keys())!r}"
            )
            assert row["read_at"].get("S"), (
                f"Expected non-empty read_at.S on row SK={sk!r}; got {row['read_at']!r}"
            )

    def test_given_all_read_then_second_mark_returns_marked_zero(
        self,
        dynamo,
        completed_profile_user,
    ):
        """
        IT-F2.2-7: A second POST /v1/notifications/mark-all-read must return
        {"marked": 0} when all rows are already read (idempotent).
        """
        try:
            import requests as http_requests
        except ImportError:
            pytest.skip("requests not installed")

        distribution_domain = _require_env("DISTRIBUTION_DOMAIN_NAME")
        base_url = f"https://{distribution_domain}"
        id_token = completed_profile_user["id_token"]

        session = http_requests.Session()

        # First call — marks all 5 unread rows.
        first_response = _api_mark_all_read(session, base_url, id_token)
        assert first_response.status_code == 200, (
            f"First mark-all-read: Expected 200, got {first_response.status_code}: "
            f"{first_response.text!r}"
        )
        first_body = first_response.json()
        assert first_body.get("marked") == 5, (
            f"First call expected {{marked: 5}}, got {first_body!r}"
        )

        # Second call — all rows now have read_at; UnreadIndex has no entries for user.
        second_response = _api_mark_all_read(session, base_url, id_token)
        assert second_response.status_code == 200, (
            f"Second mark-all-read: Expected 200, got {second_response.status_code}: "
            f"{second_response.text!r}"
        )
        second_body = second_response.json()
        assert second_body == {"marked": 0}, (
            f"Second mark-all-read must return {{marked: 0}}; got {second_body!r}"
        )
