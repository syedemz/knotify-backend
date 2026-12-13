"""The walking logic of the live photo privacy test, run against an in-memory server.

`test_photo_privacy_live.py` needs dev. This file drives its real `check_viewer`
/ `check_owner` / `check_everyone` code against a fake API whose answers come
from the REAL resolver (`knotify_obs.photo_visibility`) and a fake CDN that serves
the real `make_variants` files, so a mistake in the live test's own wiring (a
wrong tier, a wrong surface, a bad URL check) is found here and not on the first
run against dev. It also proves the live test fails when the server leaks.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from types import SimpleNamespace

import pytest

from . import photo_privacy_support as support  # sets up sys.path for the layers; keep first
from . import test_photo_privacy_live as live

from knotify_image.photo_variants import make_variants  # noqa: E402
from knotify_obs import photo_visibility as pv  # noqa: E402
from knotify_obs.photo_visibility import OwnerData, Tier  # noqa: E402

FILES = make_variants(support.make_detailed_jpeg(1200, 900, seed=7))
OWNER_ID = "22222222-2222-4222-8222-222222222222"


class Response:
    def __init__(self, status_code: int, body) -> None:
        self.status_code, self._body = status_code, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeCdn:
    """Serves a file only for a URL that was issued; 403 for anything else."""

    def __init__(self) -> None:
        self.issued: set[str] = set()

    def sign(self, key, bucket_owner, expires_epoch=None):
        signature = hashlib.sha256(key.encode()).hexdigest()[:16]  # per path, like a real signature
        url = f"https://cdn.test/{key}?Expires={expires_epoch}&Signature={signature}&Key-Pair-Id=kp"
        self.issued.add(url)
        return url

    def get(self, url: str):
        if url not in self.issued:
            return SimpleNamespace(status_code=403, content=b"")
        name = url.split("?")[0].rsplit("/", 1)[-1].removesuffix(".webp")
        return SimpleNamespace(status_code=200, content=FILES[name])


class FakeDownloads(live.Downloads):
    def __init__(self, cdn: FakeCdn) -> None:
        self._cdn, self._verified = cdn, set()

    def _get(self, url: str):
        return self._cdn.get(url)


class FakeServer:
    """Answers the endpoints the live test reads, using the real resolver."""

    def __init__(self, world_ref: dict, relations: dict[str, str], cdn: FakeCdn, *, leak: bool = False) -> None:
        self.world_ref, self.relations, self.cdn, self.leak = world_ref, relations, cdn, leak

    def _fragment(self, tier: Tier, viewer_sub: str) -> dict:
        w = self.world_ref["world"]
        owner = OwnerData(
            owner_id=OWNER_ID, sex="Female", public_photos_visible=w.public,
            friends_photos_visible=w.friends, avatar_active=w.avatar_active,
            avatar_key=live.AVATAR_KEY if w.avatar_chosen else None,
            main_photo_id=w.photo_ids[0] if w.has_photo else None,
            viewer_has_grant=viewer_sub in w.grants,
        )
        decision = pv.decide_for_owner(owner, tier)
        if self.leak and decision.variant == pv.BLUR:
            decision = pv.Decision(pv.Kind.PHOTO, variant=pv.CLEAR)
        fragment = {"display_photo": pv.build_display_photo(decision, owner, expires_epoch=1, sign=self.cdn.sign)}
        if decision.gallery:
            fragment["gallery"] = pv.build_gallery(
                decision, owner, [(p, i == 0) for i, p in enumerate(w.photo_ids)], expires_epoch=1, sign=self.cdn.sign
            )
        return fragment

    def call(self, who, method, path, *, body=None, params=None):
        w = self.world_ref["world"]
        relation = self.relations.get(who.sub)
        owner_row = {"user_id": OWNER_ID, "first_name": "O"}
        if who.sub == OWNER_ID:
            if path == "/v1/profile/me":
                return Response(200, {"display_photo": self._fragment(Tier.SELF, who.sub)["display_photo"],
                                      "avatar_active": w.avatar_active})
            if path == "/v1/friends":
                return Response(200, {"friends": [
                    {"user_id": f.sub, "photos_shared_by_me": f.sub in w.grants}
                    for f in (w.friend_grant, w.friend_none)]})
        if path == "/v1/friends":
            rows = [{**owner_row, **self._fragment(Tier.FRIEND, who.sub), "photos_shared_by_me": False}
                    for _ in [0] if relation == "friend"]
            for row in rows:
                row.pop("gallery", None)
            return Response(200, {"friends": rows})
        if path == f"/v1/profiles/{OWNER_ID}":
            if relation == "blocked":
                return Response(404, {"error": "not_found"})
            view = {"friend": "full", "requester": "request"}.get(relation, "deck")
            tier = Tier.FRIEND if view == "full" else Tier.PUBLIC
            return Response(200, {**owner_row, "view": view, **self._fragment(tier, who.sub)})
        if path == "/v1/profiles":
            if relation == "blocked":
                return Response(404, {"error": "not_found"})
            fragment = self._fragment(Tier.PUBLIC, who.sub)
            return Response(200, {**owner_row, "display_photo": fragment["display_photo"]})
        if path == "/v1/notifications":
            if relation not in ("friend", "ex"):
                return Response(200, [])
            tier = Tier.FRIEND if relation == "friend" else Tier.PUBLIC
            return Response(200, [{"type": "friend_request_accepted", "actor_user_id": OWNER_ID,
                                   "actor_display_photo": self._fragment(tier, who.sub)["display_photo"]}])
        if path == "/v1/bookmarks":
            return Response(200, {"bookmarks": [{**owner_row, "display_photo": self._fragment(Tier.PUBLIC, who.sub)["display_photo"]}]})
        if path == "/v1/match/deck":
            filler = {"user_id": "other", "display_photo": {"kind": "photo", "urls": {"x": "https://x/clear_card.webp"}}}
            if not (params or {}).get("cursor"):
                return Response(200, {"results": [filler], "next_cursor": "2"})
            return Response(200, {"results": [{**owner_row, "display_photo": self._fragment(Tier.PUBLIC, who.sub)["display_photo"]}],
                                  "next_cursor": None})
        raise AssertionError(f"fake server has no route {method} {path}")


def _person(name: str, sub: str) -> live.Person:
    return live.Person(name, sub, f"{name}@example.com", "token", "Male")


def _build(*, leak: bool = False):
    cdn, ref = FakeCdn(), {}
    people = {n: _person(n, f"{i}0000000-0000-4000-8000-000000000000")
              for i, n in enumerate(("friend_grant", "friend_none", "requester", "stranger"), start=1)}
    relations = {
        people["friend_grant"].sub: "friend", people["friend_none"].sub: "friend",
        people["requester"].sub: "requester", people["stranger"].sub: "stranger",
    }
    api = FakeServer(ref, relations, cdn, leak=leak)
    world = live.World(
        api=api, downloads=FakeDownloads(cdn), owner=_person("owner", OWNER_ID),
        owner_username="owner_name", photo_ids=[
            "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444"],
        **people,
    )
    ref["world"] = world
    return world, api


def _states():
    return itertools.product([False, True], repeat=2)


@pytest.mark.parametrize("public, friends", list(_states()))
def test_given_each_toggle_state_when_the_server_follows_the_table_then_every_check_passes(public, friends):
    world, _ = _build()
    world.public, world.friends = public, friends
    world.grants = {world.friend_grant.sub}

    live.check_everyone(world, deck=True)


def test_given_avatar_active_then_every_check_passes():
    world, _ = _build()
    world.avatar_active = world.avatar_chosen = True

    live.check_everyone(world, deck=True)


def test_given_avatar_chosen_but_off_then_every_check_passes():
    world, _ = _build()
    world.avatar_chosen = True
    world.friends = True

    live.check_everyone(world, deck=True)


def test_given_no_photo_then_every_check_passes():
    world, _ = _build()
    world.has_photo = False
    world.public = True

    live.check_everyone(world)


@pytest.mark.parametrize("relation", ["ex", "blocked"])
def test_given_ex_friend_or_blocked_viewer_then_checks_pass_at_public_tier(relation):
    world, api = _build()
    world.friends = True
    api.relations[world.friend_none.sub] = relation

    live.check_viewer(world, world.friend_none, relation)


def test_given_server_that_sends_clear_urls_to_a_non_entitled_viewer_then_the_live_checks_fail():
    world, _ = _build(leak=True)

    with pytest.raises(AssertionError):
        live.check_viewer(world, world.stranger, "stranger")


def test_given_a_sharp_file_behind_a_blur_name_then_the_download_check_fails(monkeypatch):
    world, _ = _build()
    monkeypatch.setitem(FILES, "blur_card", FILES["clear_card"])

    with pytest.raises(AssertionError, match="detail"):
        live.check_viewer(world, world.stranger, "stranger")


def test_given_edited_clear_url_that_the_cdn_would_serve_then_the_403_check_fails():
    world, _ = _build()
    cdn_get = world.downloads._cdn.get
    world.downloads._cdn.get = lambda url: SimpleNamespace(
        status_code=200, content=FILES["clear_card"]) if "/clear_" in url else cdn_get(url)

    with pytest.raises(AssertionError, match="403"):
        live.check_viewer(world, world.stranger, "stranger")


def test_given_owner_check_when_server_shows_a_blurred_own_photo_then_it_fails():
    world, api = _build()
    original = api._fragment
    api._fragment = lambda tier, sub: original(Tier.PUBLIC if tier is Tier.SELF else tier, sub)

    with pytest.raises(AssertionError):
        live.check_owner(world)
