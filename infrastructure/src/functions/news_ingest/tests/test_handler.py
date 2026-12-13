"""Handler wiring and the per-feed metric line (story 16.F5.1)."""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import ingest

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
HANDLER_PATH = Path(__file__).parent.parent / "handler.py"


def load_handler():
    spec = importlib.util.spec_from_file_location("news_ingest_handler_under_test", HANDLER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_given_a_feed_when_its_metric_line_is_built_then_it_is_valid_embedded_metric_format():
    handler = load_handler()
    feed = ingest.Feed("Greater Kashmir", "https://x.example.com/rss", "kashmir", True)

    line = json.loads(handler.feed_metric_line(feed, 7, False, NOW))

    directive = line["_aws"]["CloudWatchMetrics"][0]
    assert directive["Namespace"] == "Knotify/News"
    assert directive["Dimensions"] == [["FeedName"]]
    assert [m["Name"] for m in directive["Metrics"]] == ["ItemsUsable", "FetchFailed"]
    assert line["FeedName"] == "Greater Kashmir"
    assert (line["ItemsUsable"], line["FetchFailed"]) == (7, 0)
    assert line["_aws"]["Timestamp"] == int(NOW.timestamp() * 1000)


def test_given_a_failed_feed_when_its_metric_line_is_built_then_fetch_failed_is_one():
    handler = load_handler()
    feed = ingest.Feed("CNN-like", "https://x.example.com/rss", "international", True)

    line = json.loads(handler.feed_metric_line(feed, 0, True, NOW))

    assert (line["ItemsUsable"], line["FetchFailed"]) == (0, 1)


def test_given_a_run_when_the_handler_executes_then_it_reads_the_feed_file_and_writes_through_the_store(monkeypatch, capsys):
    handler = load_handler()
    written = []

    class Table:
        def query(self, **kwargs):
            return {"Items": []}

        def put_item(self, Item):
            written.append(Item)

    feed_xml = (Path(__file__).parent / "fixtures" / "rss_media.xml").read_bytes()
    monkeypatch.setattr(handler, "_get_table", lambda: Table())
    feed_urls = {f["url"] for f in json.loads(handler.FEEDS_FILE.read_text())}
    monkeypatch.setattr(handler.safe_fetch, "fetch", lambda url: feed_xml if url in feed_urls else b"")

    class Context:
        def get_remaining_time_in_millis(self):
            return 280_000

    result = handler.handler({}, Context())

    assert result["feeds_failed"] == 0
    assert result["feeds_read"] == len([f for f in ingest.load_feeds(json.loads(handler.FEEDS_FILE.read_text())) if f.enabled])
    assert written
    metric_lines = [json.loads(l) for l in capsys.readouterr().out.splitlines() if l.startswith('{"_aws"')]
    assert len(metric_lines) == result["feeds_read"]
