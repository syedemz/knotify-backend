"""Reads the Reels table and keeps the result in Lambda memory for 5 minutes (story 16.F6.2).

The cache remembers when it was filled. That moment is the "snapshot" of the
data: a cursor carries it, and a later page asks for data filled at or after
it, so every page sees the same reels and the order cannot shift between pages.

Rows are dropped here when their source is switched off (enabled_sources) or
when their `ttl` has passed. DynamoDB removes expired rows up to about 48 hours
late, so the reader must not trust that the table is already clean.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from reel_feed import Reel, parse_reel

CACHE_SECONDS = 300
FEED = "kashmir"


def is_servable(row: dict[str, Any], enabled_sources: frozenset[str], now: int) -> bool:
    if row["source"] not in enabled_sources:
        return False
    ttl = row.get("ttl")
    return ttl is None or int(ttl) > now


class ReelReader:
    """`table` is a boto3 DynamoDB Table (or anything with the same `query`); `clock` returns the current UTC time."""

    def __init__(self, table: Any, clock: Callable[[], datetime], enabled_sources: frozenset[str]) -> None:
        self._table = table
        self._clock = clock
        self._enabled_sources = enabled_sources
        self._cached: tuple[int, list[Reel]] | None = None

    def load(self, not_before: int | None) -> tuple[int, list[Reel]]:
        """Return (snapshot seconds, servable reels), filled no earlier than `not_before`."""
        now = int(self._clock().timestamp())
        cached = self._cached
        if cached and now - cached[0] < CACHE_SECONDS and (not_before is None or cached[0] >= not_before):
            return cached
        self._cached = (now, self._query_servable(now))
        return self._cached

    def _query_servable(self, now: int) -> list[Reel]:
        request: dict[str, Any] = {
            "KeyConditionExpression": "feed = :feed",
            "ExpressionAttributeValues": {":feed": FEED},
        }
        reels: list[Reel] = []
        while True:
            page = self._table.query(**request)
            reels.extend(parse_reel(row) for row in page["Items"] if is_servable(row, self._enabled_sources, now))
            if "LastEvaluatedKey" not in page:
                return reels
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]
