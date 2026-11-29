"""
Integration tests for Chat message pagination contract-lock (story 15.F3.2).

These tests run against the live dev AWS environment: a real DynamoDB for the
ChatMessages, ChatRooms, and ChatRoomMembership tables.  They drive the
chat_resolver handler in-process with a real DynamoDB client, mirroring the
deployed Lambda runtime — same pattern as test_chatQueries.py.

Required environment variables (all missing → test is SKIPPED):
  AWS_REGION            — e.g. eu-central-1
  DYNAMODB_ENDPOINT_URL — optional; set to a LocalStack/mock URL for local
                          runs; omit to hit real AWS DynamoDB

Acceptance criteria covered (story 15.F3.2):
  IT-15.F3.2-1  First page: messagesByChatRoom(roomId, limit=20) returns
                exactly 20 messages, newest first (messages 55..36),
                nextToken is non-null.
  IT-15.F3.2-2  Second page: messagesByChatRoom(roomId, limit=30,
                nextToken=<prev>) returns exactly 30 messages (messages
                35..6), nextToken is non-null.
  IT-15.F3.2-3  Third page: messagesByChatRoom(roomId, limit=30,
                nextToken=<prev>) returns exactly 5 messages (messages
                5..1), nextToken is null/empty (no more pages).

Run:
    pytest infrastructure/src/tests/integration/test_chat_pagination.py -v

Skip if live env is not configured:
    pytest -m "not integration"
"""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List

import pytest

# ---------------------------------------------------------------------------
# Marker
# ---------------------------------------------------------------------------

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Environment helpers
# ---------------------------------------------------------------------------


def _require_env(name: str) -> str:
    """Skip test (not error) when required env var is absent."""
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured."
        )
    return value


# ---------------------------------------------------------------------------
# DynamoDB helpers
# ---------------------------------------------------------------------------


def _dynamodb_client():
    """Return a boto3 DynamoDB client, optionally pointed at a local mock."""
    import boto3

    region = _require_env("AWS_REGION")
    endpoint_url = os.environ.get("DYNAMODB_ENDPOINT_URL")
    kwargs: Dict[str, Any] = {"region_name": region}
    if endpoint_url:
        kwargs["endpoint_url"] = endpoint_url
    return boto3.client("dynamodb", **kwargs)


def _compute_room_id(user_a: str, user_b: str) -> str:
    lo, hi = min(user_a, user_b), max(user_a, user_b)
    return hashlib.sha256(f"{lo}:{hi}".encode()).hexdigest()


def _seed_chat_room(ddb, user_a_id: str, user_b_id: str) -> str:
    """Seed ChatRooms + two ChatRoomMembership rows.  Returns room_id."""
    room_id = _compute_room_id(user_a_id, user_b_id)
    ddb.put_item(
        TableName="ChatRooms",
        Item={
            "room_id": {"S": room_id},
            "user_a": {"S": min(user_a_id, user_b_id)},
            "user_b": {"S": max(user_a_id, user_b_id)},
            "status": {"S": "active"},
            "friendship_active": {"BOOL": True},
        },
    )
    for uid in (user_a_id, user_b_id):
        ddb.put_item(
            TableName="ChatRoomMembership",
            Item={
                "user_id": {"S": uid},
                "room_id": {"S": room_id},
            },
        )
    return room_id


def _seed_message(
    ddb,
    room_id: str,
    sender_id: str,
    message_number: int,
    timestamp: str,
    ulid_suffix: str,
) -> str:
    """Seed a single ChatMessages row.

    The SK (created_at_message_id) must use the same attribute name as the
    DynamoDB table definition (range_key = "created_at_message_id" in
    infrastructure/modules/dynamodb/main.tf).

    Args:
        ddb:            Boto3 DynamoDB client.
        room_id:        ChatRooms PK.
        sender_id:      UUID of the sender.
        message_number: Human-readable ordinal for assertion labels (1 = oldest).
        timestamp:      ISO-8601 UTC timestamp string.
        ulid_suffix:    Deterministic suffix appended after '#' so the SK is
                        unique and lexicographically ordered with the timestamp.

    Returns:
        The full SK value: "<timestamp>#<ulid_suffix>".
    """
    sk = f"{timestamp}#{ulid_suffix}"
    ddb.put_item(
        TableName="ChatMessages",
        Item={
            "room_id": {"S": room_id},
            "created_at_message_id": {"S": sk},
            "sender_id": {"S": sender_id},
            "content": {"S": f"message {message_number}"},
            "content_type": {"S": "text"},
            "delivered_at": {"S": timestamp},
        },
    )
    return sk


def _delete_chat_room(ddb, room_id: str) -> None:
    try:
        ddb.delete_item(
            TableName="ChatRooms",
            Key={"room_id": {"S": room_id}},
        )
    except Exception:
        pass


def _delete_membership(ddb, user_id: str, room_id: str) -> None:
    try:
        ddb.delete_item(
            TableName="ChatRoomMembership",
            Key={"user_id": {"S": user_id}, "room_id": {"S": room_id}},
        )
    except Exception:
        pass


def _delete_message(ddb, room_id: str, sk: str) -> None:
    try:
        ddb.delete_item(
            TableName="ChatMessages",
            Key={"room_id": {"S": room_id}, "created_at_message_id": {"S": sk}},
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Handler loader (in-process, uses real layers)
# ---------------------------------------------------------------------------


def _load_handler_module():
    """Import the chat_resolver handler with real knotify_obs and knotify_db layers."""
    import importlib.util
    import sys

    handler_dir = os.path.normpath(
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../../functions/chat_resolver",
        )
    )
    obs_layer_dir = os.path.normpath(
        os.path.join(handler_dir, "../../layers/observability")
    )
    db_layer_dir = os.path.normpath(
        os.path.join(handler_dir, "../../layers/db")
    )

    for d in (handler_dir, obs_layer_dir, db_layer_dir):
        if d not in sys.path:
            sys.path.insert(0, d)

    spec = importlib.util.spec_from_file_location(
        "chat_resolver_handler_pagination_" + uuid.uuid4().hex,
        os.path.join(handler_dir, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_query_event(
    caller_id: str,
    field_name: str,
    arguments: dict,
) -> dict:
    return {
        "typeName": "Query",
        "fieldName": field_name,
        "identity": {
            "sub": caller_id,
            "claims": {
                "sub": caller_id,
                "custom:profile_complete": "true",
            },
        },
        "arguments": arguments,
        "source": None,
        "request": {"headers": {}},
    }


def _call_messages_by_chat_room(
    mod,
    caller_id: str,
    room_id: str,
    limit: int,
    next_token: str | None = None,
) -> dict:
    """Invoke _dispatch with a messagesByChatRoom query event."""
    arguments: Dict[str, Any] = {
        "roomId": room_id,
        "limit": limit,
    }
    if next_token is not None:
        arguments["nextToken"] = next_token

    event = _make_query_event(
        caller_id=caller_id,
        field_name="messagesByChatRoom",
        arguments=arguments,
    )
    return mod._dispatch(event)


# ---------------------------------------------------------------------------
# IT-15.F3.2: Three-page pagination contract-lock over 55 messages
# ---------------------------------------------------------------------------


def test_it_15_f3_2_chat_pagination_three_pages() -> None:
    """
    Given a chat room with 55 messages (deterministic timestamps 1 sec apart):
      Call 1: limit=20 returns messages 55..36 (newest batch), nextToken non-null.
      Call 2: limit=30, nextToken → returns messages 35..6, nextToken non-null.
      Call 3: limit=30, nextToken → returns messages 5..1 (5 items), nextToken null.

    Message numbering: 1 = oldest (earliest timestamp), 55 = newest (latest).
    DynamoDB ScanIndexForward=False returns newest first, so each page descends
    from the highest-numbered message.

    "No implementation change expected from this story — phase 8 already
    supports limit + nextToken. If the test fails, that is a bug caught by
    this story (fix it as part of this story)."
    """
    _require_env("AWS_REGION")

    user_a_id = str(uuid.uuid4())
    user_b_id = str(uuid.uuid4())
    seeded_sks: List[str] = []

    ddb = _dynamodb_client()

    # Base timestamp: 2024-03-01T00:00:00+00:00
    # Each message is 1 second later than the previous one so SKs are strictly
    # ordered and lexicographically sortable.  Message 1 is oldest; message 55
    # is newest.
    base_ts = datetime(2024, 3, 1, 0, 0, 0, tzinfo=timezone.utc)
    num_messages = 55

    try:
        room_id = _seed_chat_room(ddb, user_a_id, user_b_id)

        # Seed messages 1..55.  The ULID suffix is zero-padded so it sorts
        # correctly within any ties on the ISO prefix (there are none here, but
        # defensive practice).
        for i in range(1, num_messages + 1):
            ts = (base_ts + timedelta(seconds=i - 1)).isoformat()
            ulid_suffix = f"MSG{i:04d}"
            sk = _seed_message(ddb, room_id, user_a_id, i, ts, ulid_suffix)
            seeded_sks.append(sk)

        # Build the expected SK list sorted newest-first (index 0 = msg 55).
        expected_sks_newest_first: List[str] = list(reversed(seeded_sks))
        # expected_sks_newest_first[0]  == seeded_sks[54]  == msg 55 SK
        # expected_sks_newest_first[54] == seeded_sks[0]   == msg 1 SK

        mod = _load_handler_module()
        mod._dynamodb_client = ddb
        from unittest.mock import MagicMock
        mod._conn = MagicMock()

        # ------------------------------------------------------------------
        # Call 1: limit=20 — expect messages 55..36 (indexes 0..19)
        # ------------------------------------------------------------------
        result1 = _call_messages_by_chat_room(
            mod,
            caller_id=user_a_id,
            room_id=room_id,
            limit=20,
        )

        assert "errorType" not in result1, (
            f"Call 1 — expected success but got error: {result1}"
        )
        items1 = result1.get("items", [])
        assert len(items1) == 20, (
            f"Call 1 — expected 20 items (messages 55..36), got {len(items1)}"
        )
        next_token1 = result1.get("nextToken")
        assert next_token1 is not None and next_token1 != "", (
            f"Call 1 — expected non-null nextToken after 20 of 55 messages; "
            f"got nextToken={next_token1!r}"
        )

        # Verify the 20 items are messages 55..36 (newest first).
        returned_sks1 = [msg["messageId"] for msg in items1]
        expected_batch1 = expected_sks_newest_first[0:20]  # msg 55..36
        assert returned_sks1 == expected_batch1, (
            f"Call 1 — returned SK order mismatch.\n"
            f"  Expected (newest→oldest): {expected_batch1}\n"
            f"  Got:                      {returned_sks1}"
        )

        # ------------------------------------------------------------------
        # Call 2: limit=30, nextToken=<call1 token> — expect messages 35..6
        # ------------------------------------------------------------------
        result2 = _call_messages_by_chat_room(
            mod,
            caller_id=user_a_id,
            room_id=room_id,
            limit=30,
            next_token=next_token1,
        )

        assert "errorType" not in result2, (
            f"Call 2 — expected success but got error: {result2}"
        )
        items2 = result2.get("items", [])
        assert len(items2) == 30, (
            f"Call 2 — expected 30 items (messages 35..6), got {len(items2)}"
        )
        next_token2 = result2.get("nextToken")
        assert next_token2 is not None and next_token2 != "", (
            f"Call 2 — expected non-null nextToken after 50 of 55 messages; "
            f"got nextToken={next_token2!r}"
        )

        # Verify the 30 items are messages 35..6 (newest first within the batch).
        returned_sks2 = [msg["messageId"] for msg in items2]
        expected_batch2 = expected_sks_newest_first[20:50]  # msg 35..6
        assert returned_sks2 == expected_batch2, (
            f"Call 2 — returned SK order mismatch.\n"
            f"  Expected (newest→oldest): {expected_batch2}\n"
            f"  Got:                      {returned_sks2}"
        )

        # ------------------------------------------------------------------
        # Call 3: limit=30, nextToken=<call2 token> — expect messages 5..1 (5 items)
        # ------------------------------------------------------------------
        result3 = _call_messages_by_chat_room(
            mod,
            caller_id=user_a_id,
            room_id=room_id,
            limit=30,
            next_token=next_token2,
        )

        assert "errorType" not in result3, (
            f"Call 3 — expected success but got error: {result3}"
        )
        items3 = result3.get("items", [])
        assert len(items3) == 5, (
            f"Call 3 — expected 5 items (messages 5..1), got {len(items3)}"
        )
        next_token3 = result3.get("nextToken")
        assert not next_token3, (
            f"Call 3 — expected null/empty nextToken (no more pages); "
            f"got nextToken={next_token3!r}"
        )

        # Verify the 5 items are messages 5..1 (newest first within the batch).
        returned_sks3 = [msg["messageId"] for msg in items3]
        expected_batch3 = expected_sks_newest_first[50:55]  # msg 5..1
        assert returned_sks3 == expected_batch3, (
            f"Call 3 — returned SK order mismatch.\n"
            f"  Expected (newest→oldest): {expected_batch3}\n"
            f"  Got:                      {returned_sks3}"
        )

    finally:
        for sk in seeded_sks:
            _delete_message(ddb, room_id, sk)
        for uid in (user_a_id, user_b_id):
            _delete_membership(ddb, uid, room_id)
        _delete_chat_room(ddb, room_id)
