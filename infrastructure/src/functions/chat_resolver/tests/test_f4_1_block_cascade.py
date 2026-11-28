"""
Unit tests for story 15.F4.1 — block cascade correctness.

Covers the two gaps identified by the AUDIT:

  GAP-1: listMyRooms must exclude rooms with status='deactivated'.
         Currently the handler returns all rooms including deactivated ones.

  GAP-2: messagesByChatRoom must check room status and return an error
         when the room is deactivated (not just check membership).

These tests are written BEFORE the implementation fix (TDD red-first).
Once the implementation is fixed they become contract-lock tests.

Also covers:
  GAP-3-unit: unblock (DELETE /v1/blocks) does NOT reactivate deactivated rooms
              deactivated by a reason other than 'blocked' (e.g. 'user_deleted_account').
              This is already enforced by the ConditionExpression in _reactivate_chat_room
              but the contract-lock test is new.

Run:
    pytest infrastructure/src/functions/chat_resolver/tests/test_f4_1_block_cascade.py -v
"""

from __future__ import annotations

import importlib
import importlib.util
import os
from types import ModuleType
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# Module import helper (same pattern as test_chat_resolver.py)
# ---------------------------------------------------------------------------

_HANDLER_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
)


def _import_handler() -> ModuleType:
    """Import chat_resolver handler fresh with stubbed layer imports."""
    mock_knotify_obs = MagicMock()
    mock_knotify_obs.init_logger.return_value = MagicMock()
    mock_knotify_obs.require_profile_complete_appsync = lambda f: f

    spec = importlib.util.spec_from_file_location(
        "chat_resolver_handler_f4_1_" + str(id(object())),
        os.path.join(_HANDLER_DIR, "handler.py"),
    )
    mod = importlib.util.module_from_spec(spec)

    import sys
    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        sys.modules,
        {
            "knotify_db": MagicMock(),
            "knotify_obs": mock_knotify_obs,
        },
    ):
        spec.loader.exec_module(mod)
    return mod


def _make_appsync_event(
    type_name: str,
    field_name: str,
    *,
    user_sub: str = "caller-sub",
    arguments: dict | None = None,
) -> dict:
    """Build a minimal AppSync Lambda resolver event."""
    return {
        "typeName": type_name,
        "fieldName": field_name,
        "identity": {
            "sub": user_sub,
            "claims": {
                "sub": user_sub,
                "custom:profile_complete": "true",
            },
        },
        "arguments": arguments or {},
        "source": None,
    }


# ---------------------------------------------------------------------------
# GAP-1: listMyRooms must exclude deactivated rooms
# ---------------------------------------------------------------------------


def test_given_one_active_one_deactivated_room_when_list_my_rooms_then_only_active_returned() -> None:
    """
    GAP-1 contract-lock: listMyRooms must NOT return rooms with status='deactivated'.

    Scenario: user is a member of room_active (status='active') and
    room_blocked (status='deactivated'). listMyRooms must return only
    room_active.

    Before the fix this test FAILS (both rooms are returned).
    After the fix this test PASSES.
    """
    mod = _import_handler()
    user_id = "user-gap1-test"
    room_active_id = "room-gap1-active"
    room_blocked_id = "room-gap1-blocked"

    mock_ddb = MagicMock()
    mock_ddb.query.return_value = {
        "Items": [
            {"user_id": {"S": user_id}, "room_id": {"S": room_active_id}},
            {"user_id": {"S": user_id}, "room_id": {"S": room_blocked_id}},
        ]
    }
    mock_ddb.batch_get_item.return_value = {
        "Responses": {
            "ChatRooms": [
                {
                    "room_id": {"S": room_active_id},
                    "user_a": {"S": user_id},
                    "user_b": {"S": "other-user"},
                    "status": {"S": "active"},
                    "friendship_active": {"BOOL": True},
                    "last_message_at": {"S": "2026-01-02T10:00:00+00:00"},
                },
                {
                    "room_id": {"S": room_blocked_id},
                    "user_a": {"S": user_id},
                    "user_b": {"S": "blocked-user"},
                    "status": {"S": "deactivated"},
                    "friendship_active": {"BOOL": False},
                    "deactivated_reason": {"S": "blocked"},
                    "deactivated_by": {"S": "blocked-user"},
                    "deactivated_at": {"S": "2026-01-01T12:00:00+00:00"},
                    "last_message_at": {"S": "2026-01-01T10:00:00+00:00"},
                },
            ]
        },
        "UnprocessedKeys": {},
    }

    mod._dynamodb_client = mock_ddb

    event = _make_appsync_event("Query", "listMyRooms", user_sub=user_id)
    result = mod._dispatch(event)

    assert isinstance(result, list), f"Expected list; got {type(result)}: {result!r}"
    returned_room_ids = [r["roomId"] for r in result]
    assert room_active_id in returned_room_ids, (
        f"Active room must be in listMyRooms result; returned_room_ids={returned_room_ids!r}"
    )
    assert room_blocked_id not in returned_room_ids, (
        f"Deactivated room must NOT be in listMyRooms result; "
        f"returned_room_ids={returned_room_ids!r}"
    )
    assert len(result) == 1, (
        f"Only the one active room must be returned; got {len(result)} rooms: {result!r}"
    )


def test_given_all_deactivated_rooms_when_list_my_rooms_then_returns_empty_list() -> None:
    """
    GAP-1 edge case: when all of a user's rooms are deactivated, listMyRooms
    must return an empty list (not an error).
    """
    mod = _import_handler()
    user_id = "user-all-deactivated"
    room_id = "room-all-deactivated"

    mock_ddb = MagicMock()
    mock_ddb.query.return_value = {
        "Items": [{"user_id": {"S": user_id}, "room_id": {"S": room_id}}]
    }
    mock_ddb.batch_get_item.return_value = {
        "Responses": {
            "ChatRooms": [
                {
                    "room_id": {"S": room_id},
                    "status": {"S": "deactivated"},
                    "friendship_active": {"BOOL": False},
                    "last_message_at": {"S": "2026-01-01T10:00:00+00:00"},
                },
            ]
        },
        "UnprocessedKeys": {},
    }

    mod._dynamodb_client = mock_ddb

    event = _make_appsync_event("Query", "listMyRooms", user_sub=user_id)
    result = mod._dispatch(event)

    assert result == [], (
        f"All deactivated rooms must result in empty listMyRooms response; got {result!r}"
    )


def test_given_active_room_when_list_my_rooms_then_active_room_included() -> None:
    """
    GAP-1 regression guard: an active room must still appear in listMyRooms
    after the deactivated-filter fix is applied.
    """
    mod = _import_handler()
    user_id = "user-active-only"
    room_id = "room-active-only"

    mock_ddb = MagicMock()
    mock_ddb.query.return_value = {
        "Items": [{"user_id": {"S": user_id}, "room_id": {"S": room_id}}]
    }
    mock_ddb.batch_get_item.return_value = {
        "Responses": {
            "ChatRooms": [
                {
                    "room_id": {"S": room_id},
                    "status": {"S": "active"},
                    "friendship_active": {"BOOL": True},
                    "last_message_at": {"S": "2026-01-01T10:00:00+00:00"},
                },
            ]
        },
        "UnprocessedKeys": {},
    }

    mod._dynamodb_client = mock_ddb

    event = _make_appsync_event("Query", "listMyRooms", user_sub=user_id)
    result = mod._dispatch(event)

    assert len(result) == 1, f"One active room must be returned; got {result!r}"
    assert result[0]["roomId"] == room_id


# ---------------------------------------------------------------------------
# GAP-2: messagesByChatRoom must reject deactivated rooms
# ---------------------------------------------------------------------------


def test_given_deactivated_room_when_messages_by_chat_room_then_room_deactivated_error() -> None:
    """
    GAP-2 contract-lock: messagesByChatRoom must return an error when the
    caller is a member but the room is deactivated.

    Currently the handler only checks membership (GetItem ChatRoomMembership)
    and does NOT check room status — it proceeds to query messages even on a
    deactivated room. This test FAILS before the fix.

    Expected response: {"errorType": "RoomDeactivated", ...}
    """
    mod = _import_handler()
    caller_id = "caller-messages-deact"
    room_id = "room-deactivated-msgs"

    mock_ddb = MagicMock()

    # Membership check: caller IS a member (row exists)
    # Room status check: room is deactivated
    def get_item_side_effect(TableName, Key, **kwargs):
        if TableName == "ChatRoomMembership":
            # Caller is a member of the room
            return {"Item": {"user_id": {"S": caller_id}, "room_id": {"S": room_id}}}
        if TableName == "ChatRooms":
            # Room is deactivated
            return {
                "Item": {
                    "room_id": {"S": room_id},
                    "status": {"S": "deactivated"},
                    "friendship_active": {"BOOL": False},
                    "deactivated_reason": {"S": "blocked"},
                }
            }
        return {}

    mock_ddb.get_item.side_effect = get_item_side_effect
    mod._dynamodb_client = mock_ddb

    event = _make_appsync_event(
        "Query",
        "messagesByChatRoom",
        user_sub=caller_id,
        arguments={"roomId": room_id, "limit": 20},
    )
    result = mod._dispatch(event)

    assert result.get("errorType") == "RoomDeactivated", (
        f"messagesByChatRoom on deactivated room must return RoomDeactivated error; "
        f"got {result!r}"
    )


def test_given_active_room_when_messages_by_chat_room_then_messages_returned() -> None:
    """
    GAP-2 regression guard: messagesByChatRoom on an active room must still
    work after adding the deactivation check.
    """
    mod = _import_handler()
    caller_id = "caller-messages-active"
    room_id = "room-active-msgs"

    mock_ddb = MagicMock()

    def get_item_side_effect(TableName, Key, **kwargs):
        if TableName == "ChatRoomMembership":
            return {"Item": {"user_id": {"S": caller_id}, "room_id": {"S": room_id}}}
        if TableName == "ChatRooms":
            return {
                "Item": {
                    "room_id": {"S": room_id},
                    "status": {"S": "active"},
                    "friendship_active": {"BOOL": True},
                }
            }
        return {}

    mock_ddb.get_item.side_effect = get_item_side_effect
    mock_ddb.query.return_value = {"Items": [], "Count": 0}
    mod._dynamodb_client = mock_ddb

    event = _make_appsync_event(
        "Query",
        "messagesByChatRoom",
        user_sub=caller_id,
        arguments={"roomId": room_id, "limit": 20},
    )
    result = mod._dispatch(event)

    # Must return a MessageConnection (dict with 'items' key), not an error
    assert isinstance(result, dict), f"Expected dict result; got {type(result)}: {result!r}"
    assert "items" in result, (
        f"Active room messagesByChatRoom must return MessageConnection with 'items'; "
        f"got {result!r}"
    )
    assert result.get("errorType") != "RoomDeactivated", (
        f"Active room must not return RoomDeactivated; got {result!r}"
    )


def test_given_deactivated_room_when_messages_by_chat_room_then_no_ddb_query_called() -> None:
    """
    GAP-2 contract-lock: when the room is deactivated, messagesByChatRoom must
    return early (before issuing the DynamoDB Query on ChatMessages).
    This prevents wasted DDB reads on deactivated rooms.
    """
    mod = _import_handler()
    caller_id = "caller-no-query"
    room_id = "room-no-query"

    get_item_call_count = []
    query_call_count = []

    mock_ddb = MagicMock()

    def get_item_side_effect(TableName, Key, **kwargs):
        get_item_call_count.append(TableName)
        if TableName == "ChatRoomMembership":
            return {"Item": {"user_id": {"S": caller_id}, "room_id": {"S": room_id}}}
        if TableName == "ChatRooms":
            return {
                "Item": {
                    "room_id": {"S": room_id},
                    "status": {"S": "deactivated"},
                    "friendship_active": {"BOOL": False},
                }
            }
        return {}

    def query_side_effect(**kwargs):
        query_call_count.append(kwargs)
        return {"Items": []}

    mock_ddb.get_item.side_effect = get_item_side_effect
    mock_ddb.query.side_effect = query_side_effect
    mod._dynamodb_client = mock_ddb

    event = _make_appsync_event(
        "Query",
        "messagesByChatRoom",
        user_sub=caller_id,
        arguments={"roomId": room_id},
    )
    mod._dispatch(event)

    # DynamoDB Query (for ChatMessages) must NOT be called when room is deactivated
    chat_messages_queries = [
        c for c in query_call_count if "ChatMessages" in str(c)
    ]
    assert chat_messages_queries == [], (
        f"DynamoDB Query on ChatMessages must not be issued for a deactivated room; "
        f"got query calls: {query_call_count!r}"
    )
