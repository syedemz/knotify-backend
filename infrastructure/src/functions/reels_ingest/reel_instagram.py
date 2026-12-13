"""Hand-picked Instagram reels (story 16.F6.3).

The owner adds public reel links with `scripts/add_reel.py`; the daily recheck
asks the same question again and removes reels that no longer work. The one
question is Meta's tokenless oEmbed endpoint:

    GET https://graph.facebook.com/v25.0/instagram_oembed?url=<reel link>

No Meta account, token, scraping or unofficial endpoint is involved. Tokenless
calls only answer for public posts. The answer carries the post's canonical
address and the embed HTML but no title or author, so those come from the
owner (or from the user name in the link) and are stored as given.

What the endpoint tells us:
  - 200 and a canonical address under /reel/  -> an embeddable public video
  - 200 and a canonical address under /p/      -> embeddable, but not a video
  - 400 with error_subcode 2207045             -> deleted, private or not embeddable
  - anything else (rate limit, 5xx, timeout)   -> no answer: never a reason to delete
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import channel_registry
import reel_store
import safe_fetch

USER_AGENT = "KnotifyReelsCuration/1.0 (hand-picked reels for the Knotify app)"
OEMBED_URL = "https://graph.facebook.com/v25.0/instagram_oembed?url="
INSTAGRAM_ORIGIN = "https://www.instagram.com"
DEFAULT_TITLE = "Instagram reel"
DEFAULT_AUTHOR_NAME = "Instagram"
MAX_TITLE_CHARACTERS = 200
_NOT_EMBEDDABLE_SUBCODE = 2207045
_HOSTS = frozenset({"instagram.com", "www.instagram.com"})
_SHORTCODE = re.compile(r"^[A-Za-z0-9_-]{5,40}$")
_USER_NAME = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_CANONICAL_PERMALINK = re.compile(r'data-instgrm-permalink="([^"]+)"')

OK = "ok"
NOT_AVAILABLE = "not_available"
NOT_A_VIDEO = "not_a_video"
NO_ANSWER = "no_answer"


class LinkError(Exception):
    """The text is not a public Instagram reel or post link."""


@dataclass(frozen=True)
class InstagramLink:
    shortcode: str
    user_name: str | None


@dataclass(frozen=True)
class Verdict:
    outcome: str
    detail: str


def parse_link(text: str) -> InstagramLink:
    """Accept https://[www.]instagram.com/[<user>/]reel/<id> or .../p/<id>; drop query and fragment."""
    parts = urlsplit(text.strip())
    if parts.scheme != "https" or (parts.hostname or "").lower() not in _HOSTS:
        raise LinkError("not an https://www.instagram.com link")
    segments = [segment for segment in parts.path.split("/") if segment]
    user_name = None
    if len(segments) == 3 and segments[1] in ("reel", "p"):
        user_name = segments[0]
        segments = segments[1:]
    if len(segments) != 2 or segments[0] not in ("reel", "p"):
        raise LinkError("only public instagram.com/reel/<id> and instagram.com/p/<id> links are accepted")
    if not _SHORTCODE.match(segments[1]):
        raise LinkError("the post id in the link looks wrong")
    if user_name is not None and not _USER_NAME.match(user_name):
        raise LinkError("the user name in the link looks wrong")
    return InstagramLink(shortcode=segments[1], user_name=user_name)


def sort_key(shortcode: str) -> str:
    return f"{reel_store.SOURCE_INSTAGRAM}#{shortcode}"


def canonical_link(shortcode: str) -> str:
    return f"{INSTAGRAM_ORIGIN}/reel/{shortcode}/"


def author_url(user_name: str) -> str:
    return f"{INSTAGRAM_ORIGIN}/{user_name}/"


def normalize_user_name(raw: str) -> str:
    name = raw.strip().removeprefix("@")
    if not _USER_NAME.match(name):
        raise LinkError(f"'{raw}' is not an Instagram user name")
    return name


def check_embed(shortcode: str, fetch_response: Callable[[str], tuple[int, bytes]]) -> Verdict:
    """Ask oEmbed about one post. `fetch_response` is `safe_fetch.build_fetch_response(...)`."""
    url = OEMBED_URL + quote(canonical_link(shortcode), safe="")
    try:
        status, body = fetch_response(url)
    except safe_fetch.FetchError as exc:
        return Verdict(NO_ANSWER, f"oEmbed could not be reached ({exc.reason})")
    try:
        answer: Any = json.loads(body)
    except ValueError:
        return Verdict(NO_ANSWER, f"oEmbed sent something unreadable (HTTP {status})")
    if status == 200:
        return _judge_embed(answer)
    error = answer.get("error", {}) if isinstance(answer, dict) else {}
    if status == 400 and error.get("error_subcode") == _NOT_EMBEDDABLE_SUBCODE:
        return Verdict(NOT_AVAILABLE, "deleted, private, or its owner does not allow embedding")
    return Verdict(NO_ANSWER, f"oEmbed answered HTTP {status}, code {error.get('code')}")


def _judge_embed(answer: Any) -> Verdict:
    found = _CANONICAL_PERMALINK.search(answer.get("html", "")) if isinstance(answer, dict) else None
    if found is None:
        return Verdict(NO_ANSWER, "oEmbed answered without a post address")
    path = urlsplit(found.group(1)).path
    if path.startswith("/reel/"):
        return Verdict(OK, "public reel")
    return Verdict(NOT_A_VIDEO, "not a video: Instagram files it as a photo post, not a reel")


def build_instagram_record(
    link: InstagramLink,
    *,
    title: str | None,
    user_name: str | None,
    added_by: str,
    now: datetime,
) -> dict[str, Any]:
    """The Reels row. No ttl: hand-picked reels stay until removed or broken.

    oEmbed gives no publish date, so `published_at` is the day the owner added it.
    """
    chosen_user = user_name or link.user_name
    added = channel_registry.format_timestamp(now)
    return {
        "feed": reel_store.FEED,
        "sort_key": sort_key(link.shortcode),
        "source": reel_store.SOURCE_INSTAGRAM,
        "external_id": link.shortcode,
        "permalink": canonical_link(link.shortcode),
        "title": (title or "").strip()[:MAX_TITLE_CHARACTERS] or DEFAULT_TITLE,
        "author_name": f"@{chosen_user}" if chosen_user else DEFAULT_AUTHOR_NAME,
        "author_url": author_url(chosen_user) if chosen_user else f"{INSTAGRAM_ORIGIN}/",
        "published_at": added,
        "stored_at": added,
        "added_by": added_by,
    }
