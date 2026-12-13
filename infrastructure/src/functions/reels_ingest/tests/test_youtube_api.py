"""YouTube API parsing, filtering and quota counting (story 16.F6.1). Saved responses only."""

import pytest

import safe_fetch
import youtube_api
from reel_fakes import FakeYouTube, fixture_bytes, fixture_json, listing, make_api, video_resource


@pytest.mark.parametrize(
    "text, seconds",
    [("PT45S", 45), ("PT1M5S", 65), ("PT3M", 180), ("PT1H", 3600), ("P1DT1S", 86401)],
)
def test_given_an_iso_duration_when_parsed_then_seconds(text, seconds):
    assert youtube_api.parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "45", "PT", "P", "abc"])
def test_given_a_bad_duration_when_parsed_then_api_error(text):
    with pytest.raises(youtube_api.ApiError):
        youtube_api.parse_duration(text)


@pytest.mark.parametrize(
    "video_id, reason",
    [
        ("okShort0001", None),
        ("privVid0001", "not_public"),
        ("noEmbed0001", "not_embeddable"),
        ("kidsVid0001", "made_for_kids"),
        ("ageVid00001", "age_restricted"),
        ("blockIN0001", "blocked_in_india"),
        ("allowUS0001", "blocked_in_india"),
        ("allowIN0001", None),
        ("longVid0001", "too_long"),
        ("exact1800001", None),
        ("liveVid0001", "live"),
        ("unproc00001", "not_processed"),
    ],
)
def test_given_a_video_when_checked_then_only_showable_ones_pass(video_id, reason):
    items = {item["id"]: item for item in fixture_json("videos_mixed.json")["items"]}

    assert youtube_api.disqualification_reason(items[video_id]) == reason


def test_given_a_video_resource_when_converted_then_fields_are_read():
    item = fixture_json("videos_two_ok.json")["items"][0]

    video = youtube_api.to_video(item)

    assert (video.video_id, video.title, video.duration_seconds) == ("newShortA001", "New A", 45)
    assert video.channel_name == "Chan A"
    assert video.published_at.isoformat() == "2026-12-10T08:30:00+00:00"


def test_given_a_known_handle_when_resolved_then_the_channel_is_returned_and_one_unit_spent():
    fake = FakeYouTube().when("channels", fixture_bytes("channel_for_handle.json"))
    api, meter = make_api(fake)

    profile = api.channel_by_handle("@the.umar.")

    assert (profile.channel_id, profile.name, profile.subscriber_count) == (
        "UCDkOJYIogu_Kqc3qVFt9UTA",
        "The Umar",
        12345,
    )
    assert fake.calls[0][1]["forHandle"] == "@the.umar."
    assert meter.units == 1


def test_given_an_unknown_handle_when_resolved_then_none():
    fake = FakeYouTube().when("channels", fixture_bytes("channel_for_handle_unknown.json"))
    api, _ = make_api(fake)

    assert api.channel_by_handle("@nobodyhere") is None


def test_given_hidden_subscribers_when_profiled_then_the_count_is_absent():
    fake = FakeYouTube().when("channels", fixture_bytes("channels_candidates.json"))
    api, _ = make_api(fake)

    profiles = api.channel_profiles(["UCnewtwonewtwonewtwonew2"])

    assert profiles["UCnewtwonewtwonewtwonew2"].subscriber_count is None
    assert profiles["UCnohandlenohandlenohan1"].handle is None


def test_given_120_ids_when_asking_videos_then_three_calls_of_at_most_50_and_three_units():
    fake = FakeYouTube().when("videos", listing())
    api, meter = make_api(fake)
    ids = [f"vid{n:08d}" for n in range(120)]

    api.videos(ids)

    sizes = [len(params["id"].split(",")) for resource, params in fake.calls if resource == "videos"]
    assert sizes == [50, 50, 20]
    assert meter.units == 3
    assert all(params["part"] == "snippet,contentDetails,status" for _, params in fake.calls)


def test_given_no_ids_when_asking_videos_then_no_call_is_made():
    fake = FakeYouTube()
    api, meter = make_api(fake)

    assert api.videos([]) == {}
    assert fake.calls == [] and meter.units == 0


def test_given_a_search_when_run_then_it_costs_100_units_and_is_strictly_filtered():
    from datetime import datetime, timezone

    fake = FakeYouTube().when("search", fixture_bytes("search_comedy.json"))
    api, meter = make_api(fake)

    hits = api.search_short_videos("kashmiri comedy", datetime(2026, 11, 13, tzinfo=timezone.utc))

    params = fake.calls[0][1]
    assert meter.units == 100
    assert (params["safeSearch"], params["type"], params["videoDuration"], params["regionCode"]) == (
        "strict",
        "video",
        "short",
        "IN",
    )
    assert params["publishedAfter"] == "2026-11-13T00:00:00Z"
    assert [hit.video_id for hit in hits][:2] == ["sv000000001", "sv000000002"]


def test_given_a_playlist_when_read_then_ids_and_dates_come_back():
    fake = FakeYouTube().when("playlistItems", fixture_bytes("playlist_shorts_a.json"))
    api, _ = make_api(fake)

    entries = api.playlist_entries("UUSHaaaa", 10)

    assert [entry.video_id for entry in entries] == ["newShortA001", "oldKnown0001"]


def test_given_a_non_json_answer_when_called_then_api_error():
    api, _ = make_api(FakeYouTube().when("videos", b"<html>nope</html>"))

    with pytest.raises(youtube_api.ApiError) as caught:
        api.videos(["abc"])

    assert caught.value.reason == "bad_json"


def test_given_the_api_key_when_building_the_client_then_it_travels_in_a_header_not_the_url(monkeypatch):
    captured = {}

    def build_fetch(**kwargs):
        captured.update(kwargs)
        return lambda url: b"{}"

    monkeypatch.setattr(safe_fetch, "build_fetch", build_fetch)

    youtube_api.build_api("secret-key", youtube_api.QuotaMeter())

    assert captured["extra_headers"] == {"X-Goog-Api-Key": "secret-key"}
    assert captured["user_agent"].startswith("KnotifyReelsIngest/")


def test_a_urls_built_for_calls_never_contain_a_key_parameter():
    fake = FakeYouTube().when("videos", listing(video_resource("a")))
    api, _ = make_api(fake)

    api.videos(["a"])

    assert "key=" not in fake.urls[0]
