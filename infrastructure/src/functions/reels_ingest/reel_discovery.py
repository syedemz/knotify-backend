"""The daily discovery job (story 16.F6.1).

Runs the keyword searches in `reel_search_terms.json` (at most 40 a day, strict
safe search) and writes every channel that is not in ReelChannels yet as a
`candidate`. Nothing found here is ever shown: Kashmir is a conflict topic and
unreviewed search results could put violent or political clips in a matrimonial
app. A candidate goes live only after `manage_channels approve`, and a
`rejected` channel stays in the table so it is never suggested again.

The videos that were found are not stored. Only the channel row is, with the
numbers a reviewer needs: subscribers (when public), Shorts published in the
last 30 days and up to three sample titles.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

import channel_registry
import reel_metrics
import safe_fetch
import youtube_api

MAX_SEARCHES_PER_DAY = 40
MAX_NEW_CANDIDATES_PER_RUN = 50
SEARCH_WINDOW = timedelta(days=30)
SAMPLE_TITLES = 3
UNREVIEWED_CATEGORY = "uncategorized"


@dataclass(frozen=True)
class DiscoverySummary:
    searches_run: int
    candidates_added: int


def load_search_terms(entries: list[str]) -> list[str]:
    """Validate the configured search list. A mistake in the file fails the run loudly."""
    terms = [term.strip() for term in entries]
    if not terms or any(not term for term in terms):
        raise ValueError("search terms must be a non-empty list of non-empty strings")
    if len({term.lower() for term in terms}) != len(terms):
        raise ValueError("search terms must be unique")
    if len(terms) > MAX_SEARCHES_PER_DAY:
        raise ValueError(f"at most {MAX_SEARCHES_PER_DAY} search terms are allowed (quota)")
    return terms


def _recent_shorts(api: youtube_api.YouTubeApi, channel_id: str, now: datetime) -> int | None:
    try:
        entries = api.playlist_entries(channel_registry.shorts_playlist_id(channel_id), 10)
    except safe_fetch.FetchError:
        return None
    return sum(1 for entry in entries if now - entry.published_at <= SEARCH_WINDOW)


def run_discovery(
    terms: list[str],
    *,
    api: youtube_api.YouTubeApi,
    channel_store: channel_registry.ChannelStore,
    now: datetime,
) -> DiscoverySummary:
    known = {row["channel_id"] for row in channel_store.list_all()}
    titles: dict[str, list[str]] = defaultdict(list)
    found_via: dict[str, set[str]] = defaultdict(set)
    searches = 0

    for term in terms:
        try:
            hits = api.search_short_videos(term, now - SEARCH_WINDOW)
        except safe_fetch.FetchError as exc:
            reel_metrics.log_event(logging.WARNING, "search_failed", term=term, reason=exc.reason)
            continue
        searches += 1
        for hit in hits:
            if hit.channel_id not in known:
                titles[hit.channel_id].append(hit.title)
                found_via[hit.channel_id].add(term)

    ranked = sorted(titles, key=lambda channel_id: (-len(titles[channel_id]), channel_id))
    chosen = ranked[:MAX_NEW_CANDIDATES_PER_RUN]
    profiles = api.channel_profiles(chosen)

    added = 0
    for channel_id in chosen:
        profile = profiles.get(channel_id)
        if profile is None or profile.handle is None:
            continue
        try:
            row = channel_registry.build_channel_row(
                channel_id=channel_id,
                handle=profile.handle,
                name=profile.name,
                category=UNREVIEWED_CATEGORY,
                status=channel_registry.STATUS_CANDIDATE,
                added_by=channel_registry.DISCOVERY_ACTOR,
                now=now,
            )
        except channel_registry.RegistryError as exc:
            reel_metrics.log_event(logging.INFO, "candidate_skipped", channel_id=channel_id, reason=str(exc))
            continue
        row["sample_titles"] = titles[channel_id][:SAMPLE_TITLES]
        row["found_via"] = sorted(found_via[channel_id])
        recent = _recent_shorts(api, channel_id, now)
        if recent is not None:
            row["recent_shorts"] = recent
        if profile.subscriber_count is not None:
            row["subscriber_count"] = profile.subscriber_count
        if channel_store.add(row):
            added += 1
    return DiscoverySummary(searches_run=searches, candidates_added=added)
