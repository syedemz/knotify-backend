"""The daily recheck (story 16.F6.1)."""

from datetime import datetime, timezone

import pytest

import channel_registry
import reel_recheck
import reel_store
import safe_fetch
import youtube_api
from reel_fakes import CHANNEL_A, CHANNEL_B, FakeReelsTable, FakeYouTube, listing, make_api, video_resource

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)


def channel(channel_id, status="active"):
    return channel_registry.build_channel_row(
        channel_id=channel_id, handle="@chan.x", name="x", category="Food", status=status, added_by="t", now=NOW
    )


def stored(video_id, channel_id=CHANNEL_A):
    video = youtube_api.to_video(video_resource(video_id, channel=channel_id))
    return reel_store.build_youtube_record(video, NOW)


def run(fake, items, channels):
    api, _ = make_api(fake)
    table = FakeReelsTable(items)
    summary = reel_recheck.run_recheck(channels, api=api, store=reel_store.ReelStore(table))
    return summary, sorted(k for _, k in table.items)


def test_given_videos_that_still_qualify_when_rechecked_then_all_stay():
    fake = FakeYouTube().when("videos", listing(video_resource("good0000001", channel=CHANNEL_A)))

    summary, left = run(fake, [stored("good0000001")], [channel(CHANNEL_A)])

    assert left == ["youtube#good0000001"] and summary.videos_removed == 0


def test_given_a_video_that_went_private_or_was_deleted_when_rechecked_then_it_is_removed():
    fake = FakeYouTube().when(
        "videos", listing(video_resource("priv0000001", privacyStatus="private"), video_resource("good0000001"))
    )
    items = [stored("priv0000001"), stored("gone0000001"), stored("good0000001")]

    summary, left = run(fake, items, [channel(CHANNEL_A)])

    assert left == ["youtube#good0000001"]
    assert (summary.videos_rechecked, summary.videos_removed) == (3, 2)


@pytest.mark.parametrize(
    "change",
    [{"embeddable": False}, {"madeForKids": True}, {"privacyStatus": "unlisted"}],
)
def test_given_a_video_that_no_longer_qualifies_when_rechecked_then_it_is_removed(change):
    fake = FakeYouTube().when("videos", listing(video_resource("good0000001", **change)))

    _, left = run(fake, [stored("good0000001")], [channel(CHANNEL_A)])

    assert left == []


def test_given_a_video_that_became_blocked_in_india_when_rechecked_then_it_is_removed():
    resource = video_resource("good0000001")
    resource["contentDetails"]["regionRestriction"] = {"blocked": ["IN"]}

    _, left = run(FakeYouTube().when("videos", listing(resource)), [stored("good0000001")], [channel(CHANNEL_A)])

    assert left == []


def test_given_a_disabled_or_removed_channel_when_rechecked_then_its_videos_go_without_asking_the_api():
    fake = FakeYouTube().when("videos", listing(video_resource("keep0000001", channel=CHANNEL_A)))
    items = [stored("keep0000001", CHANNEL_A), stored("off00000001", CHANNEL_B), stored("unk00000001", "UCzzzzzzzzzzzzzzzzzzzzzz")]

    summary, left = run(fake, items, [channel(CHANNEL_A), channel(CHANNEL_B, "disabled")])

    assert left == ["youtube#keep0000001"]
    assert summary.videos_removed == 2
    assert "off00000001" not in fake.calls[0][1]["id"]


def test_given_the_api_failing_when_rechecked_then_nothing_is_removed_and_the_error_is_raised():
    fake = FakeYouTube().when("videos", safe_fetch.FetchError("http_500"))
    api, _ = make_api(fake)
    table = FakeReelsTable([stored("good0000001")])

    with pytest.raises(safe_fetch.FetchError):
        reel_recheck.run_recheck([channel(CHANNEL_A)], api=api, store=reel_store.ReelStore(table))

    assert len(table.items) == 1


def test_given_a_refused_key_when_rechecked_then_the_run_aborts():
    fake = FakeYouTube().when("videos", safe_fetch.FetchError("http_403"))
    api, _ = make_api(fake)

    with pytest.raises(youtube_api.RunAborted):
        reel_recheck.run_recheck([channel(CHANNEL_A)], api=api, store=reel_store.ReelStore(FakeReelsTable([stored("good0000001")])))


def test_given_120_stored_videos_when_rechecked_then_the_api_is_asked_in_batches_of_50():
    items = [stored(f"vid{n:08d}") for n in range(120)]
    fake = FakeYouTube().when("videos", listing())

    run(fake, items, [channel(CHANNEL_A)])

    assert fake.count("videos") == 3


# ─── Instagram (story 16.F6.3) ──────────────────────────────────────────────

import reel_instagram  # noqa: E402
from reel_fakes import FakeOembed, oembed_answer  # noqa: E402


def stored_instagram(shortcode):
    link = reel_instagram.parse_link(f"https://www.instagram.com/reel/{shortcode}/")
    return reel_instagram.build_instagram_record(link, title="t", user_name=None, added_by="owner", now=NOW)


def run_instagram(oembed, items):
    table = FakeReelsTable(items)
    check = lambda shortcode: reel_instagram.check_embed(shortcode, oembed)  # noqa: E731
    summary = reel_recheck.run_instagram_recheck(store=reel_store.ReelStore(table), check=check)
    return summary, sorted(k for _, k in table.items)


def test_given_instagram_reels_that_still_work_when_rechecked_then_all_stay():
    oembed = FakeOembed(CuE2WNQs6vH=oembed_answer("instagram_oembed_reel.json"))

    summary, left = run_instagram(oembed, [stored_instagram("CuE2WNQs6vH")])

    assert left == ["instagram#CuE2WNQs6vH"]
    assert (summary.instagram_rechecked, summary.instagram_removed, summary.instagram_unanswered) == (1, 0, 0)


def test_given_a_deleted_private_or_non_video_reel_when_rechecked_then_it_is_removed_and_the_rest_stay():
    oembed = FakeOembed(
        CuE2WNQs6vH=oembed_answer("instagram_oembed_reel.json"),
        gone12345=oembed_answer("instagram_oembed_not_found.json", 400),
        photo12345=oembed_answer("instagram_oembed_post.json"),
    )
    items = [stored_instagram(code) for code in ("CuE2WNQs6vH", "gone12345", "photo12345")]

    summary, left = run_instagram(oembed, items)

    assert left == ["instagram#CuE2WNQs6vH"]
    assert (summary.instagram_rechecked, summary.instagram_removed) == (3, 2)


def test_given_oembed_cannot_be_reached_when_rechecked_then_nothing_is_removed():
    oembed = FakeOembed(
        slow12345=safe_fetch.FetchError("timeout"),
        limited123=(400, b'{"error":{"code":4}}'),
    )

    summary, left = run_instagram(oembed, [stored_instagram("slow12345"), stored_instagram("limited123")])

    assert left == ["instagram#limited123", "instagram#slow12345"]
    assert (summary.instagram_removed, summary.instagram_unanswered) == (0, 2)


def test_given_youtube_and_instagram_rows_when_the_instagram_recheck_runs_then_youtube_rows_are_untouched():
    table = FakeReelsTable([stored("good0000001"), stored_instagram("gone12345")])
    oembed = FakeOembed(gone12345=oembed_answer("instagram_oembed_not_found.json", 400))

    reel_recheck.run_instagram_recheck(
        store=reel_store.ReelStore(table), check=lambda code: reel_instagram.check_embed(code, oembed)
    )

    assert sorted(k for _, k in table.items) == ["youtube#good0000001"]
