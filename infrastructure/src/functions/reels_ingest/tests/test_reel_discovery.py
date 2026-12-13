"""The daily discovery of candidate channels (story 16.F6.1)."""

from datetime import datetime, timezone

import pytest

import channel_registry
import reel_discovery
import youtube_api
import safe_fetch
from reel_fakes import FakeChannelsTable, FakeYouTube, fixture_bytes, make_api

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
NEW_ONE = "UCnewnewnewnewnewnewnew0"
NEW_TWO = "UCnewtwonewtwonewtwonew2"
KNOWN = "UCknownknownknownknown1x"
REJECTED = "UCrejectedrejectedrejec1"
NO_HANDLE = "UCnohandlenohandlenohan1"


def existing(channel_id, status):
    return channel_registry.build_channel_row(
        channel_id=channel_id, handle="@existing", name="Existing", category="Food",
        status=status, added_by="owner", now=NOW,
    )


def scripted():
    return (
        FakeYouTube()
        .when("search", fixture_bytes("search_comedy.json"), q="comedy")
        .when("search", fixture_bytes("search_food.json"), q="food")
        .when("channels", fixture_bytes("channels_candidates.json"))
        .when(
            "playlistItems",
            lambda params: fixture_bytes("playlist_shorts_a.json"),
        )
    )


def run(terms=("comedy", "food"), fake=None, rows=None):
    fake = fake or scripted()
    api, meter = make_api(fake)
    table = FakeChannelsTable(rows or [existing(KNOWN, "active"), existing(REJECTED, "rejected")])
    summary = reel_discovery.run_discovery(list(terms), api=api, channel_store=channel_registry.ChannelStore(table), now=NOW)
    return summary, table, fake, meter


def test_given_new_channels_when_discovered_then_they_are_stored_as_candidates_only():
    summary, table, _, _ = run()

    assert set(table.rows) == {KNOWN, REJECTED, NEW_ONE, NEW_TWO}
    row = table.rows[NEW_ONE]
    assert row["status"] == "candidate" and row["added_by"] == "discovery"
    assert row["category"] == "uncategorized"
    assert row["handle"] == "@funnykash" and row["name"] == "Funny Kash"
    assert summary.candidates_added == 2


def test_given_a_candidate_when_stored_then_it_carries_what_a_reviewer_needs():
    _, table, _, _ = run()

    row = table.rows[NEW_ONE]
    assert row["subscriber_count"] == 5400
    assert row["recent_shorts"] == 2
    assert row["sample_titles"] == ["Funny Kashmiri 1", "Funny Kashmiri 2", "Wazwan 1"]
    assert row["found_via"] == ["comedy", "food"]
    assert "subscriber_count" not in table.rows[NEW_TWO]


def test_given_active_or_rejected_channels_when_found_then_they_are_not_suggested_again():
    _, table, _, _ = run()

    assert table.rows[REJECTED]["status"] == "rejected"
    assert table.rows[KNOWN]["status"] == "active"
    assert table.rows[REJECTED]["added_by"] == "owner"


def test_given_a_channel_without_a_handle_when_found_then_it_is_skipped():
    _, table, _, _ = run()

    assert NO_HANDLE not in table.rows


def test_given_the_searches_when_run_then_the_cost_is_100_units_each():
    _, _, fake, meter = run()

    searches = fake.count("search")
    assert searches == 2
    assert meter.units >= 200 and meter.units == 200 + fake.count("channels") + fake.count("playlistItems")


def test_given_a_candidate_added_meanwhile_by_the_owner_when_discovered_then_it_is_not_overwritten():
    table = FakeChannelsTable([existing(KNOWN, "active")])
    api, _ = make_api(scripted())
    store = channel_registry.ChannelStore(table)
    original = store.add

    def add_after_owner_acted(row):
        table.rows[row["channel_id"]] = {**row, "status": "rejected"}
        return original(row)

    store.add = add_after_owner_acted
    reel_discovery.run_discovery(["comedy"], api=api, channel_store=store, now=NOW)

    assert table.rows[NEW_ONE]["status"] == "rejected"


def test_given_one_failing_search_when_run_then_the_other_searches_still_count():
    fake = scripted().when("search", safe_fetch.FetchError("http_500"), q="comedy")

    summary, table, _, _ = run(fake=fake)

    assert summary.searches_run == 1
    assert NEW_TWO in table.rows


def test_given_a_refused_key_when_searching_then_the_run_aborts_after_one_call():
    fake = FakeYouTube().when("search", safe_fetch.FetchError("http_403"))

    with pytest.raises(youtube_api.RunAborted):
        run(fake=fake)

    assert fake.count("search") == 1


def test_given_a_missing_shorts_playlist_when_discovered_then_recent_shorts_is_left_out():
    fake = scripted().when("playlistItems", safe_fetch.FetchError("http_404"))

    _, table, _, _ = run(fake=fake)

    assert "recent_shorts" not in table.rows[NEW_ONE]


def test_given_more_than_50_new_channels_when_discovered_then_only_the_best_50_are_taken():
    hits = [
        {"id": {"videoId": f"v{n:010d}"}, "snippet": {"channelId": f"UC{n:022d}", "title": f"t{n}"}}
        for n in range(60)
    ]
    import json

    fake = (
        FakeYouTube()
        .when("search", json.dumps({"items": hits}).encode())
        .when("channels", lambda params: json.dumps({"items": []}).encode())
    )
    api, _ = make_api(fake)
    table = FakeChannelsTable()

    reel_discovery.run_discovery(["x"], api=api, channel_store=channel_registry.ChannelStore(table), now=NOW)

    asked = [id_ for call, params in fake.calls if call == "channels" for id_ in params["id"].split(",")]
    assert len(asked) == reel_discovery.MAX_NEW_CANDIDATES_PER_RUN


def test_given_the_shipped_search_list_when_loaded_then_it_is_valid_and_within_the_daily_search_limit():
    import json
    from pathlib import Path

    terms = json.loads((Path(reel_discovery.__file__).with_name("reel_search_terms.json")).read_text(encoding="utf-8"))

    assert len(reel_discovery.load_search_terms(terms)) <= reel_discovery.MAX_SEARCHES_PER_DAY


@pytest.mark.parametrize(
    "terms", [[], [""], ["a", "A"], [f"term {n}" for n in range(41)]],
)
def test_given_a_bad_search_list_when_loaded_then_it_fails_loudly(terms):
    with pytest.raises(ValueError):
        reel_discovery.load_search_terms(terms)
