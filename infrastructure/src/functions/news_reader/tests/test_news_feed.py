"""Pure ordering, paging and cursor rules for GET /v1/news (story 16.F5.2). No database."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import pytest

import news_feed
import seeded_feed
from news_feed import Article, RequestError

SNAPSHOT_TIME = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
SNAPSHOT = int(SNAPSHOT_TIME.timestamp())


def article(n: int, age: timedelta, source: str | None = None) -> Article:
    return Article(
        id=f"id{n:04d}",
        title=f"title {n}",
        snippet="",
        source=source or f"source{n}",
        url=f"https://example.com/{n}",
        image_url=None,
        published_at=SNAPSHOT_TIME - age,
    )


def many(count: int, age_from_hours: float, age_to_hours: float, start: int = 0, sources: int | None = None):
    step = (age_to_hours - age_from_hours) / count
    return [
        article(start + i, timedelta(hours=age_from_hours + step * (i + 0.5)),
                f"s{(start + i) % sources}" if sources else None)
        for i in range(count)
    ]


def ids(items):
    return [a.id for a in items]


# ----------------------------------------------------------------- groups

def test_given_articles_of_every_age_when_ordered_then_age_groups_stay_in_freshest_first_order():
    fresh = many(8, 0, 5.9, start=0)
    day = many(8, 6.1, 23.9, start=100)
    two_days = many(8, 24.1, 47.9, start=200)
    result = news_feed.order_articles(two_days + day + fresh, "seed", SNAPSHOT)

    assert set(ids(result[:8])) == set(ids(fresh))
    assert set(ids(result[8:16])) == set(ids(day))
    assert set(ids(result[16:])) == set(ids(two_days))


@pytest.mark.parametrize(
    "age, group",
    [
        (timedelta(hours=5, minutes=59, seconds=59), 0),
        (timedelta(hours=6), 1),
        (timedelta(hours=23, minutes=59, seconds=59), 1),
        (timedelta(hours=24), 2),
        (timedelta(hours=47, minutes=59, seconds=59), 2),
    ],
)
def test_given_an_article_on_a_group_boundary_when_grouped_then_the_boundary_belongs_to_the_older_group(age, group):
    groups = news_feed._age_groups([article(1, age)] + many(25, 0, 1, start=10), SNAPSHOT_TIME)
    assert [a.id for a in groups[group]].count("id0001") == 1


def test_given_20_articles_under_48_hours_when_ordered_then_older_articles_are_left_out():
    result = news_feed.order_articles(many(20, 0, 47, start=0) + many(5, 60, 150, start=100), "s", SNAPSHOT)
    assert len(result) == 20
    assert all(a.id < "id0100" for a in result)


def test_given_19_articles_under_48_hours_when_ordered_then_up_to_7_days_are_added_after_the_fresh_ones():
    recent = many(19, 0, 47, start=0)
    older = many(5, 60, 160, start=100)
    result = news_feed.order_articles(recent + older, "s", SNAPSHOT)
    assert set(ids(result[:19])) == set(ids(recent))
    assert set(ids(result[19:])) == set(ids(older))


def test_given_articles_older_than_7_days_when_ordered_then_they_are_never_returned():
    result = news_feed.order_articles(many(3, 0, 10) + [article(99, timedelta(days=7, seconds=1))], "s", SNAPSHOT)
    assert "id0099" not in ids(result)


def test_given_an_article_published_after_the_snapshot_when_ordered_then_it_is_left_out():
    late = article(98, timedelta(seconds=-1))
    result = news_feed.order_articles(many(5, 0, 10) + [late], "s", SNAPSHOT)
    assert "id0098" not in ids(result)


def test_given_no_articles_when_ordered_then_the_feed_is_empty():
    assert news_feed.order_articles([], "s", SNAPSHOT) == []


# ------------------------------------------------------------------- seed

def test_given_the_same_seed_when_ordered_twice_then_the_order_is_identical_whatever_the_input_order():
    articles = many(40, 0, 47, sources=6)
    first = news_feed.order_articles(articles, "abc", SNAPSHOT)
    second = news_feed.order_articles(list(reversed(articles)), "abc", SNAPSHOT)
    assert ids(first) == ids(second)


def test_given_a_different_seed_when_ordered_then_the_order_differs_but_holds_the_same_articles():
    articles = many(40, 0, 47, sources=6)
    first = news_feed.order_articles(articles, "abc", SNAPSHOT)
    second = news_feed.order_articles(articles, "xyz", SNAPSHOT)
    assert ids(first) != ids(second)
    assert sorted(ids(first)) == sorted(ids(second))


# --------------------------------------------------------- source neighbours

def adjacent_clashes(items):
    return sum(1 for a, b in zip(items, items[1:]) if a.source == b.source)


@pytest.mark.parametrize("seed", ["a", "b", "c", "d", "e", "f", "g", "h"])
def test_given_a_mix_of_sources_when_ordered_then_no_two_neighbours_share_a_source(seed):
    articles = many(30, 0, 5.9, start=0, sources=5) + many(30, 6.1, 23.9, start=100, sources=4)
    result = news_feed.order_articles(articles, seed, SNAPSHOT)
    assert len(result) == 60
    assert adjacent_clashes(result) == 0


def test_given_a_source_with_just_over_half_of_a_group_when_ordered_then_it_still_never_touches_itself():
    articles = [article(i, timedelta(hours=1 + i * 0.01), "big") for i in range(5)] + \
               [article(10 + i, timedelta(hours=2 + i * 0.01), f"small{i}") for i in range(4)]
    result = news_feed.order_articles(articles, "s", SNAPSHOT)
    assert adjacent_clashes(result) == 0
    assert [a.source == "big" for a in result[:1]] == [True]


def test_given_a_clash_across_a_group_boundary_when_ordered_then_the_next_group_starts_with_another_source():
    fresh = [article(1, timedelta(hours=1), "a"), article(2, timedelta(hours=2), "b")]
    older = [article(3, timedelta(hours=7), "a"), article(4, timedelta(hours=8), "b")]
    for seed in "abcdefgh":
        result = news_feed.order_articles(fresh + older + many(20, 25, 40, start=50), seed, SNAPSHOT)
        assert adjacent_clashes(result[:4]) == 0


def test_given_one_source_only_when_ordered_then_all_articles_are_still_returned():
    articles = [article(i, timedelta(hours=i + 1), "only") for i in range(6)]
    assert len(news_feed.order_articles(articles, "s", SNAPSHOT)) == 6


def test_given_a_source_that_cannot_be_separated_when_ordered_then_clashes_are_kept_to_the_minimum():
    articles = [article(i, timedelta(hours=1 + i * 0.1), "big") for i in range(6)] + \
               [article(20 + i, timedelta(hours=3 + i * 0.1), f"s{i}") for i in range(2)]
    result = news_feed.order_articles(articles, "s", SNAPSHOT)
    assert adjacent_clashes(result) == 3  # 8 articles, 6 of one source: b x b x b x b b b needs 3 clashes


# ------------------------------------------------------------------ paging

def pages(articles, seed, limit, snapshot=SNAPSHOT, now_articles=None):
    """Walk the feed the way a client does, through cursors only."""
    out, offset = [], 0
    while True:
        ordered = news_feed.order_articles(now_articles(len(out)) if now_articles else articles, seed, snapshot)
        page = news_feed.build_page(ordered, offset, limit)
        out.extend(page)
        offset += limit
        if offset >= len(ordered):
            return out
        cursor = news_feed.encode_cursor("kashmir", seed, snapshot, offset)
        offset = news_feed.decode_cursor(cursor, "kashmir", seed, SNAPSHOT + 5).offset


def test_given_pages_walked_by_cursor_when_joined_then_they_equal_the_full_order_without_repeats_or_gaps():
    articles = many(47, 0, 47, sources=7)
    full = news_feed.order_articles(articles, "seed", SNAPSHOT)
    walked = pages(articles, "seed", 20)
    assert ids(walked) == ids(full)
    assert len(set(ids(walked))) == len(walked)


def test_given_new_articles_arrive_between_pages_when_scrolling_then_nothing_repeats_or_is_skipped():
    original = many(47, 0, 47, sources=7)
    arrivals = [article(500 + i, timedelta(seconds=-10 - i), "fresh-source") for i in range(10)]

    def visible(shown):
        return original + arrivals if shown else original  # arrivals appear from page 2 on

    walked = pages(original, "seed", 10, now_articles=visible)
    assert ids(walked) == ids(news_feed.order_articles(original, "seed", SNAPSHOT))


def test_given_a_last_page_of_exactly_the_limit_when_paged_then_there_is_nothing_after_it():
    articles = many(20, 0, 47)
    ordered = news_feed.order_articles(articles, "s", SNAPSHOT)
    assert news_feed.build_page(ordered, 20, 20) == []


# ----------------------------------------------------------------- request

def test_given_no_limit_when_parsed_then_it_defaults_to_20():
    assert news_feed.parse_request({"category": "kashmir"}).limit == 20


@pytest.mark.parametrize("limit, expected", [("1", 1), ("30", 30), ("15", 15)])
def test_given_a_limit_in_range_when_parsed_then_it_is_accepted(limit, expected):
    assert news_feed.parse_request({"category": "kashmir", "limit": limit}).limit == expected


@pytest.mark.parametrize("limit", ["0", "31", "-1", "abc", "", "2.5", "１２"])
def test_given_a_limit_out_of_range_or_not_a_number_when_parsed_then_it_is_rejected(limit):
    with pytest.raises(RequestError) as error:
        news_feed.parse_request({"category": "kashmir", "limit": limit})
    assert error.value.code == "invalid_limit"


@pytest.mark.parametrize("params", [None, {}, {"category": ""}, {"category": "sports"}, {"category": "Kashmir"}])
def test_given_a_missing_or_unknown_category_when_parsed_then_it_is_rejected(params):
    with pytest.raises(RequestError) as error:
        news_feed.parse_request(params)
    assert error.value.code == "invalid_category"


@pytest.mark.parametrize("seed", ["", "a b", "x" * 65, "ü", "a/b", "a;b"])
def test_given_a_malformed_seed_when_parsed_then_it_is_rejected(seed):
    with pytest.raises(RequestError) as error:
        news_feed.parse_request({"category": "kashmir", "seed": seed})
    assert error.value.code == "invalid_seed"


def test_given_a_valid_seed_when_parsed_then_it_is_kept():
    assert news_feed.parse_request({"category": "international", "seed": "Ab_-9"}).seed == "Ab_-9"


# ------------------------------------------------------------------ cursor

def test_given_a_cursor_when_decoded_then_its_state_comes_back_and_looks_opaque():
    token = news_feed.encode_cursor("kashmir", "seed1", SNAPSHOT, 40)
    state = news_feed.decode_cursor(token, "kashmir", None, SNAPSHOT + 30)
    assert (state.seed, state.snapshot, state.offset) == ("seed1", SNAPSHOT, 40)
    assert "kashmir" not in token and "=" not in token


def edited(token: str, **changes) -> str:
    padded = token + "=" * (-len(token) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded))
    payload.update(changes)
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize("change", [{"o": 5}, {"t": SNAPSHOT - 10}, {"s": "other"}, {"c": "international"}, {"k": "0" * 16}])
def test_given_an_edited_cursor_when_decoded_then_it_is_rejected(change):
    token = news_feed.encode_cursor("kashmir", "seed1", SNAPSHOT, 40)
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(edited(token, **change), "kashmir", None, SNAPSHOT + 30)
    assert error.value.code == "invalid_cursor"


@pytest.mark.parametrize(
    "token",
    ["", "!!!", "e30", "bm90LWpzb24", "W10", base64.urlsafe_b64encode(b"\xff\xfe").decode(), "a" * 600],
)
def test_given_garbage_when_decoded_then_it_is_rejected(token):
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(token, "kashmir", None, SNAPSHOT)
    assert error.value.code == "invalid_cursor"


@pytest.mark.parametrize("field, value", [("o", 0), ("o", -3), ("o", 10**9), ("o", True), ("o", "40"), ("t", "x"), ("v", 2)])
def test_given_a_cursor_with_a_bad_field_even_with_a_matching_checksum_when_decoded_then_it_is_rejected(field, value):
    payload = {"v": 1, "c": "kashmir", "s": "seed1", "t": SNAPSHOT, "o": 40}
    payload[field] = value
    payload["k"] = seeded_feed.checksum("kashmir", "seed1", payload["t"], payload["o"]) if isinstance(payload["t"], int) and isinstance(payload["o"], (int, str)) else "x"
    token = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(token, "kashmir", None, SNAPSHOT)
    assert error.value.code == "invalid_cursor"


def test_given_a_cursor_for_another_category_when_decoded_then_it_is_rejected():
    token = news_feed.encode_cursor("kashmir", "seed1", SNAPSHOT, 20)
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(token, "international", None, SNAPSHOT)
    assert error.value.code == "invalid_cursor"


def test_given_a_cursor_and_a_different_seed_when_decoded_then_it_is_rejected_but_the_same_seed_passes():
    token = news_feed.encode_cursor("kashmir", "seed1", SNAPSHOT, 20)
    assert news_feed.decode_cursor(token, "kashmir", "seed1", SNAPSHOT).seed == "seed1"
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(token, "kashmir", "seed2", SNAPSHOT)
    assert error.value.code == "invalid_cursor"


def test_given_a_cursor_older_than_a_day_when_decoded_then_it_is_expired():
    token = news_feed.encode_cursor("kashmir", "seed1", SNAPSHOT, 20)
    news_feed.decode_cursor(token, "kashmir", None, SNAPSHOT + 24 * 3600)
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(token, "kashmir", None, SNAPSHOT + 24 * 3600 + 1)
    assert error.value.code == "cursor_expired"


def test_given_a_cursor_from_the_future_when_decoded_then_it_is_rejected():
    token = news_feed.encode_cursor("kashmir", "seed1", SNAPSHOT + 3600, 20)
    with pytest.raises(RequestError) as error:
        news_feed.decode_cursor(token, "kashmir", None, SNAPSHOT)
    assert error.value.code == "invalid_cursor"


def test_given_an_article_when_made_public_then_only_the_contract_fields_are_returned():
    result = news_feed.public_article(article(1, timedelta(hours=1)))
    assert set(result) == {"id", "title", "snippet", "source", "image_url", "url", "published_at"}
    assert result["published_at"] == "2026-12-13T11:00:00Z"
    assert result["image_url"] is None
