"""knotify-news-ingest Lambda handler (story 16.F5.1).

Started by an EventBridge schedule (default hourly). Reads the reviewed feed
list `news_feeds.json`, takes the newest items of each enabled feed and stores
the new ones in the NewsArticles table. See ingest.py for the flow.

Not VPC-attached: it needs the public internet and talks to DynamoDB only.
Per-feed metrics are written as CloudWatch Embedded Metric Format log lines,
so no extra IAM permission is needed; the alarm on "a feed yields nothing for
24 hours" reads the `ItemsUsable` metric (namespace Knotify/News, dimension
FeedName).
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import article_store
import ingest
import safe_fetch

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(message)s")
METRIC_NAMESPACE = "Knotify/News"
FEEDS_FILE = Path(__file__).with_name("news_feeds.json")
_SPARE_SECONDS = 20.0
_table = None


def _get_table():
    global _table
    if _table is None:
        import boto3  # deferred: not installed in the unit-test environment

        _table = boto3.resource("dynamodb").Table(os.environ["NEWS_TABLE_NAME"])
    return _table


def feed_metric_line(feed: ingest.Feed, items_usable: int, failed: bool, now: datetime) -> str:
    """CloudWatch Embedded Metric Format line for one feed."""
    return json.dumps(
        {
            "_aws": {
                "Timestamp": int(now.timestamp() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": METRIC_NAMESPACE,
                        "Dimensions": [["FeedName"]],
                        "Metrics": [
                            {"Name": "ItemsUsable", "Unit": "Count"},
                            {"Name": "FetchFailed", "Unit": "Count"},
                        ],
                    }
                ],
            },
            "FeedName": feed.name,
            "ItemsUsable": items_usable,
            "FetchFailed": 1 if failed else 0,
        }
    )


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    feeds = ingest.load_feeds(json.loads(FEEDS_FILE.read_text(encoding="utf-8")))
    deadline = time.monotonic() + context.get_remaining_time_in_millis() / 1000 - _SPARE_SECONDS

    summary = ingest.run_ingest(
        feeds,
        fetch=safe_fetch.fetch,
        store=article_store.NewsStore(_get_table()),
        now=now,
        deadline=deadline,
        clock=time.monotonic,
        emit_feed_metric=lambda feed, usable, failed: print(
            feed_metric_line(feed, usable, failed, now)
        ),
    )
    ingest.log_event(
        logging.INFO,
        "ingest_finished",
        feeds_read=summary.feeds_read,
        feeds_failed=summary.feeds_failed,
        articles_stored=summary.articles_stored,
        articles_already_known=summary.articles_already_known,
    )
    return {
        "feeds_read": summary.feeds_read,
        "feeds_failed": summary.feeds_failed,
        "articles_stored": summary.articles_stored,
    }
