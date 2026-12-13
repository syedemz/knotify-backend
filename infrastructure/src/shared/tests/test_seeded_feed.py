"""Rules shared by GET /v1/news and GET /v1/reels (stories 16.F5.2, 16.F6.2). No network, no database.

The full cursor, shuffle and spread behaviour is exercised through the two
feeds (news_reader and reels_reader tests); these tests pin the parts that are
about sharing: one scope per feed, and one rule for seed and limit.
"""

import pytest

import seeded_feed
from seeded_feed import RequestError

SNAPSHOT = 1_800_000_000


def test_given_a_cursor_made_for_one_scope_when_decoded_for_another_then_it_is_rejected():
    token = seeded_feed.encode_cursor("reels", "seed", SNAPSHOT, 10)
    assert seeded_feed.decode_cursor(token, "reels", None, SNAPSHOT).offset == 10
    for other in ("kashmir", "international", ""):
        with pytest.raises(RequestError) as error:
            seeded_feed.decode_cursor(token, other, None, SNAPSHOT)
        assert error.value.code == "invalid_cursor"


@pytest.mark.parametrize("raw, ok", [("1", True), ("20", True), ("0", False), ("21", False), ("x", False)])
def test_given_a_limit_when_parsed_against_a_maximum_then_only_1_to_the_maximum_passes(raw, ok):
    if ok:
        assert seeded_feed.parse_limit({"limit": raw}, 10, 20) == int(raw)
    else:
        with pytest.raises(RequestError):
            seeded_feed.parse_limit({"limit": raw}, 10, 20)


def test_given_no_limit_when_parsed_then_the_feed_default_applies():
    assert seeded_feed.parse_limit({}, 10, 20) == 10
    assert seeded_feed.parse_limit({}, 20, 30) == 20


def test_given_a_group_when_shuffled_then_the_order_depends_on_the_seed_and_group_not_the_input_order():
    group = [f"id{n}" for n in range(30)]
    first = seeded_feed.shuffle_by_seed(group, "a", 0, str)
    assert seeded_feed.shuffle_by_seed(list(reversed(group)), "a", 0, str) == first
    assert seeded_feed.shuffle_by_seed(group, "b", 0, str) != first
    assert seeded_feed.shuffle_by_seed(group, "a", 1, str) != first


def test_given_items_with_a_repeated_key_when_spread_then_neighbours_differ_where_possible():
    items = ["a1", "a2", "a3", "b1", "b2", "c1"]
    spread = seeded_feed.spread_neighbours(items, lambda item: item[0], None)
    assert sorted(spread) == sorted(items)
    assert all(x[0] != y[0] for x, y in zip(spread, spread[1:]))
    assert seeded_feed.spread_neighbours(["a1", "b1"], lambda item: item[0], "a")[0] == "b1"
