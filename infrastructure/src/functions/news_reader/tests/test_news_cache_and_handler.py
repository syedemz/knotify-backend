"""Cache and handler behaviour for GET /v1/news with a fake table (story 16.F5.2).

The fake table stands in for DynamoDB at the system boundary. The real-table
test is in test_news_reader_dynamodb.py and needs DDB_ENDPOINT.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import handler as news_handler
import news_cache
import news_feed

START = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class FakeTable:
    """Answers `query` like the NewsArticles table: one category, newest first, 2 rows per page."""

    def __init__(self, page_size: int = 2) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {"kashmir": [], "international": []}
        self.queries: list[dict[str, Any]] = []
        self.page_size = page_size

    def add(self, category: str, n: int, published: datetime, source: str | None = None, image: bool = False) -> None:
        row = {
            "category": category,
            "sort_key": f"{published.strftime('%Y-%m-%dT%H:%M:%SZ')}#{n:032x}",
            "id": f"{n:032x}",
            "title": f"title {n}",
            "snippet": "snippet",
            "source": source or f"source{n % 7}",
            "url": f"https://example.com/{n}",
            "published_at": published.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if image:
            row["image_url"] = f"https://example.com/{n}.jpg"
        self.rows[category].append(row)

    def query(self, **request: Any) -> dict[str, Any]:
        self.queries.append(request)
        values = request["ExpressionAttributeValues"]
        matching = sorted(
            (r for r in self.rows[values[":category"]] if r["sort_key"] >= values[":oldest"]),
            key=lambda r: r["sort_key"],
            reverse=request["ScanIndexForward"] is False,
        )
        start = 0
        if "ExclusiveStartKey" in request:
            keys = [r["sort_key"] for r in matching]
            start = keys.index(request["ExclusiveStartKey"]["sort_key"]) + 1
        chunk = matching[start : start + self.page_size]
        page: dict[str, Any] = {"Items": chunk}
        if start + self.page_size < len(matching):
            page["LastEvaluatedKey"] = {"category": values[":category"], "sort_key": chunk[-1]["sort_key"]}
        return page


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def table():
    return FakeTable()


@pytest.fixture
def reader(table, clock):
    return news_cache.NewsReader(table, clock)


def fill(table: FakeTable, count: int = 30, category: str = "kashmir") -> None:
    for n in range(count):
        table.add(category, n, START - timedelta(minutes=10 + n * 30))


# ------------------------------------------------------------------ cache

def test_given_a_table_with_several_pages_when_loaded_then_every_page_is_read_newest_first(table, reader):
    fill(table, 7)
    snapshot, articles = reader.load("kashmir", None)
    assert len(articles) == 7
    assert snapshot == int(START.timestamp())
    assert all(q["ScanIndexForward"] is False for q in table.queries)
    assert len(table.queries) == 4


def test_given_a_load_when_the_query_is_built_then_it_asks_for_the_last_7_days_of_one_category(table, reader):
    reader.load("international", None)
    values = table.queries[0]["ExpressionAttributeValues"]
    assert values[":category"] == "international"
    assert values[":oldest"] == "2026-12-06T12:00:00Z"


def test_given_a_fresh_cache_when_loaded_again_then_the_table_is_not_read_again(table, reader, clock):
    fill(table, 3)
    reader.load("kashmir", None)
    reads = len(table.queries)
    clock.advance(minutes=4, seconds=59)
    reader.load("kashmir", None)
    assert len(table.queries) == reads


def test_given_a_cache_5_minutes_old_when_loaded_then_the_table_is_read_again(table, reader, clock):
    fill(table, 3)
    reader.load("kashmir", None)
    reads = len(table.queries)
    clock.advance(minutes=5)
    reader.load("kashmir", None)
    assert len(table.queries) > reads


def test_given_two_categories_when_loaded_then_each_has_its_own_cache(table, reader):
    fill(table, 2, "kashmir")
    fill(table, 3, "international")
    assert len(reader.load("kashmir", None)[1]) == 2
    assert len(reader.load("international", None)[1]) == 3
    reads = len(table.queries)
    reader.load("kashmir", None)
    reader.load("international", None)
    assert len(table.queries) == reads


def test_given_a_cache_filled_before_the_cursor_snapshot_when_loaded_then_the_table_is_read_again(table, reader, clock):
    fill(table, 3)
    reader.load("kashmir", None)
    clock.advance(minutes=1)
    reads = len(table.queries)
    snapshot, _ = reader.load("kashmir", int(clock().timestamp()))
    assert len(table.queries) > reads
    assert snapshot == int(clock().timestamp())


def test_given_a_row_without_an_image_when_parsed_then_image_url_is_none():
    row = {"id": "a", "title": "t", "snippet": "s", "source": "x", "url": "https://x/1", "published_at": "2026-12-13T10:00:00Z"}
    parsed = news_cache.parse_article(row)
    assert parsed.image_url is None and parsed.published_at.tzinfo is not None
    assert news_cache.parse_article({**row, "image_url": "https://x/1.jpg"}).image_url == "https://x/1.jpg"


# ---------------------------------------------------------------- handler

@pytest.fixture
def api(table, clock, monkeypatch):
    reader = news_cache.NewsReader(table, clock)
    monkeypatch.setattr(news_handler, "_reader", reader)
    monkeypatch.setattr(news_handler, "_utc_now", clock)

    def call(**params: str) -> tuple[int, dict[str, Any]]:
        event = {"requestContext": {"authorizer": {"jwt": {"claims": {"sub": "u"}}}}, "queryStringParameters": params or None}
        response = news_handler.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    return call


def test_given_a_valid_request_when_called_then_it_returns_the_contract_shape(api, table):
    table.add("kashmir", 1, START - timedelta(hours=1), image=True)
    table.add("kashmir", 2, START - timedelta(hours=2))
    status, body = api(category="kashmir", seed="s1")
    assert status == 200
    assert set(body) == {"articles", "next_cursor"}
    assert body["next_cursor"] is None
    with_image = next(a for a in body["articles"] if a["id"].endswith("1"))
    without = next(a for a in body["articles"] if a["id"].endswith("2"))
    assert set(with_image) == {"id", "title", "snippet", "source", "image_url", "url", "published_at"}
    assert with_image["image_url"].endswith(".jpg") and without["image_url"] is None


def test_given_more_articles_than_the_limit_when_paging_by_cursor_then_pages_join_into_one_order_without_repeats(api, table):
    fill(table, 45)
    seen, cursor = [], None
    for _ in range(10):
        params = {"category": "kashmir", "limit": "10", "seed": "s1"}
        if cursor:
            params["cursor"] = cursor
        status, body = api(**params)
        assert status == 200
        seen += [a["id"] for a in body["articles"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 45 and len(set(seen)) == 45


def test_given_new_articles_and_a_cache_refresh_between_pages_when_scrolling_then_the_scroll_is_unchanged(api, table, clock):
    fill(table, 45)
    expected = [a.id for a in news_feed.order_articles(
        news_cache.NewsReader(table, clock).load("kashmir", None)[1], "s1", int(START.timestamp()))]

    seen, cursor, page_number = [], None, 0
    while True:
        params = {"category": "kashmir", "limit": "10", "seed": "s1"}
        if cursor:
            params["cursor"] = cursor
        status, body = api(**params)
        assert status == 200
        seen += [a["id"] for a in body["articles"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
        page_number += 1
        clock.advance(minutes=6)  # cache expires, a refresh will see the new rows
        table.add("kashmir", 1000 + page_number, clock() - timedelta(minutes=1))

    assert seen == expected


def test_given_no_seed_when_called_then_the_server_picks_one_and_the_cursor_keeps_it(api, table):
    fill(table, 45)
    status, first = api(category="kashmir", limit="10")
    status, again = api(category="kashmir", limit="10", cursor=first["next_cursor"])
    assert status == 200
    assert not {a["id"] for a in first["articles"]} & {a["id"] for a in again["articles"]}


def test_given_two_seeds_when_called_then_the_first_pages_differ(api, table):
    fill(table, 45)
    _, one = api(category="kashmir", limit="30", seed="one")
    _, two = api(category="kashmir", limit="30", seed="two")
    assert [a["id"] for a in one["articles"]] != [a["id"] for a in two["articles"]]


@pytest.mark.parametrize(
    "params, code",
    [
        ({}, "invalid_category"),
        ({"category": "x"}, "invalid_category"),
        ({"category": "kashmir", "limit": "99"}, "invalid_limit"),
        ({"category": "kashmir", "seed": "bad seed"}, "invalid_seed"),
        ({"category": "kashmir", "cursor": "garbage"}, "invalid_cursor"),
    ],
)
def test_given_a_bad_request_when_called_then_it_gets_400_with_a_code(api, params, code):
    status, body = api(**params)
    assert (status, body) == (400, {"error": code})


def test_given_a_cursor_with_another_seed_when_called_then_400(api, table):
    fill(table, 45)
    _, first = api(category="kashmir", limit="10", seed="s1")
    status, body = api(category="kashmir", seed="s2", cursor=first["next_cursor"])
    assert (status, body) == (400, {"error": "invalid_cursor"})


def test_given_an_old_cursor_when_called_then_400_cursor_expired(api, table, clock):
    fill(table, 45)
    _, first = api(category="kashmir", limit="10", seed="s1")
    clock.advance(hours=25)
    status, body = api(category="kashmir", cursor=first["next_cursor"])
    assert (status, body) == (400, {"error": "cursor_expired"})


def test_given_the_table_fails_when_called_then_503_without_details(api, table, monkeypatch):
    def boom(**_: Any):
        raise RuntimeError("secret table detail")

    monkeypatch.setattr(table, "query", boom)
    status, body = api(category="kashmir")
    assert (status, body) == (503, {"error": "news_unavailable"})


def test_given_no_articles_when_called_then_an_empty_page_without_a_cursor(api):
    assert api(category="international") == (200, {"articles": [], "next_cursor": None})
