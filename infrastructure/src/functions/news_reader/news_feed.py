"""Ordering, paging and cursor rules for GET /v1/news (story 16.F5.2).

Everything here is a pure function: no clock, no randomness, no DynamoDB. The
handler supplies the stored articles, the seed and the snapshot time.

How the feed is built:
  1. Only articles published at or before the snapshot time count. Articles
     that arrive later are invisible to a cursor that carries that snapshot, so
     scrolling never repeats or skips anything.
  2. Articles are grouped by age at the snapshot: under 6 h, 6-24 h, 24-48 h.
     Groups keep that order (freshest first).
  3. Fewer than 20 articles under 48 h: a fourth group (48 h - 7 days) is added.
  4. Inside a group the order is a shuffle fixed by the seed (sha256 of
     seed + article id), so one seed always gives one order.
  5. Neighbours that share a source are avoided where that is possible.
     Possible means the rest can still be arranged without a clash.
  6. A page is a slice of that order. The cursor holds category, seed,
     snapshot time and the offset of the next page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from seeded_feed import (  # noqa: F401  (the handler reaches these through news_feed)
    RequestError,
    decode_cursor,
    encode_cursor,
    parse_limit,
    parse_seed,
    shuffle_by_seed,
    spread_neighbours,
)

CATEGORIES = ("kashmir", "international")
DEFAULT_LIMIT = 20
MAX_LIMIT = 30
MIN_FRESH_ARTICLES = 20
MAX_AGE = timedelta(days=7)
_GROUP_LIMITS = (timedelta(hours=6), timedelta(hours=24), timedelta(hours=48))


@dataclass(frozen=True)
class Article:
    id: str
    title: str
    snippet: str
    source: str
    url: str
    image_url: str | None
    published_at: datetime


@dataclass(frozen=True)
class NewsRequest:
    category: str
    seed: str | None
    cursor: str | None
    limit: int


def parse_request(params: dict[str, str] | None) -> NewsRequest:
    params = params or {}
    category = params.get("category")
    if category not in CATEGORIES:
        raise RequestError("invalid_category")
    return NewsRequest(
        category=category,
        seed=parse_seed(params),
        cursor=params.get("cursor"),
        limit=parse_limit(params, DEFAULT_LIMIT, MAX_LIMIT),
    )


def _age_groups(articles: list[Article], snapshot: datetime) -> list[list[Article]]:
    """Articles published by the snapshot, split into age groups, freshest group first."""
    groups: list[list[Article]] = [[] for _ in range(len(_GROUP_LIMITS) + 1)]
    for article in articles:
        age = snapshot - article.published_at
        if age < timedelta(0) or age > MAX_AGE:
            continue
        index = next((i for i, limit in enumerate(_GROUP_LIMITS) if age < limit), len(_GROUP_LIMITS))
        groups[index].append(article)

    if sum(len(group) for group in groups[:-1]) >= MIN_FRESH_ARTICLES:
        groups.pop()
    return groups


def order_articles(articles: list[Article], seed: str, snapshot: int) -> list[Article]:
    """The full feed order for one seed and snapshot (epoch seconds)."""
    snapshot_time = datetime.fromtimestamp(snapshot, tz=timezone.utc)
    ordered: list[Article] = []
    previous_source: str | None = None
    for index, group in enumerate(_age_groups(articles, snapshot_time)):
        shuffled = shuffle_by_seed(group, seed, index, lambda article: article.id)
        arranged = spread_neighbours(shuffled, lambda article: article.source, previous_source)
        ordered.extend(arranged)
        if arranged:
            previous_source = arranged[-1].source
    return ordered


def build_page(ordered: list[Article], offset: int, limit: int) -> list[Article]:
    return ordered[offset : offset + limit]


def public_article(article: Article) -> dict[str, Any]:
    return {
        "id": article.id,
        "title": article.title,
        "snippet": article.snippet,
        "source": article.source,
        "image_url": article.image_url,
        "url": article.url,
        "published_at": article.published_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
