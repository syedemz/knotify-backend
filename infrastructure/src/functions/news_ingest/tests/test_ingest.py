"""One ingest run against saved feeds and in-memory fakes (story 16.F5.1)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import article_store
import feed_parser
import ingest
import safe_fetch
from article_store import NewsStore
from ingest import Feed

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
FIXTURES = Path(__file__).parent / "fixtures"
FEEDS_FILE = Path(__file__).parent.parent / "news_feeds.json"


class MemoryTable:
    """DynamoDB Table stand-in: put_item and a query over (category, sort_key)."""

    def __init__(self):
        self.items = {}

    def put_item(self, Item):
        self.items[(Item["category"], Item["sort_key"])] = Item

    def query(self, **kwargs):
        category = kwargs["ExpressionAttributeValues"][":category"]
        oldest = kwargs["ExpressionAttributeValues"][":oldest"]
        rows = [
            {"sort_key": key[1]}
            for key in self.items
            if key[0] == category and key[1] >= oldest
        ]
        return {"Items": rows}

    def stored(self, category):
        return sorted((i for k, i in self.items.items() if k[0] == category), key=lambda i: i["sort_key"])


class FakeWeb:
    """fetch(url) from a dict; a value that is an exception is raised."""

    def __init__(self, pages):
        self.pages = pages
        self.requested = []

    def __call__(self, url):
        self.requested.append(url)
        page = self.pages.get(url, safe_fetch.FetchError("http_404"))
        if isinstance(page, Exception):
            raise page
        return page


def run(feeds, web, table, now=NOW, metrics=None, deadline=1e12):
    metrics = [] if metrics is None else metrics
    summary = ingest.run_ingest(
        feeds,
        fetch=web,
        store=NewsStore(table),
        now=now,
        deadline=deadline,
        clock=lambda: 0.0,
        emit_feed_metric=lambda feed, usable, failed: metrics.append((feed.name, usable, failed)),
    )
    return summary, metrics


def feed(name="Example Daily", url="https://news.example.com/rss", category="kashmir", enabled=True):
    return Feed(name, url, category, enabled)


def media_feed_bytes():
    return (FIXTURES / "rss_media.xml").read_bytes()


def test_given_a_feed_when_run_then_new_articles_are_stored_with_the_required_fields():
    table = MemoryTable()
    web = FakeWeb({"https://news.example.com/rss": media_feed_bytes()})

    summary, _ = run([feed()], web, table)

    rows = table.stored("kashmir")
    assert summary.articles_stored == len(rows) == 6
    bridge = next(r for r in rows if r["title"].startswith("Bridge"))
    assert bridge["source"] == "Example Daily"
    assert bridge["url"] == "https://news.example.com/a/bridge-reopens#comments"
    assert bridge["image_url"] == "https://img.example.com/large.jpg"
    assert bridge["published_at"] == "2026-12-13T03:23:59Z"
    assert len(bridge["snippet"]) <= 200
    assert set(bridge) == {"category", "sort_key", "id", "title", "snippet", "source", "url", "published_at", "ttl", "image_url"}


def test_given_a_second_run_with_the_same_feed_when_run_then_nothing_is_stored_twice():
    table = MemoryTable()
    web = FakeWeb({"https://news.example.com/rss": media_feed_bytes()})
    run([feed()], web, table)

    summary, _ = run([feed()], web, table)

    assert summary.articles_stored == 0
    assert summary.articles_already_known == 6
    assert len(table.stored("kashmir")) == 6


def test_given_the_same_url_in_two_feeds_when_run_then_it_is_stored_once():
    table = MemoryTable()
    page = media_feed_bytes()
    web = FakeWeb({"https://news.example.com/rss": page, "https://news.example.com/rss2": page})

    run([feed("One", "https://news.example.com/rss"), feed("Two", "https://news.example.com/rss2")], web, table)

    assert len(table.stored("kashmir")) == 6


def test_given_the_same_url_in_two_categories_when_run_then_each_category_keeps_its_own_copy():
    table = MemoryTable()
    page = media_feed_bytes()
    web = FakeWeb({"https://news.example.com/rss": page, "https://news.example.com/rss2": page})

    run(
        [feed("One", "https://news.example.com/rss", "kashmir"), feed("Two", "https://news.example.com/rss2", "international")],
        web, table,
    )

    assert len(table.stored("kashmir")) == len(table.stored("international")) == 6


def test_given_a_disabled_feed_when_run_then_it_is_never_requested():
    web = FakeWeb({})

    summary, metrics = run([feed(enabled=False)], web, MemoryTable())

    assert web.requested == []
    assert metrics == []
    assert summary.feeds_read == summary.feeds_failed == 0


def test_given_a_broken_feed_among_good_ones_when_run_then_the_others_are_still_stored_and_the_failure_is_counted():
    table = MemoryTable()
    web = FakeWeb(
        {
            "https://good.example.com/rss": media_feed_bytes(),
            "https://forbidden.example.com/rss": safe_fetch.FetchError("http_403"),
            "https://garbled.example.com/rss": (FIXTURES / "malformed.xml").read_bytes(),
            "https://entity.example.com/rss": (FIXTURES / "entity.xml").read_bytes(),
            "https://crash.example.com/rss": RuntimeError("boom"),
        }
    )
    feeds = [
        feed("Forbidden", "https://forbidden.example.com/rss"),
        feed("Garbled", "https://garbled.example.com/rss"),
        feed("Entity", "https://entity.example.com/rss"),
        feed("Crash", "https://crash.example.com/rss"),
        feed("Good", "https://good.example.com/rss"),
    ]

    summary, metrics = run(feeds, web, table)

    assert (summary.feeds_read, summary.feeds_failed, summary.articles_stored) == (1, 4, 6)
    assert metrics == [
        ("Forbidden", 0, True), ("Garbled", 0, True), ("Entity", 0, True), ("Crash", 0, True), ("Good", 6, False),
    ]


def test_given_a_feed_with_only_old_items_when_run_then_nothing_is_usable_and_nothing_is_stored():
    old = b"""<rss version="2.0"><channel>
      <item><title>Ancient</title><link>https://old.example.com/1</link><pubDate>Sat, 02 Sep 2023 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    table = MemoryTable()

    summary, metrics = run([feed("Old", "https://old.example.com/rss")], FakeWeb({"https://old.example.com/rss": old}), table)

    assert metrics == [("Old", 0, False)]
    assert summary.articles_stored == 0 and table.items == {}


def test_given_dates_when_selected_then_future_clamped_old_skipped_and_undated_counted_as_now():
    items = feed_parser.parse_feed((FIXTURES / "rss_dates.xml").read_bytes(), base_url="https://dates.example.net/rss")

    chosen = {item.title: published for item, published in ingest.select_recent(items, NOW)}

    assert chosen["Future dated"] == NOW
    assert chosen["No date at all"] == NOW
    assert chosen["Garbage date"] == NOW
    assert "Ten days old" not in chosen
    assert "Seven days minus a minute" in chosen
    assert chosen["Fresh"] == datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)


def test_given_thirty_items_when_selected_then_only_the_ten_newest_are_taken():
    rows = "".join(
        f"<item><title>Item {n}</title><link>https://many.example.com/{n}</link>"
        f"<pubDate>{(NOW - timedelta(hours=n)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate></item>"
        for n in range(30, 0, -1)
    )
    items = feed_parser.parse_feed(f"<rss><channel>{rows}</channel></rss>".encode(), base_url="https://many.example.com/rss")

    chosen = ingest.select_recent(items, NOW)

    assert [item.title for item, _ in chosen] == [f"Item {n}" for n in range(1, 11)]


def test_given_an_article_without_a_feed_image_when_run_then_its_page_og_image_is_fetched_once():
    feed_xml = b"""<rss version="2.0"><channel>
      <item><title>No image</title><link>https://news.example.com/a/1</link><pubDate>Sun, 13 Dec 2026 10:00:00 GMT</pubDate></item>
      <item><title>Has image</title><link>https://news.example.com/a/2</link><pubDate>Sun, 13 Dec 2026 09:00:00 GMT</pubDate>
        <enclosure url="https://img.example.com/2.jpg" type="image/jpeg"/></item>
    </channel></rss>"""
    og_page = (FIXTURES / "og_page.html").read_bytes()
    web = FakeWeb({"https://news.example.com/rss": feed_xml, "https://news.example.com/a/1": og_page})
    table = MemoryTable()

    run([feed()], web, table)
    run([feed()], web, table)

    rows = {r["title"]: r for r in table.stored("kashmir")}
    assert rows["No image"]["image_url"] == "https://news.example.com/media/cover.jpg"
    assert rows["Has image"]["image_url"] == "https://img.example.com/2.jpg"
    assert web.requested.count("https://news.example.com/a/1") == 1
    assert "https://news.example.com/a/2" not in web.requested


def test_given_an_article_page_that_cannot_be_fetched_when_run_then_the_article_is_stored_without_image():
    feed_xml = b"""<rss version="2.0"><channel>
      <item><title>No image</title><link>https://news.example.com/a/1</link><pubDate>Sun, 13 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    web = FakeWeb({"https://news.example.com/rss": feed_xml, "https://news.example.com/a/1": safe_fetch.FetchError("http_403")})
    table = MemoryTable()

    run([feed()], web, table)

    assert "image_url" not in table.stored("kashmir")[0]


def test_given_the_run_deadline_has_passed_when_run_then_article_pages_are_not_fetched():
    feed_xml = b"""<rss version="2.0"><channel>
      <item><title>No image</title><link>https://news.example.com/a/1</link><pubDate>Sun, 13 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    web = FakeWeb({"https://news.example.com/rss": feed_xml})
    table = MemoryTable()

    run([feed()], web, table, deadline=-1.0)

    assert web.requested == ["https://news.example.com/rss"]
    assert len(table.stored("kashmir")) == 1


def test_given_an_http_article_link_when_run_then_its_page_is_not_fetched_for_an_image():
    feed_xml = b"""<rss version="2.0"><channel>
      <item><title>Plain http</title><link>http://news.example.com/a/1</link><pubDate>Sun, 13 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    web = FakeWeb({"https://news.example.com/rss": feed_xml})

    run([feed()], web, MemoryTable())

    assert web.requested == ["https://news.example.com/rss"]


def test_given_a_stored_article_when_listed_newest_first_then_the_sort_key_orders_by_time():
    table = MemoryTable()
    run([feed()], FakeWeb({"https://news.example.com/rss": media_feed_bytes()}), table)

    keys = [row["sort_key"] for row in table.stored("kashmir")]

    assert keys == sorted(keys)
    assert all(k.count("#") == 1 for k in keys)


def test_the_ttl_of_a_stored_article_is_seven_days_after_it_was_published():
    table = MemoryTable()
    run([feed()], FakeWeb({"https://news.example.com/rss": media_feed_bytes()}), table)
    bridge = next(r for r in table.stored("kashmir") if r["title"].startswith("Bridge"))

    published = datetime.strptime(bridge["published_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    assert bridge["ttl"] == int((published + timedelta(days=7)).timestamp())


# --- the reviewed feed list -------------------------------------------------


def _entries():
    return json.loads(FEEDS_FILE.read_text(encoding="utf-8"))


def test_the_reviewed_feed_file_is_valid():
    feeds = ingest.load_feeds(_entries())

    assert {f.category for f in feeds} == {"kashmir", "international"}


def test_the_feed_file_seeds_the_working_feeds_from_the_prd():
    enabled = {f.name for f in ingest.load_feeds(_entries()) if f.enabled}

    for name in ["Greater Kashmir", "Rising Kashmir", "Kashmir Life", "Kashmir Reader", "Kashmir Images",
                 "The Kashmir Monitor", "Kashmir Vision", "BBC News", "Al Jazeera", "DW", "Fox News", "CNBC",
                 "The Guardian", "France 24", "NPR", "Sky News", "The New York Times", "TRT World", "CBS News", "ABC News"]:
        assert name in enabled


def test_the_feed_file_lists_the_blocked_sources_as_disabled_and_never_cnn_reuters_or_x():
    feeds = {f.name: f for f in ingest.load_feeds(_entries())}

    for name in ["Daily Excelsior", "The Kashmiriyat", "Brighter Kashmir", "State Times", "Free Press Kashmir"]:
        assert feeds[name].enabled is False
    joined = " ".join(f.name.lower() + f.url.lower() for f in feeds.values())
    for forbidden in ("cnn", "reuters", "twitter", "x.com"):
        assert forbidden not in joined


@pytest.mark.parametrize(
    "entry",
    [
        {"name": "A", "url": "http://a.example.com/rss", "category": "kashmir", "enabled": True},
        {"name": "A", "url": "https://a.example.com/rss", "category": "sports", "enabled": True},
        {"name": "A", "url": "https://a.example.com/rss", "category": "kashmir", "enabled": "yes"},
        {"name": "A", "url": "https://a.example.com/rss", "category": "kashmir"},
        {"name": " ", "url": "https://a.example.com/rss", "category": "kashmir", "enabled": True},
    ],
)
def test_given_an_invalid_feed_entry_when_loaded_then_value_error(entry):
    with pytest.raises(ValueError):
        ingest.load_feeds([entry])


def test_given_duplicate_names_or_urls_when_loaded_then_value_error():
    base = {"name": "A", "url": "https://a.example.com/rss", "category": "kashmir", "enabled": True}

    with pytest.raises(ValueError):
        ingest.load_feeds([base, {**base, "url": "https://b.example.com/rss"}])
    with pytest.raises(ValueError):
        ingest.load_feeds([base, {**base, "name": "B"}])
