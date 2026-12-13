"""Records, keys and the NewsArticles access (story 16.F5.1)."""

from datetime import datetime, timedelta, timezone

import article_store as store_module
from article_store import NewsStore

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def test_given_two_spellings_of_one_url_when_hashed_then_the_hash_is_the_same():
    a = store_module.url_hash("HTTPS://News.Example.com/a/1#comments")
    b = store_module.url_hash("https://news.example.com/a/1")

    assert a == b
    assert len(a) == 32


def test_given_different_query_strings_when_hashed_then_the_hashes_differ():
    assert store_module.url_hash("https://x.example.com/?p=1") != store_module.url_hash("https://x.example.com/?p=2")


def test_given_a_publish_time_when_the_sort_key_is_built_then_it_is_time_then_url_hash():
    published = datetime(2026, 12, 13, 10, 15, tzinfo=timezone.utc)

    key = store_module.sort_key(published, "https://x.example.com/a")

    assert key == f"2026-12-13T10:15:00Z#{store_module.url_hash('https://x.example.com/a')}"


def test_given_later_publish_times_when_sort_keys_are_compared_then_they_sort_chronologically():
    older = store_module.sort_key(NOW - timedelta(hours=5), "https://x.example.com/a")
    newer = store_module.sort_key(NOW - timedelta(hours=1), "https://x.example.com/b")

    assert older < newer


def test_given_a_future_date_when_clamped_then_it_is_now():
    assert store_module.clamp_published(NOW + timedelta(days=30), NOW) == NOW


def test_given_a_missing_date_when_clamped_then_it_is_now():
    assert store_module.clamp_published(None, NOW) == NOW


def test_given_a_past_date_when_clamped_then_it_is_unchanged():
    past = NOW - timedelta(hours=3)

    assert store_module.clamp_published(past, NOW) == past


def test_given_an_article_when_the_record_is_built_then_it_holds_only_the_listed_fields():
    published = NOW - timedelta(hours=2)

    record = store_module.build_record(
        category="kashmir",
        source="Rising Kashmir",
        title="Title",
        snippet="Snippet",
        url="https://x.example.com/a",
        image_url="https://img.example.com/a.jpg",
        published_at=published,
    )

    assert set(record) == {
        "category", "sort_key", "id", "title", "snippet", "source", "url", "published_at", "ttl", "image_url",
    }
    assert record["published_at"] == "2026-12-13T10:00:00Z"
    assert record["id"] == store_module.url_hash("https://x.example.com/a")
    assert record["ttl"] == int((published + timedelta(days=7)).timestamp())


def test_given_no_image_when_the_record_is_built_then_image_url_is_absent():
    record = store_module.build_record(
        category="international", source="BBC", title="T", snippet="", url="https://x.example.com/a",
        image_url=None, published_at=NOW,
    )

    assert "image_url" not in record


class FakeTable:
    def __init__(self, pages):
        self.pages = list(pages)
        self.queries = []
        self.puts = []

    def query(self, **kwargs):
        self.queries.append(kwargs)
        return self.pages.pop(0)

    def put_item(self, **kwargs):
        self.puts.append(kwargs)


def test_given_two_result_pages_when_known_hashes_are_read_then_all_pages_are_collected():
    table = FakeTable(
        [
            {"Items": [{"sort_key": "2026-12-13T10:00:00Z#aaa"}], "LastEvaluatedKey": {"k": 1}},
            {"Items": [{"sort_key": "2026-12-12T10:00:00Z#bbb"}]},
        ]
    )

    hashes = NewsStore(table).known_url_hashes("kashmir", NOW)

    assert hashes == {"aaa", "bbb"}
    assert table.queries[0]["ExpressionAttributeValues"] == {":category": "kashmir", ":oldest": "2026-12-06T12:00:00Z"}
    assert table.queries[1]["ExclusiveStartKey"] == {"k": 1}


def test_given_a_record_when_put_then_it_is_written_as_one_item():
    table = FakeTable([])

    NewsStore(table).put({"category": "kashmir"})

    assert table.puts == [{"Item": {"category": "kashmir"}}]
