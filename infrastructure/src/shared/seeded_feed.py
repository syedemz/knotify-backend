"""Seeded paging rules shared by the feed endpoints (GET /v1/news, GET /v1/reels).

Everything here is a pure function: no clock, no randomness, no DynamoDB.

  seed     Same seed, same order. Validated here; a request without one gets a
           server-made seed that then lives inside the cursor.
  cursor   Opaque token {version, scope, seed, snapshot, offset, checksum}. The
           scope names the feed (a news category, "reels") so a cursor cannot
           be used on another feed. The snapshot is the moment the data was
           read: items that appear later are not part of that scroll, so pages
           never repeat or skip an item.
  shuffle  Order inside one age group, fixed by the seed.
  spread   Reorder so neighbours with the same key (source, channel) are apart
           wherever that is possible.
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
from typing import Any, Callable, TypeVar

CURSOR_LIFETIME_SECONDS = 24 * 3600
_CLOCK_SKEW_SECONDS = 60
_SEED_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_CURSOR_LENGTH = 512
_MAX_OFFSET = 100_000
_CURSOR_VERSION = 1

T = TypeVar("T")


class RequestError(Exception):
    """A client mistake. `code` is the error string returned in the 400 body."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CursorState:
    seed: str
    snapshot: int
    offset: int


def parse_seed(params: dict[str, str]) -> str | None:
    seed = params.get("seed")
    if seed is not None and not _SEED_PATTERN.match(seed):
        raise RequestError("invalid_seed")
    return seed


def parse_limit(params: dict[str, str], default: int, maximum: int) -> int:
    if "limit" not in params:
        return default
    raw = params["limit"]
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= maximum:
        raise RequestError("invalid_limit")
    return int(raw)


def checksum(scope: str, seed: str, snapshot: int, offset: int) -> str:
    text = f"{_CURSOR_VERSION}|{scope}|{seed}|{snapshot}|{offset}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def encode_cursor(scope: str, seed: str, snapshot: int, offset: int) -> str:
    payload = {
        "v": _CURSOR_VERSION,
        "c": scope,
        "s": seed,
        "t": snapshot,
        "o": offset,
        "k": checksum(scope, seed, snapshot, offset),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _is_plain_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def decode_cursor(token: str, scope: str, requested_seed: str | None, now: int) -> CursorState:
    """Check a cursor and return its state, or raise RequestError.

    The checksum catches edits and damage; it is not a secret, so it does not
    stop someone building a valid cursor on purpose. That is harmless here: the
    only things a cursor controls are which public items come next.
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
    cursor_scope, seed, snapshot, offset = (payload.get(k) for k in ("c", "s", "t", "o"))
    stored_checksum = payload.get("k")
    if (
        payload.get("v") != _CURSOR_VERSION
        or not isinstance(cursor_scope, str)
        or not isinstance(seed, str)
        or not _SEED_PATTERN.match(seed)
        or not _is_plain_int(snapshot)
        or not _is_plain_int(offset)
        or not 0 < offset <= _MAX_OFFSET
        or not isinstance(stored_checksum, str)
    ):
        raise RequestError("invalid_cursor")
    if not hmac.compare_digest(stored_checksum, checksum(cursor_scope, seed, snapshot, offset)):
        raise RequestError("invalid_cursor")

    if cursor_scope != scope or (requested_seed is not None and requested_seed != seed):
        raise RequestError("invalid_cursor")
    if snapshot > now + _CLOCK_SKEW_SECONDS:
        raise RequestError("invalid_cursor")
    if now - snapshot > CURSOR_LIFETIME_SECONDS:
        raise RequestError("cursor_expired")

    return CursorState(seed=seed, snapshot=snapshot, offset=offset)


def shuffle_by_seed(group: list[T], seed: str, group_index: int, item_id: Callable[[T], str]) -> list[T]:
    """One fixed order per seed and group, whatever order `group` arrives in."""

    def rank(item: T) -> tuple[str, str]:
        digest = hashlib.sha256(f"{seed}\x00{group_index}\x00{item_id(item)}".encode("utf-8")).hexdigest()
        return digest, item_id(item)

    return sorted(group, key=rank)


def _can_finish_without_clash(counts: Counter[str], taken_key: str, left: int) -> bool:
    """After taking one item with `taken_key`, can `left` more be placed with no neighbours sharing a key?"""
    for key, count in counts.items():
        remaining = count - 1 if key == taken_key else count
        room = left // 2 if key == taken_key else (left + 1) // 2
        if remaining > room:
            return False
    return True


def spread_neighbours(
    shuffled: list[T], key_of: Callable[[T], str], previous_key: str | None
) -> list[T]:
    """Reorder minimally so neighbours differ in key, keeping the shuffle where it is already fine."""
    remaining = list(shuffled)
    counts = Counter(key_of(item) for item in remaining)
    arranged: list[T] = []

    while remaining:
        left = len(remaining) - 1
        choice = None
        most_frequent = None
        for index, item in enumerate(remaining):
            key = key_of(item)
            if key == previous_key:
                continue
            if most_frequent is None or counts[key] > counts[key_of(remaining[most_frequent])]:
                most_frequent = index
            if _can_finish_without_clash(counts, key, left):
                choice = index
                break
        if choice is None:
            choice = most_frequent if most_frequent is not None else 0

        item = remaining.pop(choice)
        counts[key_of(item)] -= 1
        arranged.append(item)
        previous_key = key_of(item)
    return arranged
