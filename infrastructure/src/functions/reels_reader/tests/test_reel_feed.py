"""Pure ordering and request rules for GET /v1/reels (story 16.F6.2). No database."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import pytest

import reel_feed
import seeded_feed
from reel_feed import Reel, RequestError

SNAPSHOT_TIME = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
SNAPSHOT = int(SNAPSHOT_TIME.timestamp())


def reel(n: int, age: timedelta, channel: str | None = None, source: str = "youtube", stored_ago: timedelta | None = None) -> Reel:
    return Reel(
        id=f"{source}#id{n:04d}",
        source=source,
        external_id=f"id{n:04d}",
        permalink=f"https://example.com/{n}",
        title=f"title {n}",
        author_name=f"channel {n}",
        author_url=f"https://example.com/@{channel or f'c{n}'}",
        published_at=SNAPSHOT_TIME - age,
        stored_at=None if stored_ago is None else SNAPSHOT_TIME - stored_ago,
    )


def days(count: int, start: int, low: float, high: float, channels: int | None = None):
    step = (high - low) / count
    return [
        reel(start + i, timedelta(days=low + step * (i + 0.5)), f"c{(start + i) % channels}" if channels else None)
        for i in range(count)
    ]


def ids(items):
    return [r.id for r in items]


# ----------------------------------------------------------------- groups

def test_given_reels_of_every_age_when_ordered_then_newer_groups_come_first():
    fresh = days(8, 0, 0, 2.9)
    week = days(8, 100, 3.1, 6.9)
    old = days(8, 200, 7.1, 13)
    result = reel_feed.order_reels(old + week + fresh, "seed", SNAPSHOT)

    assert set(ids(result[:8])) == set(ids(fresh))
    assert set(ids(result[8:16])) == set(ids(week))
    assert set(ids(result[16:])) == set(ids(old))


@pytest.mark.parametrize(
    "age, group",
    [
        (timedelta(days=2, hours=23, minutes=59), 0),
        (timedelta(days=3), 1),
        (timedelta(days=6, hours=23, minutes=59), 1),
        (timedelta(days=7), 2),
        (timedelta(days=400), 2),
    ],
)
def test_given_a_reel_on_an_age_boundary_when_grouped_then_the_boundary_belongs_to_the_older_group(age, group):
    groups = reel_feed._age_groups([reel(1, age)], SNAPSHOT_TIME)
    assert [len(g) for g in groups].index(1) == group


def test_given_a_reel_with_no_upper_age_limit_when_ordered_then_an_old_hand_picked_reel_is_still_served():
    result = reel_feed.order_reels([reel(1, timedelta(days=500), source="instagram")], "seed", SNAPSHOT)
    assert ids(result) == ["instagram#id0001"]


def test_given_a_reel_published_after_the_snapshot_when_ordered_then_it_is_left_out():
    result = reel_feed.order_reels([reel(1, timedelta(minutes=-1)), reel(2, timedelta(hours=1))], "seed", SNAPSHOT)
    assert ids(result) == ["youtube#id0002"]


def test_given_a_reel_stored_after_the_snapshot_when_ordered_then_it_is_left_out_even_if_published_earlier():
    late = reel(1, timedelta(days=5), stored_ago=timedelta(minutes=-1))
    early = reel(2, timedelta(days=5), stored_ago=timedelta(hours=1))
    unstored = reel(3, timedelta(days=5))
    result = reel_feed.order_reels([late, early, unstored], "seed", SNAPSHOT)
    assert set(ids(result)) == {early.id, unstored.id}


# ------------------------------------------------------------------- seed

def test_given_one_seed_when_ordered_twice_or_from_a_shuffled_input_then_the_order_is_identical():
    reels = days(40, 0, 0, 13)
    first = reel_feed.order_reels(reels, "seed", SNAPSHOT)
    assert ids(reel_feed.order_reels(list(reversed(reels)), "seed", SNAPSHOT)) == ids(first)
    assert ids(reel_feed.order_reels(reels, "seed", SNAPSHOT)) == ids(first)


def test_given_two_seeds_when_ordered_then_the_orders_differ_but_hold_the_same_reels():
    reels = days(40, 0, 0, 2.9)
    one = reel_feed.order_reels(reels, "one", SNAPSHOT)
    two = reel_feed.order_reels(reels, "two", SNAPSHOT)
    assert ids(one) != ids(two)
    assert sorted(ids(one)) == sorted(ids(two))


# ---------------------------------------------------------------- spread

def clashes(result):
    return sum(1 for a, b in zip(result, result[1:]) if a.author_url == b.author_url)


def test_given_reels_from_several_channels_when_ordered_then_no_two_neighbours_share_a_channel():
    reels = days(60, 0, 0, 2.9, channels=6)
    assert clashes(reel_feed.order_reels(reels, "seed", SNAPSHOT)) == 0


def test_given_one_dominant_channel_when_ordered_then_clashes_happen_only_when_unavoidable():
    dominant = [reel(i, timedelta(hours=i + 1), "big") for i in range(8)]
    others = [reel(100 + i, timedelta(hours=i + 1), f"o{i}") for i in range(3)]
    result = reel_feed.order_reels(dominant + others, "seed", SNAPSHOT)
    # 8 of one channel and 3 others: at least 8 - (3 + 1) = 4 clashes are forced
    assert clashes(result) == 4


def test_given_a_group_boundary_when_ordered_then_the_channel_clash_across_it_is_avoided():
    fresh = [reel(1, timedelta(days=1), "a"), reel(2, timedelta(days=1, hours=1), "b")]
    week = [reel(3, timedelta(days=5), "a"), reel(4, timedelta(days=5, hours=1), "b")]
    for seed in ("s1", "s2", "s3", "s4", "s5", "s6"):
        assert clashes(reel_feed.order_reels(fresh + week, seed, SNAPSHOT)) == 0


def test_given_youtube_and_instagram_items_when_ordered_then_both_sources_are_served_by_the_same_rules():
    mixed = [reel(i, timedelta(hours=i + 1), source="instagram" if i % 2 else "youtube") for i in range(10)]
    result = reel_feed.order_reels(mixed, "seed", SNAPSHOT)
    assert {r.source for r in result} == {"youtube", "instagram"}
    assert sorted(ids(result)) == sorted(ids(mixed))


# ------------------------------------------------------------------ pages

def test_given_an_order_when_paged_then_pages_join_up_without_gaps_or_repeats():
    ordered = reel_feed.order_reels(days(25, 0, 0, 13), "seed", SNAPSHOT)
    joined = []
    for offset in range(0, 30, 10):
        joined += reel_feed.build_page(ordered, offset, 10)
    assert ids(joined) == ids(ordered)


# ---------------------------------------------------------------- request

def test_given_no_parameters_when_parsed_then_defaults_apply():
    assert reel_feed.parse_request(None) == reel_feed.ReelsRequest(seed=None, cursor=None, limit=10)
    assert reel_feed.parse_request({}).limit == 10


def test_given_valid_parameters_when_parsed_then_they_are_returned():
    request = reel_feed.parse_request({"seed": "a-b_C9", "cursor": "x", "limit": "20"})
    assert (request.seed, request.cursor, request.limit) == ("a-b_C9", "x", 20)
    assert reel_feed.parse_request({"limit": "1"}).limit == 1


@pytest.mark.parametrize("limit", ["0", "21", "-1", "abc", "", "1.5", " 5", "٣", "5 "])
def test_given_a_bad_limit_when_parsed_then_it_is_rejected(limit):
    with pytest.raises(RequestError) as error:
        reel_feed.parse_request({"limit": limit})
    assert error.value.code == "invalid_limit"


@pytest.mark.parametrize("seed", ["", "a b", "x" * 65, "é", "a/b"])
def test_given_a_bad_seed_when_parsed_then_it_is_rejected(seed):
    with pytest.raises(RequestError) as error:
        reel_feed.parse_request({"seed": seed})
    assert error.value.code == "invalid_seed"


def test_given_a_64_character_seed_when_parsed_then_it_passes():
    assert reel_feed.parse_request({"seed": "x" * 64}).seed == "x" * 64


# ----------------------------------------------------------------- cursor

def test_given_a_reels_cursor_when_decoded_then_its_state_comes_back():
    token = reel_feed.encode_cursor(reel_feed.CURSOR_SCOPE, "seed1", SNAPSHOT, 10)
    state = reel_feed.decode_cursor(token, reel_feed.CURSOR_SCOPE, None, SNAPSHOT + 30)
    assert (state.seed, state.snapshot, state.offset) == ("seed1", SNAPSHOT, 10)


def test_given_a_news_cursor_when_used_for_reels_then_it_is_rejected():
    token = seeded_feed.encode_cursor("kashmir", "seed1", SNAPSHOT, 10)
    with pytest.raises(RequestError) as error:
        reel_feed.decode_cursor(token, reel_feed.CURSOR_SCOPE, None, SNAPSHOT)
    assert error.value.code == "invalid_cursor"


def test_given_a_reels_cursor_with_an_edited_offset_when_decoded_then_it_is_rejected():
    token = reel_feed.encode_cursor(reel_feed.CURSOR_SCOPE, "seed1", SNAPSHOT, 10)
    payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    payload["o"] = 20
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    with pytest.raises(RequestError) as error:
        reel_feed.decode_cursor(forged, reel_feed.CURSOR_SCOPE, None, SNAPSHOT)
    assert error.value.code == "invalid_cursor"


def test_given_a_reel_when_made_public_then_only_the_contract_fields_are_returned():
    result = reel_feed.public_reel(reel(1, timedelta(hours=1)))
    assert set(result) == {"id", "source", "external_id", "permalink", "title", "author_name", "author_url", "published_at"}
    assert result["published_at"] == "2026-12-13T11:00:00Z"
    assert result["id"] == "youtube#id0001" and result["source"] == "youtube"
