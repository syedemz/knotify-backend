"""One ingest run: read every enabled feed, store the new articles (story 16.F5.1).

Flow, in four phases:
  1. Fetch and parse all enabled feeds, a few at a time. One feed failing is
     recorded and never stops the others.
  2. In the calling thread: emit the per-feed metrics, take the 10 newest items
     of each feed that are at most 7 days old, and drop every URL already
     stored (or already seen in this run through another feed).
  3. For the new articles without a feed image, fetch the article page once and
     read its og:image.
  4. Write the new articles.

Everything that touches the network or the table is passed in, so the run is
tested with saved feeds and fakes.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Iterable

import article_store
import feed_parser
import safe_fetch

logger = logging.getLogger("news_ingest")

CATEGORIES = ("kashmir", "international")
ITEMS_PER_FEED = 10
MAX_ARTICLE_AGE = timedelta(days=7)
WORKER_THREADS = 8



def log_event(level: int, message: str, **fields: object) -> None:
    """One structured JSON log line with a level, a source and a message."""
    logger.log(
        level,
        json.dumps(
            {"level": logging.getLevelName(level), "source": "news_ingest", "message": message, **fields}
        ),
    )


Fetch = Callable[[str], bytes]
EmitFeedMetric = Callable[["Feed", int, bool], None]


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    category: str
    enabled: bool


@dataclass(frozen=True)
class IngestSummary:
    feeds_read: int
    feeds_failed: int
    articles_stored: int
    articles_already_known: int


@dataclass(frozen=True)
class _FeedOutcome:
    feed: Feed
    items: list[tuple[feed_parser.FeedItem, datetime]]
    failure: str | None


def load_feeds(entries: list[dict]) -> list[Feed]:
    """Validate the reviewed feed list. A mistake in the file fails the run loudly."""
    feeds: list[Feed] = []
    for entry in entries:
        if set(entry) != {"name", "url", "category", "enabled"}:
            raise ValueError(f"feed entry has unexpected fields: {sorted(entry)}")
        feed = Feed(entry["name"], entry["url"], entry["category"], entry["enabled"])
        if not feed.name.strip() or not isinstance(feed.enabled, bool):
            raise ValueError(f"feed entry is invalid: {entry}")
        if feed.category not in CATEGORIES:
            raise ValueError(f"unknown category for {feed.name}: {feed.category}")
        if not feed.url.startswith("https://"):
            raise ValueError(f"feed {feed.name} must use https")
        feeds.append(feed)
    if len({feed.name for feed in feeds}) != len(feeds):
        raise ValueError("feed names must be unique")
    if len({feed.url for feed in feeds}) != len(feeds):
        raise ValueError("feed urls must be unique")
    return feeds


def select_recent(
    items: Iterable[feed_parser.FeedItem], now: datetime
) -> list[tuple[feed_parser.FeedItem, datetime]]:
    """The 10 newest items, each with its published time clamped, none older than 7 days."""
    dated = [
        (item, article_store.clamp_published(item.published_at, now)) for item in items
    ]
    newest = sorted(dated, key=lambda pair: pair[1], reverse=True)[:ITEMS_PER_FEED]
    return [pair for pair in newest if now - pair[1] <= MAX_ARTICLE_AGE]


def _read_feed(feed: Feed, fetch: Fetch, now: datetime) -> _FeedOutcome:
    try:
        items = feed_parser.parse_feed(fetch(feed.url), base_url=feed.url)
    except (safe_fetch.FetchError, feed_parser.FeedParseError) as exc:
        reason = exc.reason if isinstance(exc, safe_fetch.FetchError) else str(exc)
        return _FeedOutcome(feed, [], reason)
    except Exception:
        # One broken feed must never stop the others; the failure is logged
        # with its traceback and counted in the feed's metric.
        log_event(logging.ERROR, "feed_unexpected_error", feed=feed.name)
        logger.exception("feed_unexpected_error_traceback")
        return _FeedOutcome(feed, [], "unexpected_error")
    return _FeedOutcome(feed, select_recent(items, now), None)


def _page_image(
    url: str, fetch: Fetch, deadline: float, clock: Callable[[], float]
) -> str | None:
    if not url.startswith("https://") or clock() > deadline:
        return None
    try:
        return feed_parser.find_og_image(fetch(url), url)
    except safe_fetch.FetchError as exc:
        log_event(logging.INFO, "og_image_unavailable", reason=exc.reason)
        return None


def run_ingest(
    feeds: list[Feed],
    *,
    fetch: Fetch,
    store: article_store.NewsStore,
    now: datetime,
    deadline: float,
    clock: Callable[[], float],
    emit_feed_metric: EmitFeedMetric,
) -> IngestSummary:
    enabled = [feed for feed in feeds if feed.enabled]
    with ThreadPoolExecutor(max_workers=WORKER_THREADS) as pool:
        outcomes = list(pool.map(lambda feed: _read_feed(feed, fetch, now), enabled))

        known: dict[str, set[str]] = {}
        pending: list[tuple[Feed, feed_parser.FeedItem, datetime]] = []
        already_known = 0
        for outcome in outcomes:
            emit_feed_metric(outcome.feed, len(outcome.items), outcome.failure is not None)
            if outcome.failure:
                log_event(
                    logging.WARNING, "feed_failed", feed=outcome.feed.name, reason=outcome.failure
                )
                continue
            category = outcome.feed.category
            if category not in known:
                known[category] = store.known_url_hashes(category, now)
            for item, published_at in outcome.items:
                digest = article_store.url_hash(item.url)
                if digest in known[category]:
                    already_known += 1
                    continue
                known[category].add(digest)
                pending.append((outcome.feed, item, published_at))

        images = list(
            pool.map(
                lambda entry: entry[1].image_url
                or _page_image(entry[1].url, fetch, deadline, clock),
                pending,
            )
        )

    for (feed, item, published_at), image_url in zip(pending, images):
        store.put(
            article_store.build_record(
                category=feed.category,
                source=feed.name,
                title=item.title,
                snippet=item.snippet,
                url=item.url,
                image_url=image_url,
                published_at=published_at,
            )
        )

    return IngestSummary(
        feeds_read=sum(1 for outcome in outcomes if outcome.failure is None),
        feeds_failed=sum(1 for outcome in outcomes if outcome.failure is not None),
        articles_stored=len(pending),
        articles_already_known=already_known,
    )
