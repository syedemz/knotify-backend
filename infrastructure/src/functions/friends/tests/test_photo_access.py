"""
Tests for story 16.F2.5 — per-friend photo access.

The database is a REAL Postgres with the project's migrations applied, reached
as the `app_user` role so grants and row-level security are exercised. Only
DynamoDB / Lambda side effects are replaced. Tests skip when no database is
reachable (same convention as the knotify-photos tests).

Database: KNOTIFY_TEST_DATABASE_URL, or the docker-compose defaults
(PGHOST/PGPORT/PGDATABASE/PGPASSWORD, user `knotify`).

Covered:
  - PUT / DELETE /v1/friends/{userId}/photo-access: create, remove, idempotent,
    404 when not friends, 409 avatar_active.
  - GET /v1/friends: photos_shared_by_me per friend; a grant to friend A leaves
    friend B untouched.
  - Unfriend, block and account deletion remove grants in both directions; a
    renewed friendship starts with no grant.
"""

from __future__ import annotations

import importlib.util
import json
import os
import uuid
from unittest.mock import patch

import psycopg2
import pytest

_FUNCTIONS_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
)
_EDGE_SECRET = "test-edge-secret"


def _load(function: str):
    spec = importlib.util.spec_from_file_location(
        f"{function}_handler_under_test_{uuid.uuid4().hex[:6]}",
        os.path.join(_FUNCTIONS_DIR, function, "handler.py"),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _database_url() -> str:
    explicit = os.environ.get("KNOTIFY_TEST_DATABASE_URL")
    if explicit:
        return explicit
    return "postgresql://knotify:{pw}@{host}:{port}/{db}".format(
        pw=os.environ.get("PGPASSWORD", "knotify"),
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
        db=os.environ.get("PGDATABASE", "knotify"),
    )


def _connect(*, as_app_user: bool):
    conn = psycopg2.connect(_database_url(), connect_timeout=3)
    if as_app_user:
        with conn.cursor() as cur:
            cur.execute("SET ROLE app_user")
        conn.commit()
    return conn


@pytest.fixture(scope="module")
def master():
    try:
        conn = _connect(as_app_user=False)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('photo_access_grants'), to_regclass('friendships')")
            row = cur.fetchone()
            if row[0] is None or row[1] is None:
                pytest.skip("migration 0026 not applied to the test database")
    except psycopg2.OperationalError as error:
        pytest.skip(f"no test database reachable: {error}")
    yield conn
    conn.close()


class World:
    """A handful of users plus helpers that call the three handlers like the app does."""

    def __init__(self, master, monkeypatch):
        self.master = master
        self.users: list[str] = []
        self._app_conn = _connect(as_app_user=True)
        os.environ["EDGE_SECRET"] = _EDGE_SECRET
        self.friends = _load("friends")
        self.blocks = _load("blocks")
        self.soft_delete = _load("soft_delete_aurora")
        for module in (self.friends, self.blocks, self.soft_delete):
            monkeypatch.setattr(module, "_get_conn", lambda: self._app_conn)
        monkeypatch.setattr(self.friends, "_clear_friendship_active", lambda a, b: True)
        monkeypatch.setattr(self.blocks, "_deactivate_chat_room", lambda a, b: True)
        monkeypatch.setattr(self.soft_delete, "_invoke_refresh_lambda", lambda: None)

    def close(self):
        self._app_conn.close()
        with self.master.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = ANY(%s::uuid[])", (self.users,))

    def user(self, sex: str = "Male") -> str:
        user_id = str(uuid.uuid4())
        with self.master.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, email, sex, first_name, last_name, birthday, username, "
                "profile_complete_verified) VALUES (%s, %s, %s, 'T', 'T', DATE '1995-01-01', %s, false)",
                (user_id, f"{user_id}@example.com", sex, f"u{user_id[:8]}"),
            )
        self.users.append(user_id)
        return user_id

    def befriend(self, one: str, two: str) -> None:
        low, high = sorted((one, two))
        with self.master.cursor() as cur:
            cur.execute("INSERT INTO friendships (user_a, user_b) VALUES (%s, %s)", (low, high))

    def activate_avatar(self, user_id: str) -> None:
        with self.master.cursor() as cur:
            cur.execute(
                "UPDATE users SET chosen_profile_avatar = 'male1', avatar_active = true, "
                "public_photos_visible = false, friends_photos_visible = false WHERE user_id = %s",
                (user_id,),
            )

    def grant_directly(self, owner: str, viewer: str) -> None:
        with self.master.cursor() as cur:
            cur.execute("INSERT INTO photo_access_grants (owner_id, viewer_id) VALUES (%s, %s)", (owner, viewer))

    def grants(self) -> set[tuple[str, str]]:
        with self.master.cursor() as cur:
            cur.execute(
                "SELECT owner_id::text, viewer_id::text FROM photo_access_grants "
                "WHERE owner_id = ANY(%s::uuid[]) OR viewer_id = ANY(%s::uuid[])",
                (self.users, self.users),
            )
            return set(cur.fetchall())

    def friendship_exists(self, one: str, two: str) -> bool:
        low, high = sorted((one, two))
        with self.master.cursor() as cur:
            cur.execute("SELECT 1 FROM friendships WHERE user_a = %s AND user_b = %s", (low, high))
            return cur.fetchone() is not None

    def call(self, module, method: str, path: str, caller: str, sex: str = "Male", body=None) -> dict:
        event = {
            "headers": {"x-knotify-edge-secret": _EDGE_SECRET},
            "requestContext": {
                "http": {"method": method, "path": path},
                "authorizer": {
                    "jwt": {
                        "claims": {
                            "sub": caller,
                            "custom:user_sex": sex,
                            "custom:profile_complete": "true",
                        }
                    }
                },
            },
        }
        if body is not None:
            event["body"] = json.dumps(body)
        response = module.handler(event, None)
        response["json"] = json.loads(response["body"]) if response.get("body") else None
        return response

    def put_access(self, owner: str, friend: str, sex: str = "Male") -> dict:
        return self.call(self.friends, "PUT", f"/v1/friends/{friend}/photo-access", owner, sex)

    def delete_access(self, owner: str, friend: str, sex: str = "Male") -> dict:
        return self.call(self.friends, "DELETE", f"/v1/friends/{friend}/photo-access", owner, sex)

    def list_friends(self, caller: str, sex: str = "Male") -> dict[str, dict]:
        response = self.call(self.friends, "GET", "/v1/friends", caller, sex)
        assert response["statusCode"] == 200, response
        return {row["user_id"]: row for row in response["json"]["friends"]}

    def unfriend(self, caller: str, other: str, sex: str = "Male") -> dict:
        return self.call(self.friends, "DELETE", f"/v1/friends/{other}", caller, sex)

    def block(self, caller: str, other: str, sex: str = "Male") -> dict:
        return self.call(self.blocks, "POST", "/v1/blocks", caller, sex, body={"userId": other})

    def delete_account(self, user_id: str) -> None:
        self.soft_delete.handler({"user_id": user_id}, None)


@pytest.fixture
def world(master, monkeypatch):
    w = World(master, monkeypatch)
    yield w
    w.close()


# ---------------------------------------------------------------------------
# PUT / DELETE photo-access
# ---------------------------------------------------------------------------


def test_given_friends_when_put_then_grant_exists_and_repeat_changes_nothing(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)

    first = world.put_access(me, friend)
    second = world.put_access(me, friend)

    assert first["statusCode"] == 200 and second["statusCode"] == 200
    assert first["json"] == {"user_id": friend, "photos_shared_by_me": True}
    assert world.grants() == {(me, friend)}


def test_given_grant_when_delete_then_removed_and_repeat_still_200(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.put_access(me, friend)

    first = world.delete_access(me, friend)
    second = world.delete_access(me, friend)

    assert first["statusCode"] == 200 and second["statusCode"] == 200
    assert first["json"] == {"user_id": friend, "photos_shared_by_me": False}
    assert world.grants() == set()


def test_given_not_friends_when_put_or_delete_then_404_and_no_grant(world):
    me, stranger = world.user("Male"), world.user("Female")

    assert world.put_access(me, stranger)["statusCode"] == 404
    assert world.delete_access(me, stranger)["statusCode"] == 404
    assert world.put_access(me, me)["statusCode"] == 404
    assert world.grants() == set()


def test_given_friend_is_soft_deleted_when_put_then_404(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.delete_account(friend)

    assert world.put_access(me, friend)["statusCode"] == 404
    assert world.grants() == set()


def test_given_avatar_active_when_put_then_409_and_no_grant(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.activate_avatar(me)

    response = world.put_access(me, friend)

    assert response["statusCode"] == 409
    assert response["json"] == {"error": "avatar_active"}
    assert world.grants() == set()


def test_given_friend_has_avatar_active_when_put_then_grant_is_allowed(world):
    """Only the caller's own avatar matters; the friend's avatar is not the caller's concern."""
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.activate_avatar(friend)

    assert world.put_access(me, friend)["statusCode"] == 200


# ---------------------------------------------------------------------------
# GET /v1/friends
# ---------------------------------------------------------------------------


def test_given_grant_to_friend_a_when_listing_then_only_a_is_shared_and_b_is_untouched(world):
    me = world.user("Male")
    friend_a, friend_b = world.user("Female"), world.user("Female")
    world.befriend(me, friend_a)
    world.befriend(me, friend_b)
    before = world.list_friends(me)
    assert before[friend_a]["photos_shared_by_me"] is False
    assert before[friend_b]["photos_shared_by_me"] is False

    world.put_access(me, friend_a)

    after = world.list_friends(me)
    assert after[friend_a]["photos_shared_by_me"] is True
    assert after[friend_b]["photos_shared_by_me"] is False
    assert world.grants() == {(me, friend_a)}


def test_given_friend_granted_me_when_listing_then_my_flag_stays_false(world):
    """photos_shared_by_me is about MY grant only, not the friend's grant to me."""
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.grant_directly(friend, me)

    assert world.list_friends(me)[friend]["photos_shared_by_me"] is False
    assert world.list_friends(friend, "Female")[me]["photos_shared_by_me"] is True


# ---------------------------------------------------------------------------
# Grants end with the friendship
# ---------------------------------------------------------------------------


def test_given_grants_both_ways_when_unfriend_then_both_removed_and_refriend_starts_empty(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.grant_directly(me, friend)
    world.grant_directly(friend, me)

    assert world.unfriend(me, friend)["statusCode"] == 200

    assert not world.friendship_exists(me, friend)
    assert world.grants() == set()

    world.befriend(me, friend)
    assert world.list_friends(me)[friend]["photos_shared_by_me"] is False
    assert world.list_friends(friend, "Female")[me]["photos_shared_by_me"] is False
    # Regranting is required after the friendship is renewed.
    assert world.put_access(me, friend)["statusCode"] == 200
    assert world.grants() == {(me, friend)}


def test_given_unfriend_of_a_leaves_grant_to_b_alone(world):
    me = world.user("Male")
    friend_a, friend_b = world.user("Female"), world.user("Female")
    world.befriend(me, friend_a)
    world.befriend(me, friend_b)
    world.grant_directly(me, friend_a)
    world.grant_directly(me, friend_b)

    world.unfriend(me, friend_a)

    assert world.grants() == {(me, friend_b)}


def test_given_grants_both_ways_when_block_then_friendship_and_both_grants_removed(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.grant_directly(me, friend)
    world.grant_directly(friend, me)

    assert world.block(me, friend)["statusCode"] == 200

    assert not world.friendship_exists(me, friend)
    assert world.grants() == set()


def test_given_grants_both_ways_when_account_deleted_then_both_removed(world):
    me = world.user("Male")
    friend_a, friend_b = world.user("Female"), world.user("Female")
    world.befriend(me, friend_a)
    world.grant_directly(me, friend_a)
    world.grant_directly(friend_a, me)
    other = world.user("Male")
    world.befriend(other, friend_b)
    world.grant_directly(other, friend_b)

    world.delete_account(me)

    assert world.grants() == {(other, friend_b)}


def test_given_deleted_account_replayed_when_soft_delete_runs_again_then_no_error(world):
    me, friend = world.user("Male"), world.user("Female")
    world.befriend(me, friend)
    world.grant_directly(me, friend)

    world.delete_account(me)
    world.delete_account(me)

    assert world.grants() == set()
