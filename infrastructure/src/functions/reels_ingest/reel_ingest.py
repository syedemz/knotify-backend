"""One ingest run: read every active channel, store new qualifying Shorts (story 16.F6.1).

Flow:
  1. For each active channel read the newest entries of its Shorts-only
     playlist (UUSH...). If that playlist is not there, read the normal uploads
     playlist instead and later keep only videos whose /shorts/<id> address
     does not redirect to /watch. One channel failing is recorded on its row
     and never stops the others.
  2. Ask videos.list about every video not stored yet (50 per call) and drop
     what may not be shown (see youtube_api.disqualification_reason).
  3. Store the rest.

An answer of 403 from the API means the key or the daily quota is gone;
youtube_api raises RunAborted and the run stops at once instead of spending
more units.

The network and both tables are passed in, so the run is tested with fakes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from urllib.parse import urlsplit

import channel_registry
import reel_metrics
import reel_store
import safe_fetch
import youtube_api

SHORTS_ENTRIES_PER_CHANNEL = 10
FALLBACK_ENTRIES_PER_CHANNEL = 30
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

Probe = Callable[[str], tuple[int, str | None]]


@dataclass(frozen=True)
class IngestSummary:
    channels_read: int
    channels_failed: int
    videos_seen: int
    videos_stored: int
    videos_rejected: int


def is_short_by_redirect(video_id: str, probe: Probe) -> bool:
    """A video is not a Short when its /shorts/<id> address redirects to /watch.

    Any failure to find out counts as "not a Short": nothing unverified is stored.
    """
    try:
        status, location = probe(f"https://www.youtube.com/shorts/{video_id}")
    except safe_fetch.FetchError as exc:
        reel_metrics.log_event(logging.INFO, "shorts_probe_failed", reason=exc.reason)
        return False
    return not (
        status in _REDIRECT_STATUSES and location is not None and urlsplit(location).path.startswith("/watch")
    )


def _read_channel(
    api: youtube_api.YouTubeApi, channel_id: str
) -> tuple[list[youtube_api.PlaylistEntry], bool]:
    """The newest entries of the channel and whether the uploads fallback was used."""
    try:
        return (
            api.playlist_entries(
                channel_registry.shorts_playlist_id(channel_id), SHORTS_ENTRIES_PER_CHANNEL
            ),
            False,
        )
    except safe_fetch.FetchError as exc:
        if exc.reason != "http_404":
            raise
    return (
        api.playlist_entries(
            channel_registry.uploads_playlist_id(channel_id), FALLBACK_ENTRIES_PER_CHANNEL
        ),
        True,
    )


def run_ingest(
    channels: list[dict[str, Any]],
    *,
    api: youtube_api.YouTubeApi,
    store: reel_store.ReelStore,
    channel_store: channel_registry.ChannelStore,
    probe: Probe,
    now: datetime,
) -> IngestSummary:
    known = store.known_youtube_ids()
    pending: dict[str, bool] = {}
    seen = 0
    failed = 0

    for channel in channels:
        channel_id = channel["channel_id"]
        try:
            entries, fallback = _read_channel(api, channel_id)
        except (safe_fetch.FetchError, youtube_api.ApiError) as exc:
            failed += 1
            reel_metrics.log_event(logging.WARNING, "channel_failed", channel_id=channel_id, reason=exc.reason)
            channel_store.record_ingest(channel_id, now, exc.reason)
            continue
        channel_store.record_ingest(channel_id, now, None)
        seen += len(entries)
        for entry in entries:
            if entry.video_id not in known and entry.video_id not in pending:
                pending[entry.video_id] = fallback

    resources = api.videos(list(pending))

    stored = 0
    for video_id, from_fallback in pending.items():
        resource = resources.get(video_id)
        if resource is None or youtube_api.disqualification_reason(resource) is not None:
            continue
        if from_fallback and not is_short_by_redirect(video_id, probe):
            continue
        store.put(reel_store.build_youtube_record(youtube_api.to_video(resource), now))
        stored += 1

    return IngestSummary(
        channels_read=len(channels) - failed,
        channels_failed=failed,
        videos_seen=seen,
        videos_stored=stored,
        videos_rejected=len(pending) - stored,
    )
