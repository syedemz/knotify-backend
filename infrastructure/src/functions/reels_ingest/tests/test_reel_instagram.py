"""Instagram link rules, oEmbed verdicts and the stored row (story 16.F6.3). Saved responses only."""

import json
from datetime import datetime, timezone

import pytest

import reel_instagram
import safe_fetch
from reel_fakes import FakeOembed, oembed_answer

NOW = datetime(2026, 12, 13, 9, 30, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "text, shortcode, user",
    [
        ("https://www.instagram.com/reel/CuE2WNQs6vH/", "CuE2WNQs6vH", None),
        ("https://instagram.com/reel/CuE2WNQs6vH", "CuE2WNQs6vH", None),
        ("https://www.instagram.com/p/BsOGulcndj-/?utm_source=ig_web_copy_link&igsh=abc#x", "BsOGulcndj-", None),
        ("  https://www.instagram.com/some.user/reel/CuE2WNQs6vH/?igsh=1  ", "CuE2WNQs6vH", "some.user"),
        ("https://www.instagram.com/some_user/p/CuE2WNQs6vH/", "CuE2WNQs6vH", "some_user"),
    ],
)
def test_given_a_public_reel_or_post_link_when_parsed_then_the_post_id_is_extracted(text, shortcode, user):
    link = reel_instagram.parse_link(text)

    assert (link.shortcode, link.user_name) == (shortcode, user)


@pytest.mark.parametrize(
    "text",
    [
        "http://www.instagram.com/reel/CuE2WNQs6vH/",
        "https://www.instagram.com.evil.example/reel/CuE2WNQs6vH/",
        "https://evil.example/reel/CuE2WNQs6vH/",
        "https://www.instagram.com/stories/someone/3141592653589793/",
        "https://www.instagram.com/someone/",
        "https://www.instagram.com/tv/CuE2WNQs6vH/",
        "https://www.instagram.com/reel/",
        "https://www.instagram.com/reel/a/",
        "https://www.instagram.com/reel/CuE2WN%20Qs6vH/",
        "https://www.instagram.com/bad name/reel/CuE2WNQs6vH/",
        "https://www.instagram.com/a/b/reel/CuE2WNQs6vH/",
        "CuE2WNQs6vH",
        "",
    ],
)
def test_given_anything_but_a_public_reel_or_post_link_when_parsed_then_it_is_refused(text):
    with pytest.raises(reel_instagram.LinkError):
        reel_instagram.parse_link(text)


def test_given_a_public_video_when_checked_then_ok_and_the_canonical_reel_link_is_what_is_asked():
    fake = FakeOembed(CuE2WNQs6vH=oembed_answer("instagram_oembed_reel.json"))

    verdict = reel_instagram.check_embed("CuE2WNQs6vH", fake)

    assert verdict.outcome == reel_instagram.OK
    assert fake.urls == [
        "https://graph.facebook.com/v25.0/instagram_oembed?url=https%3A%2F%2Fwww.instagram.com%2Freel%2FCuE2WNQs6vH%2F"
    ]
    assert "access_token" not in fake.urls[0]


def test_given_a_photo_post_when_checked_then_it_is_not_a_video():
    fake = FakeOembed(**{"BsOGulcndj-": oembed_answer("instagram_oembed_post.json")})

    assert reel_instagram.check_embed("BsOGulcndj-", fake).outcome == reel_instagram.NOT_A_VIDEO


def test_given_a_missing_private_or_unembeddable_post_when_checked_then_not_available():
    fake = FakeOembed(gone12345=oembed_answer("instagram_oembed_not_found.json", 400))

    verdict = reel_instagram.check_embed("gone12345", fake)

    assert verdict.outcome == reel_instagram.NOT_AVAILABLE
    assert "private" in verdict.detail


@pytest.mark.parametrize(
    "answer",
    [
        (400, json.dumps({"error": {"code": 4, "message": "Application request limit reached"}}).encode()),
        (400, json.dumps({"error": {"code": 100, "error_subcode": 1}}).encode()),
        (500, b'{"error":{"code":2}}'),
        (503, b"<html>down</html>"),
        (200, b"not json"),
        (200, b'{"version":"1.0"}'),
        (200, b"[]"),
        safe_fetch.FetchError("timeout"),
    ],
)
def test_given_no_real_answer_when_checked_then_no_answer_which_is_never_a_verdict_on_the_post(answer):
    fake = FakeOembed(post12345=answer)

    assert reel_instagram.check_embed("post12345", fake).outcome == reel_instagram.NO_ANSWER


def test_given_an_added_reel_when_the_row_is_built_then_it_has_the_fields_the_reader_needs_and_no_ttl():
    link = reel_instagram.parse_link("https://www.instagram.com/some.user/reel/CuE2WNQs6vH/?igsh=x")

    row = reel_instagram.build_instagram_record(link, title="  Dal lake at dawn ", user_name=None, added_by="arn:me", now=NOW)

    assert row == {
        "feed": "kashmir",
        "sort_key": "instagram#CuE2WNQs6vH",
        "source": "instagram",
        "external_id": "CuE2WNQs6vH",
        "permalink": "https://www.instagram.com/reel/CuE2WNQs6vH/",
        "title": "Dal lake at dawn",
        "author_name": "@some.user",
        "author_url": "https://www.instagram.com/some.user/",
        "published_at": "2026-12-13T09:30:00Z",
        "stored_at": "2026-12-13T09:30:00Z",
        "added_by": "arn:me",
    }
    assert "ttl" not in row


def test_given_no_title_and_no_user_name_when_the_row_is_built_then_neutral_defaults_are_stored():
    link = reel_instagram.parse_link("https://www.instagram.com/reel/CuE2WNQs6vH/")

    row = reel_instagram.build_instagram_record(link, title=None, user_name=None, added_by="x", now=NOW)

    assert (row["title"], row["author_name"], row["author_url"]) == (
        "Instagram reel", "Instagram", "https://www.instagram.com/",
    )


def test_given_an_explicit_user_name_when_the_row_is_built_then_it_wins_over_the_link_and_the_title_is_capped():
    link = reel_instagram.parse_link("https://www.instagram.com/from.link/reel/CuE2WNQs6vH/")

    row = reel_instagram.build_instagram_record(link, title="x" * 500, user_name="chosen", added_by="x", now=NOW)

    assert row["author_name"] == "@chosen" and len(row["title"]) == 200


@pytest.mark.parametrize("raw, expected", [("@some.user", "some.user"), (" other_1 ", "other_1")])
def test_given_a_user_name_when_normalized_then_the_at_sign_is_dropped(raw, expected):
    assert reel_instagram.normalize_user_name(raw) == expected


def test_given_a_bad_user_name_when_normalized_then_it_is_refused():
    with pytest.raises(reel_instagram.LinkError):
        reel_instagram.normalize_user_name("not a name")
