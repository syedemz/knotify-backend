"""Cache and handler behaviour for GET /v1/reels with a fake table (story 16.F6.2).

The fake table stands in for DynamoDB at the system boundary. The real-table
test is in test_reels_reader_dynamodb.py and needs DDB_ENDPOINT.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

import reel_cache
import reel_feed
import reels_reader_handler as reels_handler

START = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
BOTH = frozenset({"youtube", "instagram"})


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


class FakeTable:
    """Answers `query` like the Reels table: one partition, sorted by sort_key, 3 rows per page."""

    def __init__(self, page_size: int = 3) -> None:
        self.rows: list[dict[str, Any]] = []
        self.queries: list[dict[str, Any]] = []
        self.page_size = page_size

    def add(self, n: int, published: datetime, source: str = "youtube", channel: str | None = None, ttl: int | None = None, stored: datetime | None = None) -> dict[str, Any]:
        row: dict[str, Any] = {
            "feed": "kashmir",
            "sort_key": f"{source}#id{n:04d}",
            "source": source,
            "external_id": f"id{n:04d}",
            "permalink": f"https://example.com/{n}",
            "title": f"title {n}",
            "author_name": f"channel {n}",
            "author_url": f"https://example.com/@{channel or f'c{n % 9}'}",
            "published_at": stamp(published),
        }
        if stored is not None:
            row["stored_at"] = stamp(stored)
        if ttl is not None:
            row["ttl"] = Decimal(ttl)
        self.rows.append(row)
        return row

    def query(self, **request: Any) -> dict[str, Any]:
        self.queries.append(request)
        assert request["ExpressionAttributeValues"] == {":feed": "kashmir"}
        matching = sorted((r for r in self.rows if r["feed"] == "kashmir"), key=lambda r: r["sort_key"])
        start = 0
        if "ExclusiveStartKey" in request:
            keys = [r["sort_key"] for r in matching]
            start = keys.index(request["ExclusiveStartKey"]["sort_key"]) + 1
        chunk = matching[start : start + self.page_size]
        page: dict[str, Any] = {"Items": chunk}
        if start + self.page_size < len(matching):
            page["LastEvaluatedKey"] = {"feed": "kashmir", "sort_key": chunk[-1]["sort_key"]}
        return page


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def table():
    return FakeTable()


@pytest.fixture
def reader(table, clock):
    return reel_cache.ReelReader(table, clock, BOTH)


def fill(table: FakeTable, count: int = 30) -> None:
    for n in range(count):
        table.add(n, START - timedelta(hours=1 + n * 6))


# ------------------------------------------------------------------ cache

def test_given_a_table_with_several_pages_when_loaded_then_every_page_is_read(table, reader):
    fill(table, 8)
    snapshot, reels = reader.load(None)
    assert len(reels) == 8 and snapshot == int(START.timestamp())
    assert len(table.queries) == 3


def test_given_a_fresh_cache_when_loaded_again_then_the_table_is_not_read_again(table, reader, clock):
    fill(table, 3)
    reader.load(None)
    reads = len(table.queries)
    clock.advance(minutes=4, seconds=59)
    reader.load(None)
    assert len(table.queries) == reads


def test_given_a_cache_5_minutes_old_when_loaded_then_the_table_is_read_again(table, reader, clock):
    fill(table, 3)
    reader.load(None)
    reads = len(table.queries)
    clock.advance(minutes=5)
    reader.load(None)
    assert len(table.queries) > reads


def test_given_a_cache_filled_before_the_cursor_snapshot_when_loaded_then_the_table_is_read_again(table, reader, clock):
    fill(table, 3)
    reader.load(None)
    clock.advance(minutes=1)
    reads = len(table.queries)
    snapshot, _ = reader.load(int(clock().timestamp()))
    assert len(table.queries) > reads
    assert snapshot == int(clock().timestamp())


def test_given_a_row_whose_ttl_has_passed_when_loaded_then_it_is_not_served_even_though_the_table_still_holds_it(table, reader):
    now = int(START.timestamp())
    table.add(1, START - timedelta(days=15), ttl=now - 1)
    table.add(2, START - timedelta(days=15), ttl=now)
    table.add(3, START - timedelta(days=1), ttl=now + 1)
    _, reels = reader.load(None)
    assert [r.id for r in reels] == ["youtube#id0003"]


def test_given_a_row_without_a_ttl_when_loaded_then_it_is_served(table, reader):
    table.add(1, START - timedelta(days=90), source="instagram")
    _, reels = reader.load(None)
    assert [r.id for r in reels] == ["instagram#id0001"]


def test_given_a_source_that_is_switched_off_when_loaded_then_its_rows_are_not_served(table, clock):
    table.add(1, START - timedelta(hours=1), source="youtube")
    table.add(2, START - timedelta(hours=1), source="instagram")
    only_youtube = reel_cache.ReelReader(table, clock, frozenset({"youtube"}))
    assert [r.source for r in only_youtube.load(None)[1]] == ["youtube"]
    only_instagram = reel_cache.ReelReader(table, clock, frozenset({"instagram"}))
    assert [r.source for r in only_instagram.load(None)[1]] == ["instagram"]


def test_given_a_stored_youtube_row_and_an_instagram_row_when_parsed_then_both_shapes_are_accepted():
    youtube = {
        "feed": "kashmir", "sort_key": "youtube#a", "source": "youtube", "external_id": "a", "permalink": "https://p/a",
        "title": "t", "author_name": "n", "author_url": "https://u", "channel_id": "UC1", "duration_seconds": 30,
        "published_at": "2026-12-13T10:00:00Z", "stored_at": "2026-12-13T11:00:00Z", "ttl": Decimal(1),
    }
    instagram = {k: v for k, v in youtube.items() if k not in ("channel_id", "duration_seconds", "ttl", "stored_at")}
    instagram.update(sort_key="instagram#b", source="instagram", external_id="b")
    assert reel_feed.parse_reel(youtube).stored_at is not None
    parsed = reel_feed.parse_reel(instagram)
    assert parsed.stored_at is None and parsed.source == "instagram"


# ---------------------------------------------------------------- handler

@pytest.fixture
def api(table, clock, monkeypatch):
    monkeypatch.setattr(reels_handler, "_reader", reel_cache.ReelReader(table, clock, BOTH))
    monkeypatch.setattr(reels_handler, "_utc_now", clock)

    def call(**params: str) -> tuple[int, dict[str, Any]]:
        event = {"requestContext": {"authorizer": {"jwt": {"claims": {"sub": "u"}}}}, "queryStringParameters": params or None}
        response = reels_handler.handler(event, None)
        return response["statusCode"], json.loads(response["body"])

    return call


def test_given_no_parameters_when_called_then_it_returns_the_contract_shape_with_10_reels(api, table):
    fill(table, 15)
    status, body = api()
    assert status == 200
    assert set(body) == {"reels", "next_cursor"}
    assert len(body["reels"]) == 10 and body["next_cursor"] is not None
    assert set(body["reels"][0]) == {"id", "source", "external_id", "permalink", "title", "author_name", "author_url", "published_at"}


def test_given_a_response_when_serialised_then_headers_say_json(table, clock, monkeypatch):
    monkeypatch.setattr(reels_handler, "_reader", reel_cache.ReelReader(table, clock, BOTH))
    monkeypatch.setattr(reels_handler, "_utc_now", clock)
    response = reels_handler.handler({"queryStringParameters": None}, None)
    assert response["headers"] == {"Content-Type": "application/json"}


def test_given_more_reels_than_the_limit_when_paging_by_cursor_then_pages_join_into_one_order_without_repeats(api, table):
    fill(table, 45)
    seen, cursor = [], None
    for _ in range(10):
        params = {"limit": "10", "seed": "s1"}
        if cursor:
            params["cursor"] = cursor
        status, body = api(**params)
        assert status == 200
        seen += [r["id"] for r in body["reels"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 45 and len(set(seen)) == 45


def test_given_new_reels_and_a_cache_refresh_between_pages_when_scrolling_then_the_scroll_is_unchanged(api, table, clock):
    fill(table, 45)
    expected = [r.id for r in reel_feed.order_reels(reel_cache.ReelReader(table, clock, BOTH).load(None)[1], "s1", int(START.timestamp()))]

    seen, cursor, page_number = [], None, 0
    while True:
        params = {"limit": "10", "seed": "s1"}
        if cursor:
            params["cursor"] = cursor
        status, body = api(**params)
        assert status == 200
        seen += [r["id"] for r in body["reels"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
        page_number += 1
        clock.advance(minutes=6)
        # published long ago but stored after the snapshot: must not enter the running scroll
        table.add(1000 + page_number, clock() - timedelta(days=1), stored=clock() - timedelta(minutes=1))
        # published after the snapshot too
        table.add(2000 + page_number, clock() - timedelta(minutes=1))

    assert seen == expected


def test_given_no_seed_when_called_then_the_server_picks_one_and_the_cursor_keeps_it(api, table):
    fill(table, 45)
    _, first = api(limit="10")
    status, again = api(limit="10", cursor=first["next_cursor"])
    assert status == 200
    assert not {r["id"] for r in first["reels"]} & {r["id"] for r in again["reels"]}


def test_given_two_seeds_when_called_then_the_first_pages_differ(api, table):
    fill(table, 45)
    _, one = api(limit="20", seed="one")
    _, two = api(limit="20", seed="two")
    assert [r["id"] for r in one["reels"]] != [r["id"] for r in two["reels"]]


def test_given_the_last_page_when_called_then_next_cursor_is_null(api, table):
    fill(table, 10)
    assert api(limit="10")[1]["next_cursor"] is None


@pytest.mark.parametrize(
    "params, code",
    [
        ({"limit": "21"}, "invalid_limit"),
        ({"limit": "0"}, "invalid_limit"),
        ({"seed": "bad seed"}, "invalid_seed"),
        ({"cursor": "garbage"}, "invalid_cursor"),
    ],
)
def test_given_a_bad_request_when_called_then_it_gets_400_with_a_code(api, params, code):
    status, body = api(**params)
    assert (status, body) == (400, {"error": code})


def test_given_a_cursor_with_another_seed_when_called_then_400(api, table):
    fill(table, 45)
    _, first = api(limit="10", seed="s1")
    status, body = api(seed="s2", cursor=first["next_cursor"])
    assert (status, body) == (400, {"error": "invalid_cursor"})


def test_given_an_old_cursor_when_called_then_400_cursor_expired(api, table, clock):
    fill(table, 45)
    _, first = api(limit="10", seed="s1")
    clock.advance(hours=25)
    status, body = api(cursor=first["next_cursor"])
    assert (status, body) == (400, {"error": "cursor_expired"})


def test_given_the_table_fails_when_called_then_503_without_details(api, table, monkeypatch):
    def boom(**_: Any):
        raise RuntimeError("secret table detail")

    monkeypatch.setattr(table, "query", boom)
    status, body = api()
    assert (status, body) == (503, {"error": "reels_unavailable"})


def test_given_no_reels_when_called_then_an_empty_page_without_a_cursor(api):
    assert api() == (200, {"reels": [], "next_cursor": None})


def test_given_instagram_and_youtube_rows_when_called_then_both_are_served_with_their_source(api, table):
    table.add(1, START - timedelta(hours=1), source="youtube", channel="a")
    table.add(2, START - timedelta(hours=2), source="instagram", channel="b")
    _, body = api()
    assert {r["source"] for r in body["reels"]} == {"youtube", "instagram"}


def test_given_enabled_sources_in_the_environment_when_the_reader_is_built_then_only_those_sources_are_served(table, clock, monkeypatch):
    table.add(1, START - timedelta(hours=1), source="youtube")
    table.add(2, START - timedelta(hours=1), source="instagram")

    class FakeResource:
        def Table(self, name):
            assert name == "Reels-test"
            return table

    class FakeBoto3:
        @staticmethod
        def resource(service):
            assert service == "dynamodb"
            return FakeResource()

    import sys

    monkeypatch.setitem(sys.modules, "boto3", FakeBoto3)
    monkeypatch.setenv("REELS_TABLE_NAME", "Reels-test")
    monkeypatch.setenv("REELS_ENABLED_SOURCES", "youtube")
    monkeypatch.setattr(reels_handler, "_reader", None)
    monkeypatch.setattr(reels_handler, "_utc_now", clock)
    response = reels_handler.handler({"queryStringParameters": None}, None)
    assert [r["source"] for r in json.loads(response["body"])["reels"]] == ["youtube"]
