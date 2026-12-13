"""scripts/manage_channels.py and scripts/run_reels_ingest.py (story 16.F6.1). Fake table, fake API."""

import importlib.util
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import channel_registry
from reel_fakes import CHANNEL_A, CHANNEL_B, FakeChannelsTable, FakeYouTube, FIXTURES, fixture_bytes, make_api

SCRIPTS = Path(__file__).parents[5] / "scripts"
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
ACTOR = "arn:aws:iam::123456789012:user/owner"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


manage = load("manage_channels")
run_script = load("run_reels_ingest")


def row(channel_id, handle, status="active", category="Food", name="Chan", **extra):
    built = channel_registry.build_channel_row(
        channel_id=channel_id, handle=handle, name=name, category=category, status=status, added_by="t", now=NOW
    )
    return {**built, **extra}


def call(argv, rows=None, fake=None):
    table = FakeChannelsTable(rows)
    out = io.StringIO()
    api_fake = fake or FakeYouTube().when("channels", fixture_bytes("channel_for_handle.json"))
    api, _ = make_api(api_fake)
    code = manage.run(
        argv, store=channel_registry.ChannelStore(table), api_factory=lambda: api,
        actor=ACTOR, now=NOW, out=out,
    )
    return code, table, out.getvalue(), api_fake


def test_given_a_known_handle_when_added_then_it_is_resolved_and_stored_active_with_who_added_it(capsys):
    code, table, out, fake = call(["add", "@the.umar.", "--category", "Your picks"])

    saved = table.rows["UCDkOJYIogu_Kqc3qVFt9UTA"]
    assert code == 0
    assert (saved["status"], saved["category"], saved["added_by"], saved["name"]) == (
        "active", "Your picks", ACTOR, "The Umar",
    )
    assert fake.calls[0][1]["forHandle"] == "@the.umar."
    log = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert log["action"] == "add" and log["actor"] == ACTOR


def test_given_an_unknown_handle_when_added_then_it_is_refused_and_nothing_is_written(capsys):
    fake = FakeYouTube().when("channels", fixture_bytes("channel_for_handle_unknown.json"))

    code, table, _, _ = call(["add", "@nobodyhere", "--category", "Food"], fake=fake)

    assert code == 1 and table.rows == {}
    assert "no channel" in capsys.readouterr().err


@pytest.mark.parametrize("status", ["active", "disabled", "candidate", "rejected"])
def test_given_a_channel_already_in_the_table_when_added_then_it_is_refused_whatever_its_status(status, capsys):
    existing = row("UCDkOJYIogu_Kqc3qVFt9UTA", "@the.umar.", status=status, name="Old name")

    code, table, _, _ = call(["add", "@the.umar.", "--category", "Food"], rows=[existing])

    assert code == 1 and table.rows["UCDkOJYIogu_Kqc3qVFt9UTA"]["name"] == "Old name"
    assert f"status {status}" in capsys.readouterr().err


def test_given_an_active_channel_when_disabled_then_enabled_again_the_row_records_each_change():
    rows = [row(CHANNEL_A, "@chan.a")]

    code, table, out, _ = call(["disable", "@chan.a"], rows=rows)
    assert code == 0 and table.rows[CHANNEL_A]["status"] == "disabled"
    assert table.rows[CHANNEL_A]["last_changed_by"] == ACTOR and table.rows[CHANNEL_A]["last_change"] == "disable"

    again = manage.run(
        ["enable", "@chan.a"], store=channel_registry.ChannelStore(table), api_factory=None,
        actor=ACTOR, now=NOW, out=io.StringIO(),
    )
    assert again == 0 and table.rows[CHANNEL_A]["status"] == "active"


def test_given_the_wrong_status_when_changed_then_it_is_refused(capsys):
    code, table, _, _ = call(["enable", "@chan.a"], rows=[row(CHANNEL_A, "@chan.a")])

    assert code == 1 and table.rows[CHANNEL_A]["status"] == "active"
    assert "cannot enable" in capsys.readouterr().err


def test_given_a_channel_when_removed_then_the_row_is_gone():
    code, table, _, _ = call(["remove", "@chan.a"], rows=[row(CHANNEL_A, "@chan.a"), row(CHANNEL_B, "@chan.b")])

    assert code == 0 and set(table.rows) == {CHANNEL_B}


def test_given_a_candidate_when_approved_with_a_category_then_it_goes_live():
    candidate = row(CHANNEL_A, "@chan.a", status="candidate", category="uncategorized")

    code, table, _, _ = call(["approve", "@chan.a", "--category", "Comedy"], rows=[candidate])

    assert code == 0
    assert (table.rows[CHANNEL_A]["status"], table.rows[CHANNEL_A]["category"]) == ("active", "Comedy")


def test_given_an_uncategorized_candidate_when_approved_without_a_category_then_it_is_refused(capsys):
    candidate = row(CHANNEL_A, "@chan.a", status="candidate", category="uncategorized")

    code, table, _, _ = call(["approve", "@chan.a"], rows=[candidate])

    assert code == 1 and table.rows[CHANNEL_A]["status"] == "candidate"
    assert "--category" in capsys.readouterr().err


def test_given_an_active_channel_when_approved_then_it_is_refused(capsys):
    code, _, _, _ = call(["approve", "@chan.a"], rows=[row(CHANNEL_A, "@chan.a")])

    assert code == 1


def test_given_a_candidate_when_rejected_then_it_stays_in_the_table_as_rejected():
    code, table, _, _ = call(["reject", "@chan.a"], rows=[row(CHANNEL_A, "@chan.a", status="candidate")])

    assert code == 0 and table.rows[CHANNEL_A]["status"] == "rejected"


def test_given_an_already_rejected_channel_when_rejected_again_then_it_is_refused():
    code, _, _, _ = call(["reject", "@chan.a"], rows=[row(CHANNEL_A, "@chan.a", status="rejected")])

    assert code == 1


def test_given_candidates_when_listed_then_the_newest_come_first_with_what_a_reviewer_needs():
    older = row(CHANNEL_A, "@older.one", status="candidate", subscriber_count=10, recent_shorts=3, sample_titles=["x"])
    newer = row(CHANNEL_B, "@newer.one", status="candidate")
    older["added_at"], newer["added_at"] = "2026-12-01T00:00:00Z", "2026-12-12T00:00:00Z"
    other = row("UCdddddddddddddddddddddd", "@active.one")

    code, _, out, _ = call(["list", "--status", "candidate"], rows=[older, newer, other])

    lines = out.splitlines()
    assert code == 0
    assert "@newer.one" in lines[0] and "@older.one" in lines[1]
    assert "subscribers=10" in lines[1] and "recent_shorts=3" in lines[1]
    assert "@active.one" not in out and lines[-1] == "2 channel(s)"


def test_given_no_status_when_listed_then_every_channel_is_shown():
    _, _, out, _ = call(["list"], rows=[row(CHANNEL_A, "@chan.a"), row(CHANNEL_B, "@chan.b", status="disabled")])

    assert out.splitlines()[-1] == "2 channel(s)"


def test_given_the_import_file_when_imported_twice_then_the_second_run_adds_nothing():
    first = call(["import", str(FIXTURES / "seed_small.json")])
    table = first[1]
    out = io.StringIO()
    second = manage.run(
        ["import", str(FIXTURES / "seed_small.json")], store=channel_registry.ChannelStore(table),
        api_factory=None, actor=ACTOR, now=NOW, out=out,
    )

    assert first[0] == 0 and "3 added" in first[2]
    assert [r["status"] for r in table.rows.values()].count("active") == 2
    assert second == 0 and "0 added, 3 already" in out.getvalue()


def test_given_a_broken_import_file_when_imported_then_nothing_is_written(tmp_path, capsys):
    broken = tmp_path / "broken.json"
    entries = json.loads((FIXTURES / "seed_small.json").read_text(encoding="utf-8"))
    entries[2]["channel_id"] = "not-a-channel"
    broken.write_text(json.dumps(entries), encoding="utf-8")

    code, table, _, _ = call(["import", str(broken)])

    assert code == 1 and table.rows == {}


def test_given_the_run_script_when_building_the_call_then_it_targets_the_environments_function():
    request = run_script.invocation("dev", "recheck")

    assert request["FunctionName"] == "knotify-reels-ingest-dev"
    assert json.loads(request["Payload"]) == {"task": "recheck"}


def test_given_a_function_error_when_run_then_the_script_exits_nonzero(capsys):
    class Client:
        def invoke(self, **kwargs):
            return {"FunctionError": "Unhandled", "Payload": io.BytesIO(b'{"errorMessage": "boom"}')}

    assert run_script.run("dev", "ingest", Client()) == 1
    assert "boom" in capsys.readouterr().out
