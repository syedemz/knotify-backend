"""One ingest run, with a scripted YouTube API and in-memory tables (story 16.F6.1)."""

from datetime import datetime, timezone

import pytest

import channel_registry
import reel_ingest
import reel_store
import safe_fetch
import youtube_api
from reel_fakes import (
    CHANNEL_A, CHANNEL_B, CHANNEL_C, FakeChannelsTable, FakeReelsTable, FakeYouTube,
    fixture_bytes, listing, make_api, video_resource,
)

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)


def channel(channel_id, handle):
    return channel_registry.build_channel_row(
        channel_id=channel_id, handle=handle, name=handle, category="Food",
        status="active", added_by="t", now=NOW,
    )


def run(fake, channels, *, reels=None, probe=None):
    api, meter = make_api(fake)
    table = FakeReelsTable(reels)
    channels_table = FakeChannelsTable(channels)
    summary = reel_ingest.run_ingest(
        channels, api=api, store=reel_store.ReelStore(table),
        channel_store=channel_registry.ChannelStore(channels_table),
        probe=probe or (lambda url: (200, None)), now=NOW,
    )
    return summary, table, channels_table, meter


def scripted():
    return (
        FakeYouTube()
        .when("playlistItems", fixture_bytes("playlist_shorts_a.json"), playlistId=channel_registry.shorts_playlist_id(CHANNEL_A))
        .when("playlistItems", fixture_bytes("playlist_shorts_b.json"), playlistId=channel_registry.shorts_playlist_id(CHANNEL_B))
        .when("videos", fixture_bytes("videos_two_ok.json"))
    )


def known_record(video_id="oldKnown0001"):
    video = youtube_api.to_video(video_resource(video_id))
    return reel_store.build_youtube_record(video, NOW)


def test_given_two_channels_when_run_then_new_shorts_are_stored_with_a_14_day_ttl():
    summary, table, channels, _ = run(
        scripted(), [channel(CHANNEL_A, "@chan.a"), channel(CHANNEL_B, "@chan.b")], reels=[known_record()]
    )

    stored = {sort_key: item for (_, sort_key), item in table.items.items()}
    assert set(stored) == {"youtube#oldKnown0001", "youtube#newShortA001", "youtube#newShortB001"}
    record = stored["youtube#newShortA001"]
    assert record["feed"] == "kashmir" and record["source"] == "youtube"
    assert record["permalink"] == "https://www.youtube.com/shorts/newShortA001"
    assert record["author_url"] == f"https://www.youtube.com/channel/{CHANNEL_A}"
    assert (record["title"], record["author_name"], record["duration_seconds"]) == ("New A", "Chan A", 45)
    assert record["ttl"] - int(NOW.timestamp()) == 14 * 24 * 3600
    assert (summary.videos_stored, summary.channels_failed) == (2, 0)


def test_given_stored_data_when_inspected_then_no_view_counts_or_statistics_are_kept():
    _, table, _, _ = run(scripted(), [channel(CHANNEL_A, "@chan.a"), channel(CHANNEL_B, "@chan.b")])

    for item in table.items.values():
        assert not {"viewCount", "view_count", "statistics", "likeCount"} & set(item)


def test_given_a_stored_video_when_run_again_then_it_is_not_fetched_or_stored_twice():
    fake = scripted()
    _, table, _, _ = run(fake, [channel(CHANNEL_A, "@chan.a")], reels=[known_record("newShortA001"), known_record()])

    assert fake.count("videos") == 0
    assert len(table.items) == 2


def test_given_a_run_when_it_reads_channels_then_each_row_records_the_time_and_no_error():
    _, _, channels, _ = run(scripted(), [channel(CHANNEL_A, "@chan.a"), channel(CHANNEL_B, "@chan.b")])

    assert channels.rows[CHANNEL_A]["last_ingested_at"] == "2026-12-13T12:00:00Z"
    assert "last_error" not in channels.rows[CHANNEL_A]


def test_given_one_channel_failing_when_run_then_the_others_continue_and_the_error_is_recorded():
    fake = scripted().when(
        "playlistItems", safe_fetch.FetchError("http_500"),
        playlistId=channel_registry.shorts_playlist_id(CHANNEL_A),
    )

    summary, table, channels, _ = run(fake, [channel(CHANNEL_A, "@chan.a"), channel(CHANNEL_B, "@chan.b")])

    assert channels.rows[CHANNEL_A]["last_error"] == "http_500"
    assert (summary.channels_failed, summary.channels_read) == (1, 1)
    assert "youtube#newShortB001" in {k for _, k in table.items}


def test_given_the_api_refusing_the_key_when_run_then_it_stops_at_once_without_more_calls():
    fake = FakeYouTube().when("playlistItems", safe_fetch.FetchError("http_403"))

    with pytest.raises(youtube_api.RunAborted) as caught:
        run(fake, [channel(CHANNEL_A, "@chan.a"), channel(CHANNEL_B, "@chan.b")])

    assert caught.value.reason == "api_forbidden"
    assert fake.count("playlistItems") == 1


def test_given_videos_that_may_not_be_shown_when_run_then_they_are_dropped():
    fake = (
        FakeYouTube()
        .when("playlistItems", fixture_bytes("playlist_shorts_a.json"))
        .when("videos", fixture_bytes("videos_mixed.json"))
    )
    # the playlist names newShortA001 and oldKnown0001; neither is in videos_mixed, so both are gone
    summary, table, _, _ = run(fake, [channel(CHANNEL_A, "@chan.a")])

    assert table.items == {}
    assert (summary.videos_stored, summary.videos_rejected) == (0, 2)


def test_given_a_missing_shorts_playlist_when_run_then_the_uploads_playlist_is_used_and_only_verified_shorts_are_kept():
    fake = (
        FakeYouTube()
        .when("playlistItems", safe_fetch.FetchError("http_404"), playlistId=channel_registry.shorts_playlist_id(CHANNEL_C))
        .when("playlistItems", fixture_bytes("playlist_uploads_c.json"), playlistId=channel_registry.uploads_playlist_id(CHANNEL_C))
        .when("videos", listing(video_resource("upShort00001"), video_resource("upLong000001", duration="PT10M")))
    )
    probed = []

    def probe(url):
        probed.append(url)
        return (200, None)

    summary, table, _, _ = run(fake, [channel(CHANNEL_C, "@chan.c")], probe=probe)

    assert [k for _, k in table.items] == ["youtube#upShort00001"]
    assert probed == ["https://www.youtube.com/shorts/upShort00001"]
    assert summary.videos_rejected == 1


def test_given_a_fallback_video_whose_shorts_address_redirects_to_watch_when_run_then_it_is_not_stored():
    fake = (
        FakeYouTube()
        .when("playlistItems", safe_fetch.FetchError("http_404"), playlistId=channel_registry.shorts_playlist_id(CHANNEL_C))
        .when("playlistItems", fixture_bytes("playlist_uploads_c.json"), playlistId=channel_registry.uploads_playlist_id(CHANNEL_C))
        .when("videos", listing(video_resource("upShort00001"), video_resource("upLong000001")))
    )

    _, table, _, _ = run(fake, [channel(CHANNEL_C, "@chan.c")], probe=lambda url: (303, "/watch?v=x"))

    assert table.items == {}


def test_given_a_regular_shorts_playlist_when_run_then_the_redirect_probe_is_not_used():
    probed = []

    run(scripted(), [channel(CHANNEL_A, "@chan.a")], probe=lambda url: probed.append(url) or (200, None))

    assert probed == []


@pytest.mark.parametrize(
    "result, expected",
    [((200, None), True), ((303, "https://www.youtube.com/watch?v=abc"), False), ((301, "/watch?v=abc"), False),
     ((303, "https://consent.youtube.com/m?continue=x"), True), ((404, None), True)],
)
def test_given_a_probe_answer_when_judged_then_only_a_redirect_to_watch_means_not_a_short(result, expected):
    assert reel_ingest.is_short_by_redirect("abc", lambda url: result) is expected


def test_given_a_probe_that_cannot_answer_when_judged_then_the_video_is_not_trusted_as_a_short():
    def probe(url):
        raise safe_fetch.FetchError("timeout")

    assert reel_ingest.is_short_by_redirect("abc", probe) is False


def test_given_a_run_when_finished_then_quota_is_one_unit_per_channel_plus_one_per_50_videos():
    _, _, _, meter = run(scripted(), [channel(CHANNEL_A, "@chan.a"), channel(CHANNEL_B, "@chan.b")])

    assert meter.units == 3
