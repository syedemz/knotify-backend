"""NewsArticles records and DynamoDB access for the news ingest (story 16.F5.1).

Table layout (read by GET /v1/news in story 16.F5.2):

    category   (partition key)  "kashmir" | "international"
    sort_key   (sort key)       "<published_at>#<url hash>", published_at as
                                "2026-12-13T10:15:00Z", so a descending query
                                returns the newest article first
    id, title, snippet, source, url, published_at, image_url (absent when none)
    ttl        epoch seconds, published time + 7 days

The builders are pure. `NewsStore` is the only part that touches DynamoDB and
takes the table as an argument.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit

RETENTION = timedelta(days=7)
_URL_HASH_CHARACTERS = 32
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def normalize_url(url: str) -> str:
    """Same article, same string: lower-case scheme and host, fragment removed."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def url_hash(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()[:_URL_HASH_CHARACTERS]


def format_timestamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_TIMESTAMP_FORMAT)


def sort_key(published_at: datetime, url: str) -> str:
    return f"{format_timestamp(published_at)}#{url_hash(url)}"


def hash_from_sort_key(key: str) -> str:
    return key.split("#", 1)[1]


def clamp_published(published_at: datetime | None, now: datetime) -> datetime:
    """A missing date counts as now; a date in the future is pulled back to now."""
    if published_at is None or published_at > now:
        return now
    return published_at


def build_record(
    *,
    category: str,
    source: str,
    title: str,
    snippet: str,
    url: str,
    image_url: str | None,
    published_at: datetime,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "category": category,
        "sort_key": sort_key(published_at, url),
        "id": url_hash(url),
        "title": title,
        "snippet": snippet,
        "source": source,
        "url": url,
        "published_at": format_timestamp(published_at),
        "ttl": int((published_at + RETENTION).timestamp()),
    }
    if image_url:
        record["image_url"] = image_url
    return record


class NewsStore:
    """The NewsArticles table: which articles exist, and writing new ones."""

    def __init__(self, table: Any) -> None:
        self._table = table

    def known_url_hashes(self, category: str, now: datetime) -> set[str]:
        """Hashes of every stored article of `category` published in the last 7 days."""
        oldest = format_timestamp(now - RETENTION)
        hashes: set[str] = set()
        request: dict[str, Any] = {
            "KeyConditionExpression": "#category = :category AND sort_key >= :oldest",
            "ExpressionAttributeNames": {"#category": "category"},
            "ExpressionAttributeValues": {":category": category, ":oldest": oldest},
            "ProjectionExpression": "sort_key",
        }
        while True:
            page = self._table.query(**request)
            hashes.update(hash_from_sort_key(row["sort_key"]) for row in page["Items"])
            if "LastEvaluatedKey" not in page:
                return hashes
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def put(self, record: dict[str, Any]) -> None:
        self._table.put_item(Item=record)
