"""
Live end-to-end photo privacy test on the dev stack (story 16.F7.2, phase 16).

It runs only AFTER the phase 16 group A PR is merged and applied to dev (the
photo routes, the resolver and the CloudFront signing do not exist there
before). Its helpers (oracle, detail measure, response checkers) are unit
tested in CI by `test_photo_privacy_support.py`.

Cast, all created through Cognito and the real API:
  owner         Female, two real photos (detailed JPEGs). The subject.
  friend_grant  friend of the owner, the owner grants this friend access
  friend_none   friend of the owner, no grant
  requester     has a pending friend request to the owner
  stranger      no relationship; finds the owner in the deck

The expected outcome of every response comes from `photo_privacy_support
.expected_outcome`, which reads the SAME hand-written table the resolver's unit
tests use (`test_photo_visibility.EXPECTED`). There is no second copy.

What each check proves
----------------------
  Outcome matches the table
      The server decided avatar / default / blurred / clear / clear+gallery as
      the PRD says, for this viewer, on this surface, in this owner state.
  Blurred URLs decode, and carry no detail above the blur size
      The bytes a non-entitled viewer can fetch hold only what a 24 px picture
      holds (`detail_above_blur_size`). Names alone prove nothing: a file named
      blur_ could still be a sharp picture.
  The same URL edited to `clear_` returns 403
      Only that an edited URL fails. A canned-policy CloudFront signature covers
      the exact URL, so ANY edit fails the signature; this does NOT show that
      the clear file is protected by anything else. A URL without any
      signature also returns 403.
  No URL in any response gives a path outside what the viewer was entitled to
      (the stronger property). Every URL a non-entitled viewer gets from every
      surface is a canned-policy URL (Expires + Signature + Key-Pair-Id, no
      `Policy`, so no wildcard resource) for a `blur_` file of the owner, and
      the owner's own photo routes (list / status / set main) answer 404 for
      everyone else. So no endpoint hands out a validly signed clear path.
  Clear photos for entitled viewers are really clear
      Their files measure above CLEAR_MIN_DETAIL, so the blurred bound is
      meaningful (the test picture has detail).

Required environment (as test_photo_gallery_live.py, plus the female bucket):
  KNOTIFY_RUN_INTEGRATION=1, AWS_REGION, DISTRIBUTION_DOMAIN_NAME, EDGE_SECRET,
  FEMALE_BUCKET_NAME, COGNITO_USER_POOL_ID, COGNITO_INTEGRATION_TEST_CLIENT_ID,
  AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN
Optional: DYNAMODB_TABLE_NOTIFICATIONS (removes the friends' notifications at
  the end), KNOTIFY_ENV / REFRESH_LAMBDA_NAME (deck refresh, default
  knotify-refresh-deck-view-dev).

Run (after the group A merge is applied to dev):
    KNOTIFY_RUN_INTEGRATION=1 pytest infrastructure/src/tests/integration/test_photo_privacy_live.py -v -m integration -s

The owner is removed through the real account-deletion flow (story 16.F7.1),
which the last test checks; the other four users are removed directly.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field

import pytest

from . import photo_privacy_support as support  # sets up sys.path for the layers; keep first
from .test_friend_requests_e2e import _teardown_notifications_for_user
from .test_uploads_e2e import (
    _authed_headers,
    _check_run_gate,
    _create_and_complete_user,
    _require_env,
    _teardown_user,
)

from knotify_obs.photo_visibility import Tier  # noqa: E402

pytestmark = pytest.mark.integration

_DECK_PAGE_LIMIT = 40
_NOTIFICATION_WAIT_SECONDS = 40
_DELETION_POLL_SECONDS = 300
AVATAR_KEY = "female3"


# ---------------------------------------------------------------------------
# API client and downloads
# ---------------------------------------------------------------------------


@dataclass
class Person:
    name: str
    sub: str
    email: str
    access_token: str
    sex: str


class Api:
    def __init__(self, domain: str, edge_secret: str) -> None:
        import requests

        self._requests, self._base, self._edge_secret = requests, f"https://{domain}", edge_secret

    def call(self, who: Person, method: str, path: str, *, body=None, params=None):
        return self._requests.request(
            method,
            self._base + path,
            headers=_authed_headers(who.access_token, self._edge_secret),
            json=body,
            params=params,
            timeout=30,
        )

    def upload_photo(self, who: Person, image: bytes) -> str:
        created = self.call(who, "POST", "/v1/profile/gallery")
        assert created.status_code == 201, created.text
        info = created.json()
        sent = self._requests.post(
            info["upload"]["url"],
            data=info["upload"]["fields"],
            files={"file": ("photo.jpg", image, "image/jpeg")},
            timeout=120,
        )
        assert sent.status_code in (200, 201, 204), sent.text
        done = self.call(who, "POST", f"/v1/profile/gallery/{info['photoId']}/complete")
        assert done.status_code == 202, done.text
        deadline = time.monotonic() + 70
        while True:
            status = self.call(who, "GET", f"/v1/profile/gallery/{info['photoId']}").json()["status"]
            if status == "ready":
                return info["photoId"]
            assert status in ("pending", "processing"), status
            assert time.monotonic() < deadline, f"photo still {status} after 70 s"
            time.sleep(1)


class Downloads:
    """Fetches signed URLs and checks the bytes. Results are cached per URL."""

    def __init__(self) -> None:
        import requests

        self._requests = requests
        self._verified: set[tuple[str, str]] = set()

    def _get(self, url: str):
        return self._requests.get(url, timeout=30)

    def verify(self, url: str, code: str) -> None:
        if (url, code) in self._verified:
            return
        response = self._get(url)
        assert response.status_code == 200, f"{response.status_code} for {url}"
        detail = support.detail_above_blur_size(response.content)
        if code == "B":
            assert detail <= support.BLURRED_MAX_DETAIL, f"blurred file has detail {detail:.2f}: {url}"
            for denied in (support.edited_to_clear(url), support.without_signature(url)):
                assert self._get(denied).status_code == 403, f"expected 403 for {denied}"
        else:
            assert detail >= support.CLEAR_MIN_DETAIL, f"clear file has detail {detail:.2f}: {url}"
        self._verified.add((url, code))


# ---------------------------------------------------------------------------
# World: users, relationships, the owner's state
# ---------------------------------------------------------------------------


@dataclass
class World:
    api: Api
    downloads: Downloads
    owner: Person
    friend_grant: Person
    friend_none: Person
    requester: Person
    stranger: Person
    owner_username: str
    photo_ids: list[str]  # main first
    public: bool = False
    friends: bool = False
    avatar_active: bool = False
    avatar_chosen: bool = False
    has_photo: bool = True
    grants: set[str] = field(default_factory=set)

    @property
    def main_photo_id(self) -> str:
        return self.photo_ids[0]

    def set_toggles(self, *, public: bool, friends: bool) -> None:
        """Avatar off; both visibility toggles as given."""
        response = self.api.call(
            self.owner, "PATCH", "/v1/profile/photo-settings",
            body={"avatar_active": False, "public_photos_visible": public, "friends_photos_visible": friends},
        )
        assert response.status_code == 200, response.text
        self.public, self.friends, self.avatar_active = public, friends, False

    def activate_avatar(self) -> None:
        response = self.api.call(
            self.owner, "PATCH", "/v1/profile/photo-settings",
            body={"avatar_key": AVATAR_KEY, "avatar_active": True},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "public_photos_visible": False, "friends_photos_visible": False,
            "avatar_key": AVATAR_KEY, "avatar_active": True,
        }
        self.public = self.friends = False
        self.avatar_active = self.avatar_chosen = True
        self.grants.clear()  # activating the avatar removes every grant (PRD)

    def grant(self, friend: Person) -> None:
        response = self.api.call(self.owner, "PUT", f"/v1/friends/{friend.sub}/photo-access")
        assert response.status_code == 200, response.text
        self.grants.add(friend.sub)

    def befriend(self, sender: Person) -> None:
        sent = self.api.call(sender, "POST", "/v1/friend-requests", body={"toUserId": self.owner.sub})
        assert sent.status_code in (200, 201), sent.text
        accepted = self.api.call(
            self.owner, "POST", f"/v1/friend-requests/{sent.json()['request_id']}/accept"
        )
        assert accepted.status_code == 200, accepted.text

    def unfriend(self, friend: Person) -> None:
        response = self.api.call(self.owner, "DELETE", f"/v1/friends/{friend.sub}")
        assert response.status_code == 200, response.text
        self.grants.discard(friend.sub)  # the grant ends with the friendship (PRD)

    def owner_sees_grants(self) -> set[str]:
        friends = self.api.call(self.owner, "GET", "/v1/friends").json()["friends"]
        return {friend["user_id"] for friend in friends if friend["photos_shared_by_me"]}

    def assert_server_grants_match_expectation(self) -> None:
        assert self.owner_sees_grants() == self.grants


@pytest.fixture(scope="module")
def world():
    _check_run_gate()
    import boto3

    region = _require_env("AWS_REGION")
    domain, edge_secret = _require_env("DISTRIBUTION_DOMAIN_NAME"), _require_env("EDGE_SECRET")
    pool, client_id = _require_env("COGNITO_USER_POOL_ID"), _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID")
    aurora = (
        _require_env("AURORA_HOST"), int(_require_env("AURORA_PORT")),
        _require_env("AURORA_DBNAME"), _require_env("AURORA_MASTER_SECRET_ARN"),
    )
    _require_env("FEMALE_BUCKET_NAME")
    cognito = boto3.client("cognito-idp", region_name=region)
    secrets = boto3.client("secretsmanager", region_name=region)

    people: list[Person] = []

    def make(name: str, sex: str) -> Person:
        user = _create_and_complete_user(
            cognito_client=cognito, integration_client_id=client_id, user_pool_id=pool,
            domain=domain, edge_secret=edge_secret, region=region, sex=sex,
        )
        person = Person(name, user["sub"], user["email"], user["access_token"], sex)
        people.append(person)
        return person

    api = Api(domain, edge_secret)
    try:
        owner = make("owner", "Female")
        friend_grant, friend_none, requester, stranger = (
            make(name, "Male") for name in ("friend_grant", "friend_none", "requester", "stranger")
        )
        username = api.call(owner, "GET", "/v1/profile/me").json()["username"]
        photo_ids = [
            api.upload_photo(owner, support.make_detailed_jpeg(1600, 1200, seed=7)),
            api.upload_photo(owner, support.make_detailed_jpeg(1200, 1600, seed=3)),
        ]
        listed = [p["photoId"] for p in api.call(owner, "GET", "/v1/profile/gallery").json()["photos"]]
        assert sorted(listed) == sorted(photo_ids)

        built = World(
            api=api, downloads=Downloads(), owner=owner, friend_grant=friend_grant,
            friend_none=friend_none, requester=requester, stranger=stranger,
            owner_username=username, photo_ids=listed,
        )
        built.befriend(friend_grant)
        built.befriend(friend_none)
        pending = api.call(requester, "POST", "/v1/friend-requests", body={"toUserId": owner.sub})
        assert pending.status_code in (200, 201), pending.text
        bookmarked = api.call(stranger, "POST", "/v1/bookmarks", body={"userId": owner.sub})
        assert bookmarked.status_code in (200, 201), bookmarked.text
        _refresh_deck_view(region)
        yield built
    finally:
        _teardown_all(api, people, cognito, secrets, pool, aurora, region)


def _refresh_deck_view(region: str) -> None:
    import boto3

    name = os.environ.get(
        "REFRESH_LAMBDA_NAME", f"knotify-refresh-deck-view-{os.environ.get('KNOTIFY_ENV', 'dev')}"
    )
    reply = boto3.client("lambda", region_name=region).invoke(FunctionName=name, InvocationType="RequestResponse")
    assert reply["StatusCode"] == 200 and "FunctionError" not in reply, reply


def _teardown_all(api, people, cognito, secrets, pool, aurora, region) -> None:
    import boto3

    table = os.environ.get("DYNAMODB_TABLE_NOTIFICATIONS")
    dynamo = boto3.client("dynamodb", region_name=region) if table else None
    host, port, dbname, secret = aurora
    for person in people:
        if person.name == "owner":
            api.call(person, "DELETE", "/v1/profile/gallery")
        if dynamo:
            _teardown_notifications_for_user(dynamo, table, person.sub)
        _teardown_user(
            cognito_client=cognito, sm_client=secrets, user_pool_id=pool, email=person.email,
            user_sub=person.sub, aurora_host=host, aurora_port=port, aurora_dbname=dbname,
            master_secret_arn=secret,
        )


# ---------------------------------------------------------------------------
# What each viewer sees: the surfaces
# ---------------------------------------------------------------------------

Relation = str  # "friend" | "requester" | "stranger" | "ex" | "blocked"
_PROFILE_VIEW = {"friend": "full", "requester": "request", "stranger": "deck", "ex": "deck"}


@dataclass
class Observation:
    surface: str
    tier: Tier
    fragment: dict | None  # None when the owner is not in the response
    text: str  # the owner's part of the response, for the leak scan
    gallery_surface: bool = False
    presence: str = "present"  # present | absent | either


def _fragment(row: dict | None) -> dict | None:
    if row is None:
        return None
    fragment = {"display_photo": row["display_photo"]}
    if "gallery" in row:
        fragment["gallery"] = row["gallery"]
    return fragment


def _row_observation(surface, tier, row, **kwargs) -> Observation:
    return Observation(surface, tier, _fragment(row), json.dumps(row) if row else "", **kwargs)


def _friends_list(w: World, viewer: Person, relation: Relation) -> Observation:
    rows = w.api.call(viewer, "GET", "/v1/friends").json()["friends"]
    row = next((r for r in rows if r["user_id"] == w.owner.sub), None)
    return _row_observation("friends list", Tier.FRIEND, row,
                            presence="present" if relation == "friend" else "absent")


def _profile_by_id(w: World, viewer: Person, relation: Relation) -> Observation:
    response = w.api.call(viewer, "GET", f"/v1/profiles/{w.owner.sub}")
    if response.status_code == 404:
        return _row_observation("profile by id", Tier.PUBLIC, None,
                                presence="absent" if relation == "blocked" else "present")
    assert response.status_code == 200, response.text
    body = response.json()
    assert relation != "blocked", "a blocked pair must get 404 before any photo is read"
    assert body["view"] == _PROFILE_VIEW[relation], body["view"]
    tier = Tier.FRIEND if relation == "friend" else Tier.PUBLIC
    return Observation("profile by id", tier, _fragment(body), response.text, gallery_surface=relation == "friend")


def _username_lookup(w: World, viewer: Person, relation: Relation) -> Observation:
    response = w.api.call(viewer, "GET", "/v1/profiles", params={"username": w.owner_username})
    if response.status_code == 404:
        return _row_observation("username lookup", Tier.PUBLIC, None,
                                presence="either" if relation == "blocked" else "present")
    assert response.status_code == 200, response.text
    return Observation("username lookup", Tier.PUBLIC, _fragment(response.json()), response.text)


def _bell(w: World, viewer: Person, relation: Relation) -> Observation:
    """The 'friend request accepted' notification whose actor is the owner."""
    tier = Tier.FRIEND if relation == "friend" else Tier.PUBLIC
    deadline = time.monotonic() + _NOTIFICATION_WAIT_SECONDS
    while True:
        response = w.api.call(viewer, "GET", "/v1/notifications", params={"limit": 50})
        assert response.status_code == 200, response.text
        row = next(
            (n for n in response.json()
             if n.get("actor_user_id") == w.owner.sub and n.get("type") == "friend_request_accepted"),
            None,
        )
        if row is not None or time.monotonic() > deadline or relation in ("blocked",):
            break
        time.sleep(2)
    fragment = {"display_photo": row["actor_display_photo"]} if row else None
    return Observation("bell notification", tier, fragment, json.dumps(row) if row else "",
                       presence="either" if relation in ("ex", "blocked") else "present")


def _deck(w: World, viewer: Person, relation: Relation) -> Observation:
    cursor = None
    for _ in range(_DECK_PAGE_LIMIT):
        response = w.api.call(viewer, "GET", "/v1/match/deck", params={"cursor": cursor} if cursor else None)
        assert response.status_code == 200, response.text
        body = response.json()
        row = next((r for r in body["results"] if r["user_id"] == w.owner.sub), None)
        if row is not None:
            return _row_observation("deck", Tier.PUBLIC, row)
        cursor = body.get("next_cursor")
        if not cursor:
            break
    pytest.fail(f"the owner is not in the stranger's deck within {_DECK_PAGE_LIMIT} pages")


def _bookmarks(w: World, viewer: Person, relation: Relation) -> Observation:
    rows = w.api.call(viewer, "GET", "/v1/bookmarks").json()["bookmarks"]
    row = next((r for r in rows if r["user_id"] == w.owner.sub), None)
    return _row_observation("bookmarks", Tier.PUBLIC, row)


_SURFACES = {
    "friend": [_friends_list, _profile_by_id, _username_lookup, _bell],
    "requester": [_profile_by_id, _username_lookup],
    "stranger": [_profile_by_id, _username_lookup],
    "ex": [_friends_list, _profile_by_id, _username_lookup, _bell],
    "blocked": [_friends_list, _profile_by_id, _username_lookup, _bell],
}


def _owner_flags(w: World, viewer: Person) -> dict:
    return dict(
        avatar_active=w.avatar_active, avatar_chosen=w.avatar_chosen, has_photo=w.has_photo,
        public=w.public, friends=w.friends, grant=viewer.sub in w.grants,
    )


def check_viewer(w: World, viewer: Person, relation: Relation, *, deck: bool = False) -> None:
    surfaces = list(_SURFACES[relation])
    if viewer.sub == w.stranger.sub:
        surfaces.append(_bookmarks)
        if deck:
            surfaces.append(_deck)
    for surface in surfaces:
        seen = surface(w, viewer, relation)
        where = f"{viewer.name} ({relation}) on {seen.surface}, owner state {_state_label(w)}"
        if seen.presence == "absent":
            assert seen.fragment is None, f"{where}: the owner must not appear"
            continue
        if seen.fragment is None:
            assert seen.presence == "either", f"{where}: the owner is missing from the response"
            continue
        flags = _owner_flags(w, viewer)
        code = support.expected_outcome(seen.tier, **flags)
        try:
            support.assert_outcome(
                code, seen.fragment, owner_id=w.owner.sub, owner_photo_ids=w.photo_ids,
                main_photo_id=w.main_photo_id, avatar_key=AVATAR_KEY, gallery_surface=seen.gallery_surface,
            )
            if code in "ABD":
                support.assert_no_clear_material(seen.text)
        except AssertionError as error:
            raise AssertionError(f"{where}: expected {code}: {error}") from error
        urls = support.collect_urls(seen.fragment)
        if code in "ABD":
            assert all("/blur_" in url for url in urls), f"{where}: a non-blurred URL was handed out"
            assert not any("ProfileImages" in url for url in urls), where
        for url in urls:
            w.downloads.verify(url, "B" if code == "B" else "C")


def check_owner(w: World) -> None:
    """SELF tier: the owner always sees their own photo clear, even with the avatar active."""
    body = w.api.call(w.owner, "GET", "/v1/profile/me").json()
    support.assert_outcome(
        "G" if w.has_photo else ("A" if w.avatar_active else "D"),
        {"display_photo": body["display_photo"]}, owner_id=w.owner.sub, owner_photo_ids=w.photo_ids,
        main_photo_id=w.main_photo_id, avatar_key=AVATAR_KEY, gallery_surface=False,
    )
    if w.has_photo:
        for url in support.collect_urls(body["display_photo"]):
            w.downloads.verify(url, "C")
    assert body["avatar_active"] is w.avatar_active


def check_everyone(w: World, *, deck: bool = False) -> None:
    check_owner(w)
    check_viewer(w, w.friend_grant, "friend")
    check_viewer(w, w.friend_none, "friend")
    check_viewer(w, w.requester, "requester")
    check_viewer(w, w.stranger, "stranger", deck=deck)
    w.assert_server_grants_match_expectation()


def _state_label(w: World) -> str:
    return (f"public={w.public} friends={w.friends} avatar_active={w.avatar_active} "
            f"chosen={w.avatar_chosen} photo={w.has_photo} grants={len(w.grants)}")


# ---------------------------------------------------------------------------
# The tests. They share one world and run in this order.
# ---------------------------------------------------------------------------


def test_given_every_toggle_combination_then_every_surface_matches_the_prd_table(world):
    """Avatar never chosen, then activated, then chosen but off: every toggle state."""
    for public in (False, True):
        for friends in (False, True):
            world.set_toggles(public=public, friends=friends)
            world.grant(world.friend_grant)
            check_everyone(world, deck=True)

    world.activate_avatar()
    check_everyone(world, deck=True)

    for public in (False, True):
        for friends in (False, True):
            world.set_toggles(public=public, friends=friends)
            world.grant(world.friend_grant)
            check_everyone(world, deck=True)


def test_given_nobody_entitled_then_no_endpoint_hands_out_a_clear_path(world):
    """The stronger property. Owner state: nothing shared, one grant."""
    world.set_toggles(public=False, friends=False)
    world.grant(world.friend_grant)
    owner_folder = support.owner_folder(world.owner.sub)

    for viewer, relation in ((world.friend_none, "friend"), (world.requester, "requester"), (world.stranger, "stranger")):
        check_viewer(world, viewer, relation)
        for photo_id in world.photo_ids:
            assert world.api.call(viewer, "GET", f"/v1/profile/gallery/{photo_id}").status_code == 404
            assert world.api.call(viewer, "PUT", f"/v1/profile/gallery/{photo_id}/main").status_code == 404
        own_gallery = world.api.call(viewer, "GET", "/v1/profile/gallery")
        assert own_gallery.status_code == 200 and owner_folder not in own_gallery.text
    world.assert_server_grants_match_expectation()


def test_given_unfriend_then_viewer_falls_to_public_tier_and_grant_is_gone(world):
    world.set_toggles(public=False, friends=False)
    world.grant(world.friend_grant)
    check_everyone(world)

    world.unfriend(world.friend_grant)
    check_viewer(world, world.friend_grant, "ex")
    world.befriend(world.friend_grant)
    check_viewer(world, world.friend_grant, "friend")  # blurred: the grant did not come back
    world.assert_server_grants_match_expectation()

    world.set_toggles(public=False, friends=True)
    check_everyone(world)  # both friends clear
    world.unfriend(world.friend_none)
    check_viewer(world, world.friend_none, "ex")  # clear a moment ago, blurred now
    world.befriend(world.friend_none)
    check_viewer(world, world.friend_none, "friend")


def test_given_block_then_blocked_viewer_sees_nothing_and_grant_is_gone(world):
    world.set_toggles(public=False, friends=False)
    world.grant(world.friend_grant)
    check_viewer(world, world.friend_grant, "friend")

    blocked = world.api.call(world.owner, "POST", "/v1/blocks", body={"userId": world.friend_grant.sub})
    assert blocked.status_code in (200, 201), blocked.text
    world.grants.discard(world.friend_grant.sub)
    check_viewer(world, world.friend_grant, "blocked")

    unblocked = world.api.call(world.owner, "DELETE", f"/v1/blocks/{world.friend_grant.sub}")
    assert unblocked.status_code == 200, unblocked.text
    check_viewer(world, world.friend_grant, "stranger")
    world.befriend(world.friend_grant)
    check_viewer(world, world.friend_grant, "friend")  # blurred: no grant after the block
    world.assert_server_grants_match_expectation()

    world.set_toggles(public=False, friends=True)
    check_viewer(world, world.friend_grant, "friend")  # clear through the friends toggle


def test_given_avatar_activation_then_every_viewer_sees_the_avatar_and_grants_are_gone(world):
    world.set_toggles(public=False, friends=True)
    world.grant(world.friend_grant)
    check_everyone(world)

    world.activate_avatar()
    check_everyone(world, deck=True)  # avatar for everyone, the owner still sees their own photo
    refused = world.api.call(world.owner, "PATCH", "/v1/profile/photo-settings", body={"public_photos_visible": True})
    assert refused.status_code == 409 and refused.json()["error"] == "avatar_active"

    world.set_toggles(public=False, friends=False)  # avatar off: grants and toggles stay off
    check_everyone(world, deck=True)


def test_given_no_photo_then_viewers_get_default_or_avatar(world):
    assert world.api.call(world.owner, "DELETE", "/v1/profile/gallery").status_code in (200, 204)
    world.has_photo = False
    world.set_toggles(public=True, friends=True)
    check_everyone(world)
    world.activate_avatar()
    check_everyone(world)


def test_given_owner_deletes_account_then_files_are_gone_and_old_token_cannot_create_a_photo(world):
    import boto3

    bucket = os.environ["FEMALE_BUCKET_NAME"]
    s3 = boto3.client("s3", region_name=os.environ["AWS_REGION"])
    folder = hashlib.sha256(world.owner.sub.encode()).hexdigest()
    world.has_photo = True
    world.set_toggles(public=True, friends=True)
    world.photo_ids = [world.api.upload_photo(world.owner, support.make_detailed_jpeg(800, 600, seed=1))]
    assert _versions(s3, bucket, folder), "the owner has files before deletion"

    started = world.api.call(world.owner, "DELETE", "/v1/profile/me", body={"purge_immediately": False})
    assert started.status_code == 202, started.text
    arn = started.json()["executionArn"]
    deadline = time.monotonic() + _DELETION_POLL_SECONDS
    while True:
        status = world.api.call(
            world.owner, "GET", "/v1/profile/me/deletion-status", params={"executionArn": arn}
        ).json()["status"]
        if status in ("SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"):
            break
        assert time.monotonic() < deadline, f"deletion still {status}"
        time.sleep(10)
    assert status == "SUCCEEDED"

    assert _versions(s3, bucket, folder) == []
    # The Cognito access token is still valid until it expires; the services must refuse it.
    for method, path, body in (
        ("POST", "/v1/profile/gallery", None),
        ("POST", "/v1/profile/identity-document", {"contentType": "image/jpeg", "sizeBytes": 1000}),
        ("POST", "/v1/profile/selfie", {"contentType": "image/jpeg"}),
    ):
        response = world.api.call(world.owner, method, path, body=body)
        assert response.status_code in (400, 401, 404), f"{path}: {response.status_code} {response.text}"
        assert '"upload' not in response.text
    assert _versions(s3, bucket, folder) == [], "no new folder after the deletion"

    for viewer in (world.friend_grant, world.friend_none, world.stranger):
        assert world.api.call(viewer, "GET", f"/v1/profiles/{world.owner.sub}").status_code == 404


def _versions(s3, bucket: str, folder: str) -> list[str]:
    found = []
    for prefix in (f"{folder}/", f"Incoming/{folder}/"):
        paginator = s3.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            found += [v["Key"] for v in page.get("Versions", []) + page.get("DeleteMarkers", [])]
    return found
