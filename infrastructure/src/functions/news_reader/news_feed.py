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

import base64
import binascii
import hashlib
import hmac
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

CATEGORIES = ("kashmir", "international")
DEFAULT_LIMIT = 20
MAX_LIMIT = 30
MIN_FRESH_ARTICLES = 20
MAX_AGE = timedelta(days=7)
CURSOR_LIFETIME_SECONDS = 24 * 3600
_CLOCK_SKEW_SECONDS = 60
_GROUP_LIMITS = (timedelta(hours=6), timedelta(hours=24), timedelta(hours=48))
_SEED_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_CURSOR_LENGTH = 512
_MAX_OFFSET = 100_000
_CURSOR_VERSION = 1


class RequestError(Exception):
    """A client mistake. `code` is the error string returned in the 400 body."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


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


@dataclass(frozen=True)
class CursorState:
    seed: str
    snapshot: int
    offset: int


def parse_request(params: dict[str, str] | None) -> NewsRequest:
    params = params or {}
    category = params.get("category")
    if category not in CATEGORIES:
        raise RequestError("invalid_category")

    seed = params.get("seed")
    if seed is not None and not _SEED_PATTERN.match(seed):
        raise RequestError("invalid_seed")

    limit = DEFAULT_LIMIT
    if "limit" in params:
        raw = params["limit"]
        if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= MAX_LIMIT:
            raise RequestError("invalid_limit")
        limit = int(raw)

    return NewsRequest(category=category, seed=seed, cursor=params.get("cursor"), limit=limit)


def _checksum(category: str, seed: str, snapshot: int, offset: int) -> str:
    text = f"{_CURSOR_VERSION}|{category}|{seed}|{snapshot}|{offset}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def encode_cursor(category: str, seed: str, snapshot: int, offset: int) -> str:
    payload = {
        "v": _CURSOR_VERSION,
        "c": category,
        "s": seed,
        "t": snapshot,
        "o": offset,
        "k": _checksum(category, seed, snapshot, offset),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def decode_cursor(token: str, category: str, requested_seed: str | None, now: int) -> CursorState:
    """Check a cursor and return its state, or raise RequestError.

    The checksum catches edits and damage; it is not a secret, so it does not
    stop someone building a valid cursor on purpose. That is harmless here: the
    only things a cursor controls are which public articles come next.
    """
    if len(token) > _MAX_CURSOR_LENGTH:
        raise RequestError("invalid_cursor")
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, binascii.Error, UnicodeError):
        raise RequestError("invalid_cursor") from None

    if not isinstance(payload, dict):
        raise RequestError("invalid_cursor")
    cursor_category, seed, snapshot, offset = (payload.get(k) for k in ("c", "s", "t", "o"))
    checksum = payload.get("k")
    if (
        payload.get("v") != _CURSOR_VERSION
        or cursor_category not in CATEGORIES
        or not isinstance(seed, str)
        or not _SEED_PATTERN.match(seed)
        or not _is_plain_int(snapshot)
        or not _is_plain_int(offset)
        or not 0 < offset <= _MAX_OFFSET
        or not isinstance(checksum, str)
    ):
        raise RequestError("invalid_cursor")
    if not hmac.compare_digest(checksum, _checksum(cursor_category, seed, snapshot, offset)):
        raise RequestError("invalid_cursor")

    if cursor_category != category or (requested_seed is not None and requested_seed != seed):
        raise RequestError("invalid_cursor")
    if snapshot > now + _CLOCK_SKEW_SECONDS:
        raise RequestError("invalid_cursor")
    if now - snapshot > CURSOR_LIFETIME_SECONDS:
        raise RequestError("cursor_expired")

    return CursorState(seed=seed, snapshot=snapshot, offset=offset)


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


def _shuffle(group: list[Article], seed: str, group_index: int) -> list[Article]:
    def rank(article: Article) -> tuple[str, str]:
        digest = hashlib.sha256(f"{seed}\x00{group_index}\x00{article.id}".encode("utf-8")).hexdigest()
        return digest, article.id

    return sorted(group, key=rank)


def _can_finish_without_clash(counts: Counter[str], taken_source: str, left: int) -> bool:
    """After taking one article of `taken_source`, can `left` more be placed with no neighbours sharing a source?"""
    for source, count in counts.items():
        remaining = count - 1 if source == taken_source else count
        room = left // 2 if source == taken_source else (left + 1) // 2
        if remaining > room:
            return False
    return True


def _spread_sources(shuffled: list[Article], previous_source: str | None) -> list[Article]:
    """Reorder minimally so neighbours differ in source, keeping the shuffle where it is already fine."""
    remaining = list(shuffled)
    counts = Counter(article.source for article in remaining)
    arranged: list[Article] = []

    while remaining:
        left = len(remaining) - 1
        choice = None
        most_frequent = None
        for index, article in enumerate(remaining):
            if article.source == previous_source:
                continue
            if most_frequent is None or counts[article.source] > counts[remaining[most_frequent].source]:
                most_frequent = index
            if _can_finish_without_clash(counts, article.source, left):
                choice = index
                break
        if choice is None:
            choice = most_frequent if most_frequent is not None else 0

        article = remaining.pop(choice)
        counts[article.source] -= 1
        arranged.append(article)
        previous_source = article.source
    return arranged


def order_articles(articles: list[Article], seed: str, snapshot: int) -> list[Article]:
    """The full feed order for one seed and snapshot (epoch seconds)."""
    snapshot_time = datetime.fromtimestamp(snapshot, tz=timezone.utc)
    ordered: list[Article] = []
    previous_source: str | None = None
    for index, group in enumerate(_age_groups(articles, snapshot_time)):
        arranged = _spread_sources(_shuffle(group, seed, index), previous_source)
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
