"""
Soft-deleted users on friend-request paths.

A soft-deleted user keeps their `users` row (deleted_at set) and their
friend_requests rows for 30 days until the hard purge.  These tests pin that
such users never surface in request lists, cannot be accepted into a
friendship, and cannot be targeted by a new request.

RLS note: both liveness checks are positive (EXISTS ... deleted_at IS NULL /
SELECT ... deleted_at IS NULL).  If RLS ever hid a counterpart's row, the
check fails closed (request hidden / 410) instead of letting a deleted user
through, which a NOT EXISTS (... deleted_at IS NOT NULL) check would do.
"""

from __future__ import annotations

import json
import os
import uuid
from unittest.mock import patch

import pytest

from .test_handler_unit import (
    _ENV_DEFAULTS,
    _USER_A,
    _USER_B,
    _import_handler,
    _make_conn,
    _make_event,
)

_REQ_COLUMNS = [("request_id",), ("from_user_id",), ("to_user_id",), ("status",), ("created_at",)]


def _run(mod, conn, event):
    with (
        patch.object(mod, "_get_conn", return_value=conn),
        patch.object(mod, "is_blocked", return_value=False),
        patch.dict(os.environ, _ENV_DEFAULTS),
    ):
        return mod.handler(event, None)


def _executed_sql(cur) -> list[str]:
    return [str(c.args[0]) for c in cur.execute.call_args_list]


class TestListExcludesDeletedUsers:
    @pytest.mark.parametrize(
        "query_params,expected_bindings",
        [(None, 6), ({"direction": "incoming"}, 5), ({"direction": "outgoing"}, 5)],
    )
    def test_given_any_direction_when_list_then_sql_requires_both_parties_live(
        self, query_params, expected_bindings
    ):
        mod = _import_handler()
        conn, cur = _make_conn(fetchall_return=[])
        event = _make_event(
            "GET", "/v1/friend-requests", user_sub=_USER_A, query_params=query_params
        )

        _run(mod, conn, event)

        sql, params = cur.execute.call_args.args
        for column in ("fr.from_user_id", "fr.to_user_id"):
            assert (
                f"EXISTS (SELECT 1 FROM users lu WHERE lu.user_id = {column} "
                "AND lu.deleted_at IS NULL)"
            ) in sql
        assert len(params) == expected_bindings
        assert sql.count("%s") == expected_bindings


class TestAcceptDeletedSender:
    def _accept(self, mod, conn, req_id):
        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/accept",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )
        return _run(mod, conn, event)

    def test_given_sender_soft_deleted_when_accept_then_410_user_deleted(self):
        mod = _import_handler()
        conn, cur = _make_conn(
            fetchone_side_effect=[(str(uuid.uuid4()), _USER_A, _USER_B, "pending", "t"), None]
        )
        cur.description = _REQ_COLUMNS
        req_id = str(uuid.uuid4())

        response = self._accept(mod, conn, req_id)

        assert response["statusCode"] == 410
        assert json.loads(response["body"]) == {"error": "user_deleted"}

    def test_given_sender_soft_deleted_when_accept_then_request_cancelled_and_no_friendship(self):
        mod = _import_handler()
        conn, cur = _make_conn(
            fetchone_side_effect=[(str(uuid.uuid4()), _USER_A, _USER_B, "pending", "t"), None]
        )
        cur.description = _REQ_COLUMNS
        req_id = str(uuid.uuid4())

        with patch.object(mod, "_write_notification_accepted") as notif, patch.object(
            mod, "_set_friendship_active"
        ) as room:
            self._accept(mod, conn, req_id)

        sqls = " ".join(_executed_sql(cur))
        assert "INSERT INTO friendships" not in sqls
        assert "SET status = 'cancelled'" in sqls
        assert "responded_at = NOW()" in sqls
        assert "status = 'accepted'" not in sqls
        notif.assert_not_called()
        room.assert_not_called()
        conn.commit.assert_called()

    def test_given_sender_live_when_accept_then_friendship_created(self):
        mod = _import_handler()
        conn, cur = _make_conn(
            fetchone_side_effect=[
                (str(uuid.uuid4()), _USER_A, _USER_B, "pending", "t"),
                (1,),
                ("Bob",),
            ]
        )
        cur.description = _REQ_COLUMNS

        with patch.object(mod, "_write_notification_accepted", return_value=True), patch.object(
            mod, "_set_friendship_active", return_value=True
        ):
            response = self._accept(mod, conn, str(uuid.uuid4()))

        assert response["statusCode"] == 200
        assert "INSERT INTO friendships" in " ".join(_executed_sql(cur))


class TestSendToDeletedTarget:
    def _post(self, mod, conn):
        event = _make_event(
            "POST", "/v1/friend-requests", body={"toUserId": _USER_B}, user_sub=_USER_A
        )
        return _run(mod, conn, event)

    def test_given_target_soft_deleted_or_missing_when_post_then_410_user_deleted(self):
        mod = _import_handler()
        # The recipient lookup filters deleted_at IS NULL, so a deleted or
        # nonexistent target yields no row.
        conn, cur = _make_conn(fetchone_side_effect=[None])

        response = self._post(mod, conn)

        assert response["statusCode"] == 410
        assert json.loads(response["body"]) == {"error": "user_deleted"}
        assert "INSERT INTO friend_requests" not in " ".join(_executed_sql(cur))

    def test_given_criteria_query_then_it_requires_live_recipient(self):
        mod = _import_handler()
        assert "r.deleted_at IS NULL" in mod._SELECT_CRITERIA_SQL


class TestDeclineDeletedSender:
    def test_given_sender_soft_deleted_when_decline_then_200(self):
        mod = _import_handler()
        conn, cur = _make_conn()
        cur.rowcount = 1
        req_id = str(uuid.uuid4())
        event = _make_event(
            "POST",
            f"/v1/friend-requests/{req_id}/decline",
            path_params={"id": req_id},
            user_sub=_USER_B,
        )

        response = _run(mod, conn, event)

        assert response["statusCode"] == 200
        assert not any("deleted_at" in s for s in _executed_sql(cur))
