"""Reads recent NewsArticles rows and keeps them in Lambda memory for 5 minutes (story 16.F5.2).

The cache is per category and remembers when it was filled. That moment is the
"snapshot" of the data: a cursor carries it, and a later page asks for data
filled at or after it, so every page sees every article published up to the
snapshot and the order cannot shift between pages.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from news_feed import MAX_AGE, Article

CACHE_SECONDS = 300
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_article(row: dict[str, Any]) -> Article:
    return Article(
        id=row["id"],
        title=row["title"],
        snippet=row.get("snippet", ""),
        source=row["source"],
        url=row["url"],
        image_url=row.get("image_url"),
        published_at=datetime.strptime(row["published_at"], _TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc),
    )


class NewsReader:
    """`table` is a boto3 DynamoDB Table (or anything with the same `query`); `clock` returns the current UTC time."""

    def __init__(self, table: Any, clock: Callable[[], datetime]) -> None:
        self._table = table
        self._clock = clock
        self._cache: dict[str, tuple[int, list[Article]]] = {}

    def load(self, category: str, not_before: int | None) -> tuple[int, list[Article]]:
        """Return (snapshot seconds, last 7 days of articles), filled no earlier than `not_before`."""
        now = int(self._clock().timestamp())
        cached = self._cache.get(category)
        if cached and now - cached[0] < CACHE_SECONDS and (not_before is None or cached[0] >= not_before):
            return cached
        filled = (now, self._query_recent(category, now))
        self._cache[category] = filled
        return filled

    def _query_recent(self, category: str, now: int) -> list[Article]:
        oldest = datetime.fromtimestamp(now, tz=timezone.utc) - MAX_AGE
        request: dict[str, Any] = {
            "KeyConditionExpression": "#category = :category AND sort_key >= :oldest",
            "ExpressionAttributeNames": {"#category": "category"},
            "ExpressionAttributeValues": {":category": category, ":oldest": oldest.strftime(_TIMESTAMP_FORMAT)},
            "ScanIndexForward": False,
        }
        articles: list[Article] = []
        while True:
            page = self._table.query(**request)
            articles.extend(parse_article(row) for row in page["Items"])
            if "LastEvaluatedKey" not in page:
                return articles
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]
