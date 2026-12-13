"""The daily recheck of every stored YouTube video (story 16.F6.1).

A stored video is removed when
  - its channel is no longer `active` (disabled, rejected or removed), or
  - videos.list no longer returns it (deleted or private), or
  - it no longer qualifies (not embeddable, made for kids, age restricted,
    blocked in India, ...).

If the API call fails nothing is removed: an unanswered question is not a reason
to delete.

A stored Instagram reel (story 16.F6.3) is removed when oEmbed says it is deleted,
private, no longer embeddable or no longer a video. An oEmbed call that gets no
usable answer (rate limit, outage) keeps the reel until the next daily run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

import channel_registry
import reel_instagram
import reel_metrics
import reel_store
import youtube_api


@dataclass(frozen=True)
class RecheckSummary:
    videos_rechecked: int
    videos_removed: int


def run_recheck(
    channels: list[dict[str, Any]], *, api: youtube_api.YouTubeApi, store: reel_store.ReelStore
) -> RecheckSummary:
    active = {
        channel["channel_id"] for channel in channels if channel["status"] == channel_registry.STATUS_ACTIVE
    }
    items = store.youtube_items()
    removals: dict[str, str] = {}

    for item in items:
        if item["channel_id"] not in active:
            removals[item["sort_key"]] = "channel_not_active"

    to_check = [item for item in items if item["sort_key"] not in removals]
    resources = api.videos([item["external_id"] for item in to_check])
    for item in to_check:
        resource = resources.get(item["external_id"])
        if resource is None:
            removals[item["sort_key"]] = "gone"
            continue
        reason = youtube_api.disqualification_reason(resource)
        if reason is not None:
            removals[item["sort_key"]] = reason

    for sort_key, reason in removals.items():
        store.delete(sort_key)
        reel_metrics.log_event(logging.INFO, "reel_removed", sort_key=sort_key, reason=reason)
    return RecheckSummary(videos_rechecked=len(to_check), videos_removed=len(removals))


@dataclass(frozen=True)
class InstagramRecheckSummary:
    instagram_rechecked: int
    instagram_removed: int
    instagram_unanswered: int


def run_instagram_recheck(
    *, store: reel_store.ReelStore, check: Callable[[str], reel_instagram.Verdict]
) -> InstagramRecheckSummary:
    """Ask oEmbed about every stored Instagram reel; delete the ones it refuses."""
    items = store.instagram_items()
    removed = unanswered = 0
    for item in items:
        verdict = check(item["external_id"])
        if verdict.outcome == reel_instagram.OK:
            continue
        if verdict.outcome == reel_instagram.NO_ANSWER:
            unanswered += 1
            reel_metrics.log_event(
                logging.WARNING, "instagram_recheck_unanswered", sort_key=item["sort_key"], detail=verdict.detail
            )
            continue
        store.delete(item["sort_key"])
        removed += 1
        reel_metrics.log_event(
            logging.INFO, "reel_removed", sort_key=item["sort_key"], reason=verdict.outcome
        )
    return InstagramRecheckSummary(
        instagram_rechecked=len(items), instagram_removed=removed, instagram_unanswered=unanswered
    )
