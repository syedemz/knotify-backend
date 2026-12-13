"""Channel rows, the import file and the ReelChannels store (story 16.F6.1)."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

import channel_registry as registry
from reel_fakes import CHANNEL_A, FakeChannelsTable, fixture_json

NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
REAL_SEED = Path(__file__).parents[6] / "questions" / "reel_channels_seed.json"


def row(channel_id=CHANNEL_A, handle="@chan.a", status="active", **extra):
    built = registry.build_channel_row(
        channel_id=channel_id, handle=handle, name="Chan A", category="Food",
        status=status, added_by="tester", now=NOW,
    )
    return {**built, **extra}


@pytest.mark.parametrize("raw, expected", [("@abc", "@abc"), ("abc", "@abc"), ("  @A.b_c-1 ", "@A.b_c-1")])
def test_given_a_handle_when_normalised_then_it_starts_with_an_at_sign(raw, expected):
    assert registry.normalize_handle(raw) == expected


@pytest.mark.parametrize("raw", ["@", "@ab", "@has space", "@a/b", "@" + "x" * 31])
def test_given_a_bad_handle_when_normalised_then_it_is_refused(raw):
    with pytest.raises(registry.RegistryError):
        registry.normalize_handle(raw)


def test_given_a_channel_id_when_deriving_playlists_then_uc_is_swapped_for_the_prefix():
    channel_id = "UCDkOJYIogu_Kqc3qVFt9UTA"

    assert registry.shorts_playlist_id(channel_id) == "UUSHDkOJYIogu_Kqc3qVFt9UTA"
    assert registry.uploads_playlist_id(channel_id) == "UUDkOJYIogu_Kqc3qVFt9UTA"


@pytest.mark.parametrize("channel_id", ["", "UC123", "XXDkOJYIogu_Kqc3qVFt9UTA", "UCDkOJYIogu_Kqc3qVFt9UTAx"])
def test_given_a_malformed_channel_id_when_checked_then_it_is_refused(channel_id):
    with pytest.raises(registry.RegistryError):
        registry.check_channel_id(channel_id)


def test_given_a_row_when_built_then_it_has_every_field_the_table_documents():
    built = row()

    assert built == {
        "channel_id": CHANNEL_A, "handle": "@chan.a", "name": "Chan A", "category": "Food",
        "status": "active", "added_at": "2026-12-13T12:00:00Z", "added_by": "tester",
    }


def test_given_the_import_file_when_parsed_then_enabled_means_active_and_disabled_means_disabled():
    rows = registry.parse_seed(fixture_json("seed_small.json"), added_by="owner", now=NOW)

    assert [r["status"] for r in rows] == ["active", "active", "disabled"]
    assert all(r["added_by"] == "owner" for r in rows)


def test_given_a_duplicate_channel_in_the_import_file_when_parsed_then_nothing_is_accepted():
    entries = fixture_json("seed_small.json")
    entries.append(dict(entries[0]))

    with pytest.raises(registry.RegistryError):
        registry.parse_seed(entries, added_by="owner", now=NOW)


def test_given_an_unknown_field_in_the_import_file_when_parsed_then_it_is_refused():
    entries = fixture_json("seed_small.json")
    entries[1]["extra"] = 1

    with pytest.raises(registry.RegistryError):
        registry.parse_seed(entries, added_by="owner", now=NOW)


@pytest.mark.skipif(not REAL_SEED.exists(), reason="owner's seed file is outside the repository")
def test_given_the_real_seed_file_when_parsed_then_100_channels_in_8_categories_are_active():
    import json

    rows = registry.parse_seed(json.loads(REAL_SEED.read_text(encoding="utf-8")), added_by="owner", now=NOW)

    assert len(rows) == 100
    assert len({r["category"] for r in rows}) == 8
    assert {r["status"] for r in rows} == {"active"}


def test_given_a_handle_in_other_case_when_found_then_the_row_matches():
    rows = [row(handle="@Chan.A")]

    assert registry.find_by_handle(rows, "@chan.a")["channel_id"] == CHANNEL_A
    with pytest.raises(registry.RegistryError):
        registry.find_by_handle(rows, "@other")


def test_given_a_new_channel_when_added_twice_then_the_second_add_changes_nothing():
    table = FakeChannelsTable()
    store = registry.ChannelStore(table)

    assert store.add(row()) is True
    assert store.add({**row(), "name": "Changed"}) is False
    assert table.rows[CHANNEL_A]["name"] == "Chan A"


def test_given_a_status_change_when_set_then_who_and_when_are_recorded_on_the_row():
    table = FakeChannelsTable([row()])
    store = registry.ChannelStore(table)

    store.set_status(CHANNEL_A, "disabled", by="arn:aws:iam::1:user/me", now=NOW, change="disable")

    saved = table.rows[CHANNEL_A]
    assert saved["status"] == "disabled"
    assert (saved["last_changed_by"], saved["last_changed_at"], saved["last_change"]) == (
        "arn:aws:iam::1:user/me", "2026-12-13T12:00:00Z", "disable",
    )


def test_given_a_failure_then_a_success_when_recorded_then_the_error_is_cleared():
    table = FakeChannelsTable([row()])
    store = registry.ChannelStore(table)

    store.record_ingest(CHANNEL_A, NOW, "http_404")
    assert table.rows[CHANNEL_A]["last_error"] == "http_404"
    store.record_ingest(CHANNEL_A, NOW, None)

    assert "last_error" not in table.rows[CHANNEL_A]
    assert table.rows[CHANNEL_A]["last_ingested_at"] == "2026-12-13T12:00:00Z"


def test_given_rows_when_sorted_newest_first_then_the_latest_added_is_first():
    older, newer = row(), row()
    older["added_at"], newer["added_at"] = "2026-12-01T00:00:00Z", "2026-12-12T00:00:00Z"

    assert registry.newest_first([older, newer])[0] is newer
