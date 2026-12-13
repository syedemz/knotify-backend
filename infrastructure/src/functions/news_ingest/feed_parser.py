"""RSS 2.0, RSS 1.0 (RDF) and Atom parsing for the news ingest (story 16.F5.1).

Pure functions: bytes in, `FeedItem` list out, no network and no clock. What is
kept is deliberately small: title, a plain-text snippet, the article address,
one image address and the published time. The article body is never stored.

Safety: text from feeds is untrusted. All HTML is removed from titles and
snippets, only http(s) article addresses and https image addresses survive,
and a feed that declares XML entities is refused outright. The standard
library parser never fetches external entities or DTDs; refusing entity
declarations also rules out expansion bombs.
"""

from __future__ import annotations

import html
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MAX_TITLE_CHARACTERS = 300
MAX_SNIPPET_CHARACTERS = 200
MAX_URL_CHARACTERS = 2000
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
_MEDIA_NAMESPACE = "{http://search.yahoo.com/mrss/}"


class FeedParseError(Exception):
    """The document is not a usable feed."""


@dataclass(frozen=True)
class FeedItem:
    title: str
    url: str
    snippet: str
    published_at: datetime | None
    image_url: str | None


class _TextExtractor(HTMLParser):
    _SKIPPED = frozenset({"script", "style"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIPPED:
            self._skipping += 1
        elif tag in ("br", "p", "div", "li"):
            self._parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self._SKIPPED and self._skipping:
            self._skipping -= 1
        elif tag in ("p", "div", "li"):
            self._parts.append(" ")

    def handle_data(self, data):
        if not self._skipping:
            self._parts.append(data)

    def text(self) -> str:
        return " ".join("".join(self._parts).split())


class _FirstImage(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.source: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "img" and self.source is None:
            source = dict(attrs).get("src")
            if source:
                self.source = source.strip()


def strip_html(text: str) -> str:
    """Plain text of `text`: tags removed, entities decoded, whitespace collapsed."""
    extractor = _TextExtractor()
    extractor.feed(text)
    extractor.close()
    return html.unescape(extractor.text())


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def parse_published(text: str | None) -> datetime | None:
    """Parse an RFC 822 or ISO 8601 date into an aware UTC datetime, or None."""
    if not text or not text.strip():
        return None
    value = text.strip()
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _local(tag: object) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [
        child
        for child in element
        if _local(child.tag) == name and not str(child.tag).startswith(_MEDIA_NAMESPACE)
    ]


def _child_text(element: ElementTree.Element, *names: str) -> str:
    for name in names:
        for child in _children(element, name):
            if child.text and child.text.strip():
                return child.text.strip()
    return ""


def absolute_url(candidate: str | None, base: str, schemes: tuple[str, ...]) -> str | None:
    if not candidate:
        return None
    resolved = urljoin(base, candidate.strip())
    if len(resolved) > MAX_URL_CHARACTERS or urlsplit(resolved).scheme not in schemes:
        return None
    return resolved


def _article_url(item: ElementTree.Element, base_url: str) -> str | None:
    link_text = _child_text(item, "link")
    if link_text:
        return absolute_url(link_text, base_url, ("http", "https"))
    for link in _children(item, "link"):
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            return absolute_url(link.get("href"), base_url, ("http", "https"))
    return absolute_url(_child_text(item, "guid", "id"), base_url, ("http", "https"))


def _looks_like_image(url: str, declared_type: str | None, medium: str | None) -> bool:
    if medium == "image" or (declared_type or "").startswith("image/"):
        return True
    return urlsplit(url).path.lower().endswith(_IMAGE_EXTENSIONS)


def _media_image(item: ElementTree.Element) -> str | None:
    """Largest media:content / media:thumbnail image; the first one wins a tie."""
    best: tuple[int, str] | None = None
    for child in item.iter():
        is_thumbnail = child.tag == _MEDIA_NAMESPACE + "thumbnail"
        if not is_thumbnail and child.tag != _MEDIA_NAMESPACE + "content":
            continue
        url = child.get("url")
        if not url:
            continue
        if not is_thumbnail and not _looks_like_image(url, child.get("type"), child.get("medium")):
            continue
        try:
            width = int(child.get("width", "0"))
        except ValueError:
            width = 0
        if best is None or width > best[0]:
            best = (width, url)
    return best[1] if best else None


def _enclosure_image(item: ElementTree.Element) -> str | None:
    for child in _children(item, "enclosure"):
        url = child.get("url")
        if url and _looks_like_image(url, child.get("type"), None):
            return url
    for child in _children(item, "link"):
        url = child.get("href")
        if child.get("rel") == "enclosure" and url and _looks_like_image(url, child.get("type"), None):
            return url
    return None


def _html_image(markup: str) -> str | None:
    finder = _FirstImage()
    finder.feed(markup)
    finder.close()
    return finder.source


def _parse_item(item: ElementTree.Element, base_url: str) -> FeedItem | None:
    url = _article_url(item, base_url)
    title = truncate(strip_html(_child_text(item, "title")), MAX_TITLE_CHARACTERS)
    if not url or not title:
        return None

    summary_markup = _child_text(item, "description", "summary")
    body_markup = _child_text(item, "encoded", "content")
    snippet = truncate(strip_html(summary_markup or body_markup), MAX_SNIPPET_CHARACTERS)

    image = (
        _media_image(item)
        or _enclosure_image(item)
        or _html_image(summary_markup)
        or _html_image(body_markup)
    )
    return FeedItem(
        title=title,
        url=url,
        snippet=snippet,
        published_at=parse_published(_child_text(item, "pubDate", "published", "updated", "date")),
        image_url=absolute_url(image, url, ("https",)),
    )


class _OpenGraphImage(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.source: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag != "meta" or self.source is not None:
            return
        fields = dict(attrs)
        if (fields.get("property") or fields.get("name") or "").lower() == "og:image":
            content = (fields.get("content") or "").strip()
            self.source = content or None


def find_og_image(page: bytes, page_url: str) -> str | None:
    """The page's og:image as an https address, or None."""
    finder = _OpenGraphImage()
    finder.feed(page.decode("utf-8", errors="replace"))
    finder.close()
    return absolute_url(finder.source, page_url, ("https",))


def parse_feed(data: bytes, *, base_url: str) -> list[FeedItem]:
    """Items of an RSS or Atom document. Items without a title or address are dropped."""
    if b"<!ENTITY" in data:
        raise FeedParseError("entity_declaration")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise FeedParseError("malformed_xml") from exc
    entries = [element for element in root.iter() if _local(element.tag) in ("item", "entry")]
    items = (_parse_item(entry, base_url) for entry in entries)
    return [item for item in items if item is not None]
