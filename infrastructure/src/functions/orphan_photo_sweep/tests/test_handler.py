"""Handler wiring of the orphan photo sweep: dry-run default, event override, DB lookup."""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sweeper

os.environ.setdefault("MALE_BUCKET_NAME", "male")
os.environ.setdefault("FEMALE_BUCKET_NAME", "female")

_FAKES = os.path.join(os.path.dirname(__file__), "..", "..", "uploads", "tests", "fakes.py")
_spec = importlib.util.spec_from_file_location("versioned_s3_fakes", _FAKES)
_fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fakes)

_hspec = importlib.util.spec_from_file_location(
    "orphan_photo_sweep_handler_under_test", os.path.join(os.path.dirname(__file__), "..", "handler.py")
)
h = importlib.util.module_from_spec(_hspec)
_hspec.loader.exec_module(h)

OLD = datetime.now(timezone.utc) - timedelta(days=3)
HASH = "c" * 64


@pytest.fixture
def s3(monkeypatch):
    fake = _fakes.FakeVersionedS3()
    monkeypatch.setattr(h, "_s3_client", lambda: fake)
    monkeypatch.setattr(h, "photo_ids_with_rows", lambda ids: set())
    return fake


def _orphan(s3, bucket="male") -> str:
    key = f"Incoming/{HASH}/{uuid.uuid4()}.jpg"
    s3.upload(bucket, key, b"x", modified=OLD)
    return key


def test_given_no_dry_run_setting_when_handler_runs_then_nothing_is_deleted(s3, monkeypatch):
    monkeypatch.delenv("DRY_RUN", raising=False)
    key = _orphan(s3)

    result = h.handler({}, None)

    assert result["dry_run"] is True
    assert s3.all_keys_with_any_version("male") == [key]


@pytest.mark.parametrize("value", ["true", "", "False ", "0", "no", "garbage"])
def test_given_env_value_other_than_false_when_resolved_then_dry_run(value, monkeypatch):
    monkeypatch.setenv("DRY_RUN", value)
    expected = value.strip().lower() != "false"

    assert h.resolve_dry_run({}) is expected


def test_given_env_false_when_handler_runs_then_orphans_are_deleted_in_both_buckets(s3, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "false")
    _orphan(s3, "male")
    _orphan(s3, "female")

    result = h.handler({}, None)

    assert result["dry_run"] is False
    assert s3.all_keys_with_any_version("male") == [] and s3.all_keys_with_any_version("female") == []


def test_given_env_false_when_event_forces_dry_run_then_nothing_is_deleted(s3, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "false")
    key = _orphan(s3)

    h.handler({"dry_run": True}, None)

    assert s3.all_keys_with_any_version("male") == [key]


def test_given_env_true_when_event_says_dry_run_false_then_orphans_are_deleted(s3, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "true")
    _orphan(s3)

    h.handler({"dry_run": False}, None)

    assert s3.all_keys_with_any_version("male") == []


def test_given_string_dry_run_in_event_when_resolved_then_it_is_ignored_and_env_applies(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "true")

    assert h.resolve_dry_run({"dry_run": "false"}) is True


def test_given_limit_exceeded_when_applying_then_handler_fails_and_deletes_nothing(s3, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("MAX_ORPHANS", "1")
    keys = [_orphan(s3), _orphan(s3)]

    with pytest.raises(sweeper.TooManyOrphans):
        h.handler({}, None)

    assert sorted(s3.all_keys_with_any_version("male")) == sorted(keys)


def test_given_photo_with_row_when_applying_then_the_database_answer_keeps_it(s3, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "false")
    photo = str(uuid.uuid4())
    key = f"Incoming/{HASH}/{photo}.jpg"
    s3.upload("male", key, b"x", modified=OLD)
    monkeypatch.setattr(h, "photo_ids_with_rows", lambda ids: {photo} & set(ids))

    h.handler({}, None)

    assert s3.all_keys_with_any_version("male") == [key]


def test_given_a_run_when_it_finishes_then_a_metric_line_with_both_counts_is_printed(s3, monkeypatch, capsys):
    monkeypatch.setenv("DRY_RUN", "true")
    _orphan(s3)

    h.handler({}, None)

    line = [l for l in capsys.readouterr().out.splitlines() if "_aws" in l][-1]
    assert '"OrphanFolders": 1' in line and '"OrphanFoldersDeleted": 0' in line


def test_given_lookup_sql_when_executed_then_it_selects_only_by_uuid_array_parameter(monkeypatch):
    executed = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            executed.append((" ".join(sql.split()), params))

        def fetchall(self):
            return [("p1",)]

    class Conn:
        closed = False

        def cursor(self):
            return Cursor()

    monkeypatch.setattr(h, "_get_conn", lambda: Conn())

    assert h.photo_ids_with_rows(["p1", "p2"]) == {"p1"}
    assert executed == [("SELECT photo_id::text FROM user_photos WHERE photo_id = ANY(%s::uuid[])", (["p1", "p2"],))]
