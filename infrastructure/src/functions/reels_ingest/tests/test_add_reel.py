"""scripts/add_reel.py (story 16.F6.3). Fake table, saved oEmbed responses, no network."""

import importlib.util
import io
from datetime import datetime, timezone
from pathlib import Path

import pytest

import reel_instagram
import reel_store
import safe_fetch
from reel_fakes import FakeOembed, FakeReelsTable, oembed_answer

SCRIPTS = Path(__file__).parents[5] / "scripts"
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
ACTOR = "arn:aws:iam::123456789012:user/owner"
REEL = "https://www.instagram.com/reel/CuE2WNQs6vH/"

spec = importlib.util.spec_from_file_location("add_reel", SCRIPTS / "add_reel.py")
add_reel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(add_reel)


def call(argv, oembed=None, items=None):
    table = FakeReelsTable(items)
    out = io.StringIO()
    pauses = []
    oembed = oembed or FakeOembed(CuE2WNQs6vH=oembed_answer("instagram_oembed_reel.json"))
    code = add_reel.run(
        argv, store=reel_store.ReelStore(table), fetch_response=oembed, actor=ACTOR, now=NOW, out=out,
        sleep=pauses.append,
    )
    return code, table, out.getvalue(), oembed, pauses


def existing(shortcode):
    link = reel_instagram.parse_link(f"https://www.instagram.com/reel/{shortcode}/")
    return reel_instagram.build_instagram_record(link, title="old", user_name=None, added_by="o", now=NOW)


def test_given_a_public_reel_link_when_added_then_it_is_validated_and_stored_without_a_ttl(capsys):
    code, table, out, oembed, _ = call([REEL, "--title", "Dal lake", "--author", "@some.user"])

    assert code == 0
    row = table.items[("kashmir", "instagram#CuE2WNQs6vH")]
    assert row["source"] == "instagram" and row["permalink"] == REEL
    assert (row["title"], row["author_name"], row["author_url"]) == (
        "Dal lake", "@some.user", "https://www.instagram.com/some.user/",
    )
    assert row["published_at"] == "2026-12-13T12:00:00Z" and row["added_by"] == ACTOR
    assert "ttl" not in row
    assert len(oembed.urls) == 1
    assert "1 added, 0 skipped, 0 rejected, 0 could not be checked" in out
    assert '"action": "add"' in capsys.readouterr().err


def test_given_a_post_link_form_when_added_then_the_canonical_reel_link_is_stored():
    code, table, *_ = call(["https://www.instagram.com/p/CuE2WNQs6vH/?igsh=abc"])

    assert code == 0 and table.items[("kashmir", "instagram#CuE2WNQs6vH")]["permalink"] == REEL


def test_given_a_link_already_in_the_table_when_added_then_it_is_skipped_without_asking_oembed():
    code, table, out, oembed, _ = call([REEL], items=[existing("CuE2WNQs6vH")])

    assert code == 0 and "already in the table" in out and oembed.urls == []
    assert table.items[("kashmir", "instagram#CuE2WNQs6vH")]["title"] == "old"


@pytest.mark.parametrize(
    "link, answer, words",
    [
        ("https://www.instagram.com/reel/gone12345/", oembed_answer("instagram_oembed_not_found.json", 400), "private"),
        ("https://www.instagram.com/p/BsOGulcndj-/", oembed_answer("instagram_oembed_post.json"), "not a video"),
    ],
)
def test_given_a_deleted_private_or_non_video_post_when_added_then_it_is_rejected_with_a_clear_reason(link, answer, words):
    code, table, out, *_ = call([link], oembed=FakeOembed(**{link.rstrip("/").rsplit("/", 1)[1]: answer}))

    assert code == 1 and table.items == {}
    assert f"rejected {link}" in out and words in out


@pytest.mark.parametrize("link", ["https://example.com/reel/abcdef/", "https://www.instagram.com/someone/", "nonsense"])
def test_given_a_link_that_is_not_a_public_reel_when_added_then_it_is_rejected_before_any_call(link):
    code, table, out, oembed, _ = call([link])

    assert code == 1 and table.items == {} and oembed.urls == [] and "rejected" in out


def test_given_oembed_is_unreachable_when_added_then_nothing_is_stored_and_the_user_is_told_to_retry():
    code, table, out, *_ = call([REEL], oembed=FakeOembed(CuE2WNQs6vH=safe_fetch.FetchError("timeout")))

    assert code == 1 and table.items == {}
    assert "could not check" in out and "try again later" in out and "1 could not be checked" in out


def test_given_a_bad_author_when_added_then_it_is_rejected_before_any_call():
    code, table, out, oembed, _ = call([REEL, "--author", "not a name"])

    assert code == 1 and table.items == {} and oembed.urls == []


def test_given_a_file_when_added_then_each_line_is_handled_and_the_summary_counts_them(tmp_path):
    links = tmp_path / "links.txt"
    links.write_text(
        "# picks for December\n"
        "\n"
        f"{REEL} | @some.user | Dal lake at dawn\n"
        "https://www.instagram.com/reel/dup123456/\n"
        "https://www.instagram.com/reel/gone12345/\n"
        "https://www.instagram.com/p/BsOGulcndj-/\n"
        "not a link\n"
        f"{REEL}\n",
        encoding="utf-8",
    )
    oembed = FakeOembed(
        CuE2WNQs6vH=oembed_answer("instagram_oembed_reel.json"),
        gone12345=oembed_answer("instagram_oembed_not_found.json", 400),
        **{"BsOGulcndj-": oembed_answer("instagram_oembed_post.json")},
    )

    code, table, out, _, pauses = call(["--file", str(links)], oembed=oembed, items=[existing("dup123456")])

    assert code == 1
    assert sorted(k for _, k in table.items) == ["instagram#CuE2WNQs6vH", "instagram#dup123456"]
    assert table.items[("kashmir", "instagram#CuE2WNQs6vH")]["title"] == "Dal lake at dawn"
    assert "summary: 1 added, 2 skipped, 3 rejected, 0 could not be checked" in out
    assert len(oembed.urls) == 3 and len(pauses) == 2


def test_given_a_reel_in_the_table_when_removed_then_it_is_deleted_without_asking_oembed():
    code, table, out, oembed, _ = call([REEL, "--remove"], items=[existing("CuE2WNQs6vH")])

    assert code == 0 and table.items == {} and oembed.urls == []
    assert "removed instagram#CuE2WNQs6vH" in out and "1 removed" in out


def test_given_a_reel_not_in_the_table_when_removed_then_it_is_skipped():
    code, _, out, *_ = call([REEL, "--remove"])

    assert code == 0 and "not in the table" in out and "0 removed, 1 skipped" in out


def test_given_a_remove_with_a_title_when_run_then_the_arguments_are_refused():
    with pytest.raises(SystemExit):
        call([REEL, "--remove", "--title", "x"])


def test_given_neither_link_nor_file_when_run_then_the_arguments_are_refused():
    with pytest.raises(SystemExit):
        call([])


def test_given_a_missing_file_when_run_then_it_reports_and_fails(capsys):
    code, *_ = call(["--file", "does-not-exist.txt"])

    assert code == 1 and "cannot read" in capsys.readouterr().err
