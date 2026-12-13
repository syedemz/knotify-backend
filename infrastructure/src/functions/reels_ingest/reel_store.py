"""Reels records and DynamoDB access (story 16.F6.1).

Table layout (read by GET /v1/reels in story 16.F6.2, and written by the
Instagram script in 16.F6.3):

    feed       (partition key)  "kashmir"
    sort_key   (sort key)       "<source>#<external_id>", for example
                                "youtube#dQw4w9WgXcQ"
    source, external_id, permalink, title, author_name, author_url, published_at
    channel_id          YouTube only: the channel the video came from
    duration_seconds    YouTube only
    stored_at           when we stored it
    ttl                 YouTube only: stored_at + 14 days (epoch seconds).
                        Instagram items carry no ttl.

No view counts or other statistics are stored.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import channel_registry
import youtube_api

FEED = "kashmir"
SOURCE_YOUTUBE = "youtube"
YOUTUBE_RETENTION = timedelta(days=14)
_MAX_TITLE_CHARACTERS = 200


def youtube_sort_key(video_id: str) -> str:
    return f"{SOURCE_YOUTUBE}#{video_id}"


def build_youtube_record(video: youtube_api.Video, now: datetime) -> dict[str, Any]:
    return {
        "feed": FEED,
        "sort_key": youtube_sort_key(video.video_id),
        "source": SOURCE_YOUTUBE,
        "external_id": video.video_id,
        "permalink": f"https://www.youtube.com/shorts/{video.video_id}",
        "title": video.title.strip()[:_MAX_TITLE_CHARACTERS],
        "author_name": video.channel_name,
        "author_url": channel_registry.channel_url(video.channel_id),
        "channel_id": video.channel_id,
        "published_at": channel_registry.format_timestamp(video.published_at),
        "duration_seconds": video.duration_seconds,
        "stored_at": channel_registry.format_timestamp(now),
        "ttl": int((now + YOUTUBE_RETENTION).timestamp()),
    }


class ReelStore:
    """The Reels table."""

    def __init__(self, table: Any) -> None:
        self._table = table

    def _query_all(self, **extra: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        request: dict[str, Any] = {
            "KeyConditionExpression": "feed = :feed AND begins_with(sort_key, :prefix)",
            "ExpressionAttributeValues": {":feed": FEED, ":prefix": f"{SOURCE_YOUTUBE}#"},
            **extra,
        }
        while True:
            page = self._table.query(**request)
            rows.extend(page["Items"])
            if "LastEvaluatedKey" not in page:
                return rows
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def known_youtube_ids(self) -> set[str]:
        rows = self._query_all(ProjectionExpression="external_id")
        return {row["external_id"] for row in rows}

    def youtube_items(self) -> list[dict[str, Any]]:
        return self._query_all()

    def put(self, record: dict[str, Any]) -> None:
        self._table.put_item(Item=record)

    def delete(self, sort_key: str) -> None:
        self._table.delete_item(Key={"feed": FEED, "sort_key": sort_key})
