"""Ordering and request rules for GET /v1/reels (story 16.F6.2).

Everything here is a pure function: no clock, no randomness, no DynamoDB. The
handler supplies the stored reels, the seed and the snapshot time. The seed,
cursor and spread rules shared with GET /v1/news live in `seeded_feed`.

How the feed is built:
  1. Only reels that were published and stored at or before the snapshot time
     count. Reels that arrive later are invisible to a cursor carrying that
     snapshot, so scrolling never repeats or skips anything.
  2. Reels are grouped by age at the snapshot: under 3 days, 3-7 days, older.
     Groups keep that order (newer first). There is no upper age limit here:
     YouTube items leave the table by their own 14-day expiry, hand-picked
     Instagram items stay until the owner removes them.
  3. Inside a group the order is a shuffle fixed by the seed.
  4. Neighbours from the same channel are avoided where that is possible,
     also across a group boundary.
  5. A page is a slice of that order. The cursor holds the seed, the snapshot
     time and the offset of the next page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from seeded_feed import (  # noqa: F401  (the handler reaches these through reel_feed)
    RequestError,
    decode_cursor,
    encode_cursor,
    parse_limit,
    parse_seed,
    shuffle_by_seed,
    spread_neighbours,
)

CURSOR_SCOPE = "reels"
DEFAULT_LIMIT = 10
MAX_LIMIT = 20
SOURCES = ("youtube", "instagram")
_GROUP_LIMITS = (timedelta(days=3), timedelta(days=7))
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


@dataclass(frozen=True)
class Reel:
    id: str
    source: str
    external_id: str
    permalink: str
    title: str
    author_name: str
    author_url: str
    published_at: datetime
    stored_at: datetime | None


@dataclass(frozen=True)
class ReelsRequest:
    seed: str | None
    cursor: str | None
    limit: int


def parse_request(params: dict[str, str] | None) -> ReelsRequest:
    params = params or {}
    return ReelsRequest(
        seed=parse_seed(params),
        cursor=params.get("cursor"),
        limit=parse_limit(params, DEFAULT_LIMIT, MAX_LIMIT),
    )


def parse_timestamp(text: str) -> datetime:
    return datetime.strptime(text, _TIMESTAMP_FORMAT).replace(tzinfo=timezone.utc)


def parse_reel(row: dict[str, Any]) -> Reel:
    stored_at = row.get("stored_at")
    return Reel(
        id=row["sort_key"],
        source=row["source"],
        external_id=row["external_id"],
        permalink=row["permalink"],
        title=row["title"],
        author_name=row["author_name"],
        author_url=row["author_url"],
        published_at=parse_timestamp(row["published_at"]),
        stored_at=parse_timestamp(stored_at) if stored_at else None,
    )


def _age_groups(reels: list[Reel], snapshot: datetime) -> list[list[Reel]]:
    """Reels visible at the snapshot, split into age groups, newest group first."""
    groups: list[list[Reel]] = [[] for _ in range(len(_GROUP_LIMITS) + 1)]
    for reel in reels:
        age = snapshot - reel.published_at
        if age < timedelta(0) or (reel.stored_at is not None and reel.stored_at > snapshot):
            continue
        index = next((i for i, limit in enumerate(_GROUP_LIMITS) if age < limit), len(_GROUP_LIMITS))
        groups[index].append(reel)
    return groups


def order_reels(reels: list[Reel], seed: str, snapshot: int) -> list[Reel]:
    """The full feed order for one seed and snapshot (epoch seconds)."""
    snapshot_time = datetime.fromtimestamp(snapshot, tz=timezone.utc)
    ordered: list[Reel] = []
    previous_author: str | None = None
    for index, group in enumerate(_age_groups(reels, snapshot_time)):
        shuffled = shuffle_by_seed(group, seed, index, lambda reel: reel.id)
        arranged = spread_neighbours(shuffled, lambda reel: reel.author_url, previous_author)
        ordered.extend(arranged)
        if arranged:
            previous_author = arranged[-1].author_url
    return ordered


def build_page(ordered: list[Reel], offset: int, limit: int) -> list[Reel]:
    return ordered[offset : offset + limit]


def public_reel(reel: Reel) -> dict[str, Any]:
    return {
        "id": reel.id,
        "source": reel.source,
        "external_id": reel.external_id,
        "permalink": reel.permalink,
        "title": reel.title,
        "author_name": reel.author_name,
        "author_url": reel.author_url,
        "published_at": reel.published_at.strftime(_TIMESTAMP_FORMAT),
    }
