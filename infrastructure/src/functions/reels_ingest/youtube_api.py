"""YouTube Data API v3 access for the reels ingest (story 16.F6.1).

Only the calls the ingest needs. Every call goes through an injected
`fetch(url) -> bytes` (safe_fetch with the API key in a request header, so the
key is never part of a URL or a log line) and is counted in a `QuotaMeter`:
the API gives no way to read the remaining quota, so we count our own units and
alarm on the total.

Quota costs (official): channels.list, playlistItems.list and videos.list cost
1 unit per call, search.list costs 100.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterable
from urllib.parse import urlencode

import safe_fetch

API_BASE = "https://www.googleapis.com/youtube/v3"
USER_AGENT = "KnotifyReelsIngest/1.0 (YouTube Shorts curation for the Knotify app)"
MAX_SHORT_SECONDS = 180
VIDEOS_PER_CALL = 50
REGION_CODE = "IN"

COST_LIST = 1
COST_SEARCH = 100

_DURATION = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


class ApiError(Exception):
    """The API answered with something we cannot use. `reason` is a short stable code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RunAborted(Exception):
    """The API refused us (403: key refused or daily quota spent); the run must stop at once."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class QuotaMeter:
    """Counts the quota units this run has spent."""

    def __init__(self) -> None:
        self.units = 0

    def spend(self, units: int) -> None:
        self.units += units


@dataclass(frozen=True)
class Video:
    video_id: str
    title: str
    channel_id: str
    channel_name: str
    published_at: datetime
    duration_seconds: int


@dataclass(frozen=True)
class ChannelProfile:
    channel_id: str
    name: str
    handle: str | None
    subscriber_count: int | None


@dataclass(frozen=True)
class SearchHit:
    video_id: str
    channel_id: str
    title: str


@dataclass(frozen=True)
class PlaylistEntry:
    video_id: str
    published_at: datetime


def parse_duration(value: str) -> int:
    """ISO 8601 duration such as PT1M5S, in whole seconds."""
    match = _DURATION.match(value)
    if match is None or not any(match.groups()):
        raise ApiError("bad_duration")
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((days * 24 + hours) * 60 + minutes) * 60 + seconds


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def disqualification_reason(resource: dict) -> str | None:
    """Why a `videos.list` item may not be shown in the app, or None when it may.

    Private, unprocessed, live, not embeddable, made for kids, age restricted,
    blocked in India, or longer than a Short.
    """
    status = resource.get("status", {})
    details = resource.get("contentDetails", {})
    if status.get("privacyStatus") != "public":
        return "not_public"
    if status.get("uploadStatus") != "processed":
        return "not_processed"
    if resource.get("snippet", {}).get("liveBroadcastContent", "none") != "none":
        return "live"
    if status.get("embeddable") is not True:
        return "not_embeddable"
    if status.get("madeForKids") is True:
        return "made_for_kids"
    if details.get("contentRating", {}).get("ytRating") == "ytAgeRestricted":
        return "age_restricted"
    restriction = details.get("regionRestriction")
    if restriction is not None:
        if REGION_CODE in restriction.get("blocked", []):
            return "blocked_in_india"
        if "allowed" in restriction and REGION_CODE not in restriction["allowed"]:
            return "blocked_in_india"
    if parse_duration(details["duration"]) > MAX_SHORT_SECONDS:
        return "too_long"
    return None


def to_video(resource: dict) -> Video:
    snippet = resource["snippet"]
    return Video(
        video_id=resource["id"],
        title=snippet["title"],
        channel_id=snippet["channelId"],
        channel_name=snippet["channelTitle"],
        published_at=parse_timestamp(snippet["publishedAt"]),
        duration_seconds=parse_duration(resource["contentDetails"]["duration"]),
    )


def _batches(items: list[str], size: int) -> Iterable[list[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class YouTubeApi:
    def __init__(self, fetch: Callable[[str], bytes], meter: QuotaMeter) -> None:
        self._fetch = fetch
        self._meter = meter

    def _get(self, resource: str, cost: int, **params: str | int) -> dict:
        self._meter.spend(cost)
        try:
            body = self._fetch(f"{API_BASE}/{resource}?{urlencode(params)}")
        except safe_fetch.FetchError as exc:
            if exc.reason == "http_403":
                raise RunAborted("api_forbidden") from exc
            raise
        try:
            decoded = json.loads(body)
        except ValueError as exc:
            raise ApiError("bad_json") from exc
        if not isinstance(decoded, dict):
            raise ApiError("bad_json")
        return decoded

    def channel_by_handle(self, handle: str) -> ChannelProfile | None:
        """The channel behind `@handle`, or None when no channel has that handle."""
        answer = self._get("channels", COST_LIST, part="snippet,statistics", forHandle=handle)
        items = answer.get("items", [])
        return _to_profile(items[0]) if items else None

    def channel_profiles(self, channel_ids: list[str]) -> dict[str, ChannelProfile]:
        profiles: dict[str, ChannelProfile] = {}
        for batch in _batches(channel_ids, VIDEOS_PER_CALL):
            answer = self._get(
                "channels", COST_LIST, part="snippet,statistics", id=",".join(batch), maxResults=50
            )
            for item in answer.get("items", []):
                profile = _to_profile(item)
                profiles[profile.channel_id] = profile
        return profiles

    def playlist_entries(self, playlist_id: str, limit: int) -> list[PlaylistEntry]:
        """Newest entries first. Raises FetchError('http_404') for a playlist that does not exist."""
        answer = self._get(
            "playlistItems",
            COST_LIST,
            part="contentDetails",
            playlistId=playlist_id,
            maxResults=limit,
        )
        return [
            PlaylistEntry(
                video_id=item["contentDetails"]["videoId"],
                published_at=parse_timestamp(item["contentDetails"]["videoPublishedAt"]),
            )
            for item in answer.get("items", [])
            if "videoPublishedAt" in item.get("contentDetails", {})
        ]

    def videos(self, video_ids: list[str]) -> dict[str, dict]:
        """Raw `videos.list` items by id. A private or deleted video is simply absent."""
        found: dict[str, dict] = {}
        for batch in _batches(video_ids, VIDEOS_PER_CALL):
            answer = self._get(
                "videos",
                COST_LIST,
                part="snippet,contentDetails,status",
                id=",".join(batch),
                maxResults=50,
            )
            for item in answer.get("items", []):
                found[item["id"]] = item
        return found

    def search_short_videos(self, query: str, published_after: datetime) -> list[SearchHit]:
        answer = self._get(
            "search",
            COST_SEARCH,
            part="snippet",
            q=query,
            type="video",
            videoDuration="short",
            safeSearch="strict",
            regionCode=REGION_CODE,
            order="date",
            maxResults=50,
            publishedAfter=published_after.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        return [
            SearchHit(
                video_id=item["id"]["videoId"],
                channel_id=item["snippet"]["channelId"],
                title=item["snippet"]["title"],
            )
            for item in answer.get("items", [])
            if item.get("id", {}).get("videoId")
        ]


def _to_profile(item: dict) -> ChannelProfile:
    snippet = item["snippet"]
    statistics = item.get("statistics", {})
    hidden = statistics.get("hiddenSubscriberCount", False)
    count = statistics.get("subscriberCount")
    return ChannelProfile(
        channel_id=item["id"],
        name=snippet["title"],
        handle=snippet.get("customUrl"),
        subscriber_count=None if hidden or count is None else int(count),
    )


def build_api(api_key: str, meter: QuotaMeter) -> YouTubeApi:
    fetch = safe_fetch.build_fetch(user_agent=USER_AGENT, extra_headers={"X-Goog-Api-Key": api_key})
    return YouTubeApi(fetch, meter)
