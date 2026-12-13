"""Feed parsing against saved feed files (story 16.F5.1). No network."""

from datetime import datetime, timezone

import pytest

import feed_parser
from feed_parser import FeedParseError, parse_feed

RSS_BASE = "https://news.example.com/rss"


def _by_title(items, start):
    return next(item for item in items if item.title.startswith(start))


def test_given_rss_with_html_in_text_when_parsed_then_title_and_snippet_are_plain_text(fixture_bytes):
    items = parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE)

    bridge = _by_title(items, "Bridge reopens")

    assert bridge.title == "Bridge reopens after flood repairs & checks"
    assert bridge.snippet == "The main bridge reopened on Sunday. Officials said traffic will return slowly."
    assert "<" not in bridge.snippet and "alert" not in bridge.snippet


def test_given_long_description_when_parsed_then_snippet_is_at_most_200_characters():
    long_text = "word " * 100
    feed = (
        f'<rss version="2.0"><channel><item><title>T</title><link>https://a.example.com/1</link>'
        f"<description>{long_text}</description></item></channel></rss>"
    ).encode()

    snippet = parse_feed(feed, base_url="https://a.example.com/rss")[0].snippet

    assert len(snippet) == 200
    assert snippet.endswith("…")


def test_given_media_content_in_two_sizes_when_parsed_then_the_largest_image_is_used(fixture_bytes):
    bridge = _by_title(parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE), "Bridge")

    assert bridge.image_url == "https://img.example.com/large.jpg"


def test_given_only_an_enclosure_when_parsed_then_the_enclosure_is_the_image(fixture_bytes):
    items = parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE)

    assert _by_title(items, "Enclosure image").image_url == "https://img.example.com/enclosed.jpg"


def test_given_an_audio_enclosure_when_parsed_then_there_is_no_image(fixture_bytes):
    items = parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE)

    assert _by_title(items, "Audio enclosure").image_url is None


def test_given_image_only_in_description_html_when_parsed_then_relative_src_is_resolved_against_the_article(fixture_bytes):
    items = parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE)

    inline = _by_title(items, "Image inside")

    assert inline.url == "https://news.example.com/a/relative-link"
    assert inline.image_url == "https://news.example.com/images/inline.png"


def test_given_an_http_image_when_parsed_then_it_is_dropped(fixture_bytes):
    items = parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE)

    assert _by_title(items, "Insecure image").image_url is None


def test_given_only_content_encoded_when_parsed_then_it_supplies_snippet_and_image(fixture_bytes):
    item = _by_title(parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE), "Image in content")

    assert item.image_url == "https://img.example.com/body.jpg"
    assert item.snippet.startswith("Full body text")


def test_given_items_without_title_or_with_script_link_when_parsed_then_they_are_dropped(fixture_bytes):
    titles = [item.title for item in parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE)]

    assert not any(title.startswith("Script link") for title in titles)
    assert "" not in titles
    assert len(titles) == 6


def test_given_a_fragment_in_the_link_when_parsed_then_the_link_is_kept_verbatim_for_the_store_to_normalise(fixture_bytes):
    bridge = _by_title(parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE), "Bridge")

    assert bridge.url == "https://news.example.com/a/bridge-reopens#comments"


def test_given_publish_dates_with_offsets_when_parsed_then_they_are_utc(fixture_bytes):
    bridge = _by_title(parse_feed(fixture_bytes("rss_media.xml"), base_url=RSS_BASE), "Bridge")

    assert bridge.published_at == datetime(2026, 12, 13, 3, 23, 59, tzinfo=timezone.utc)


def test_given_atom_when_parsed_then_alternate_link_enclosure_and_published_are_used(fixture_bytes):
    items = parse_feed(fixture_bytes("atom.xml"), base_url="https://atom.example.org/feed")

    first, second = items
    assert first.title == "Atom entry one"
    assert first.url == "https://atom.example.org/posts/1"
    assert first.image_url == "https://atom.example.org/img/1.png"
    assert first.snippet == "Summary of the first entry."
    assert first.published_at == datetime(2026, 12, 13, 9, 30, tzinfo=timezone.utc)
    assert second.snippet == "Body two"
    assert second.image_url == "https://atom.example.org/img/2-thumb.jpg"
    assert second.published_at == datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc)


def test_given_missing_and_garbage_dates_when_parsed_then_published_is_none(fixture_bytes):
    items = parse_feed(fixture_bytes("rss_dates.xml"), base_url="https://dates.example.net/rss")

    assert _by_title(items, "No date").published_at is None
    assert _by_title(items, "Garbage").published_at is None


def test_given_malformed_xml_when_parsed_then_feed_parse_error(fixture_bytes):
    with pytest.raises(FeedParseError):
        parse_feed(fixture_bytes("malformed.xml"), base_url="https://broken.example.net/rss")


def test_given_not_xml_at_all_when_parsed_then_feed_parse_error():
    with pytest.raises(FeedParseError):
        parse_feed(b"<html><body>403 Forbidden</body></html", base_url="https://x.example.com/")


def test_given_an_entity_declaration_when_parsed_then_it_is_refused(fixture_bytes):
    with pytest.raises(FeedParseError, match="entity_declaration"):
        parse_feed(fixture_bytes("entity.xml"), base_url="https://evil.example.net/rss")


def test_given_a_billion_laughs_document_when_parsed_then_it_is_refused_without_expanding():
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa">'
        b'<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><rss><channel><item>'
        b"<title>&b;</title><link>https://x.example.com/1</link></item></channel></rss>"
    )

    with pytest.raises(FeedParseError):
        parse_feed(bomb, base_url="https://x.example.com/")


def test_given_a_feed_without_items_when_parsed_then_the_list_is_empty():
    assert parse_feed(b"<rss><channel><title>empty</title></channel></rss>", base_url="https://x.example.com/") == []


def test_given_open_graph_markup_when_read_then_the_image_is_absolute_https(fixture_bytes):
    image = feed_parser.find_og_image(fixture_bytes("og_page.html"), "https://news.example.com/a/1")

    assert image == "https://news.example.com/media/cover.jpg"


def test_given_an_http_og_image_when_read_then_it_is_ignored():
    page = b'<meta property="og:image" content="http://cdn.example.com/x.jpg">'

    assert feed_parser.find_og_image(page, "https://news.example.com/a/1") is None


def test_given_a_page_without_og_image_when_read_then_none():
    assert feed_parser.find_og_image(b"<html><head></head></html>", "https://news.example.com/") is None
