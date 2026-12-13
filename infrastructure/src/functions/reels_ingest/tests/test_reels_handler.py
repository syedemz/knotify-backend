"""Handler routing, secret handling and metrics (story 16.F6.1). No AWS, no network."""

import json
from types import SimpleNamespace

import pytest

import channel_registry
import reels_handler
import safe_fetch
import youtube_api
from reel_fakes import CHANNEL_A, FakeChannelsTable, FakeReelsTable, FakeYouTube, fixture_bytes, listing
from datetime import datetime, timezone

NOW = datetime(2026, 12, 13, tzinfo=timezone.utc)


@pytest.fixture
def wired(monkeypatch):
    channels = FakeChannelsTable(
        [
            channel_registry.build_channel_row(
                channel_id=CHANNEL_A, handle="@chan.a", name="Chan A", category="Food",
                status="active", added_by="t", now=NOW,
            ),
            channel_registry.build_channel_row(
                channel_id="UCdddddddddddddddddddddd", handle="@chan.d", name="Chan D", category="Food",
                status="disabled", added_by="t", now=NOW,
            ),
        ]
    )
    reels = FakeReelsTable()
    fake = (
        FakeYouTube()
        .when("playlistItems", fixture_bytes("playlist_shorts_b.json"))
        .when("videos", fixture_bytes("videos_two_ok.json"))
    )
    monkeypatch.setattr(
        reels_handler, "_dynamodb_table",
        lambda name: {"REEL_CHANNELS_TABLE_NAME": channels, "REELS_TABLE_NAME": reels}[name],
    )
    monkeypatch.setattr(reels_handler, "_api_key", lambda: "k")
    monkeypatch.setattr(
        youtube_api, "build_api", lambda key, meter: youtube_api.YouTubeApi(fake, meter)
    )
    return SimpleNamespace(channels=channels, reels=reels, fake=fake)


def metric_lines(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


def test_given_an_empty_event_when_invoked_then_it_ingests_active_channels_only(wired, capsys):
    result = reels_handler.handler({}, None)

    assert result["task"] == "ingest" and result["videos_stored"] == 1
    assert wired.fake.count("playlistItems") == 1
    assert [k for _, k in wired.reels.items] == ["youtube#newShortB001"]


def test_given_a_run_when_finished_then_one_metric_line_carries_quota_and_counts(wired, capsys):
    reels_handler.handler({"task": "ingest"}, None)

    (line,) = metric_lines(capsys)
    declared = line["_aws"]["CloudWatchMetrics"][0]
    assert declared["Namespace"] == "Knotify/Reels"
    assert declared["Dimensions"] == [["Task"], []]
    assert {m["Name"] for m in declared["Metrics"]} >= {"QuotaUnitsUsed", "VideosSeen", "ChannelsFailed"}
    assert line["Task"] == "ingest" and line["QuotaUnitsUsed"] == 2 and line["VideosSeen"] == 1


def test_given_the_recheck_task_when_invoked_then_stored_videos_are_checked(wired):
    reels_handler.handler({"task": "ingest"}, None)
    wired.fake.when("videos", listing())

    result = reels_handler.handler({"task": "recheck"}, None)

    assert result["videos_removed"] == 1 and wired.reels.items == {}


def test_given_the_discover_task_when_invoked_then_the_shipped_search_terms_are_used(wired):
    wired.fake.when("search", listing())

    result = reels_handler.handler({"task": "discover"}, None)

    assert result["searches_run"] == wired.fake.count("search") > 0


def test_given_an_unknown_task_when_invoked_then_it_fails_loudly(wired):
    with pytest.raises(ValueError):
        reels_handler.handler({"task": "wipe"}, None)


def test_given_the_key_being_refused_when_invoked_then_the_run_fails_and_a_metric_says_so(wired, capsys):
    wired.fake.when("playlistItems", safe_fetch.FetchError("http_403"))

    with pytest.raises(youtube_api.RunAborted):
        reels_handler.handler({"task": "ingest"}, None)

    (line,) = metric_lines(capsys)
    assert line["RunAborted"] == 1


@pytest.mark.parametrize("stored, expected", [("plain-key\n", "plain-key"), ('{"api_key": "json-key"}', "json-key")])
def test_given_a_secret_when_read_then_plain_and_json_forms_work_and_it_is_read_once(monkeypatch, stored, expected):
    calls = []

    class Client:
        def get_secret_value(self, SecretId):
            calls.append(SecretId)
            return {"SecretString": stored}

    monkeypatch.setitem(__import__("sys").modules, "boto3", SimpleNamespace(client=lambda name: Client()))
    monkeypatch.setenv("YOUTUBE_API_KEY_SECRET_ID", "knotify/dev/youtube-api-key")
    reels_handler._resources.clear()

    assert reels_handler._api_key() == expected
    assert reels_handler._api_key() == expected
    assert calls == ["knotify/dev/youtube-api-key"]
    reels_handler._resources.clear()


def test_the_api_key_never_appears_in_logs_or_metrics(wired, capsys, caplog, monkeypatch):
    monkeypatch.setattr(reels_handler, "_api_key", lambda: "SUPER-SECRET-KEY-VALUE")

    reels_handler.handler({"task": "ingest"}, None)

    assert "SUPER-SECRET-KEY-VALUE" not in capsys.readouterr().out + caplog.text


def test_given_the_recheck_task_when_invoked_then_instagram_reels_are_rechecked_too_and_counted(wired, monkeypatch, capsys):
    import reel_instagram
    from reel_fakes import FakeOembed, oembed_answer

    oembed = FakeOembed(
        CuE2WNQs6vH=oembed_answer("instagram_oembed_reel.json"),
        gone12345=oembed_answer("instagram_oembed_not_found.json", 400),
    )
    monkeypatch.setattr(
        reels_handler, "_check_instagram", lambda code: reel_instagram.check_embed(code, oembed)
    )
    for code in ("CuE2WNQs6vH", "gone12345"):
        link = reel_instagram.parse_link(f"https://www.instagram.com/reel/{code}/")
        record = reel_instagram.build_instagram_record(link, title=None, user_name=None, added_by="o", now=NOW)
        wired.reels.items[("kashmir", record["sort_key"])] = record
    wired.fake.when("videos", listing())

    result = reels_handler.handler({"task": "recheck"}, None)

    assert (result["instagram_rechecked"], result["instagram_removed"]) == (2, 1)
    assert [k for _, k in wired.reels.items] == ["instagram#CuE2WNQs6vH"]
    (line,) = metric_lines(capsys)
    assert line["InstagramRemoved"] == 1 and line["InstagramRechecked"] == 2


def test_given_a_real_check_when_instagram_is_rechecked_then_it_goes_through_the_safe_fetcher(monkeypatch):
    import reel_instagram

    seen = {}

    def fake_builder(*, user_agent):
        seen["user_agent"] = user_agent
        return lambda url: (200, fixture_bytes("instagram_oembed_reel.json"))

    monkeypatch.setattr(reels_handler, "_resources", {})
    monkeypatch.setattr(safe_fetch, "build_fetch_response", fake_builder)

    verdict = reels_handler._check_instagram("CuE2WNQs6vH")

    assert verdict.outcome == reel_instagram.OK and seen["user_agent"] == reel_instagram.USER_AGENT
