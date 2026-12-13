"""Story 16.F2.8 - migrate_legacy_photos.py, with the database, Lambda and S3 mocked."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_SCRIPTS_DIR = Path(__file__).parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import migrate_legacy_photos as script  # noqa: E402

_USER = "aaaaaaaa-0000-4000-8000-000000000001"
_HASH = hashlib.sha256(_USER.encode()).hexdigest()
_KEY_1 = f"{_HASH}/ProfileImages/one.jpg"
_KEY_2 = f"{_HASH}/ProfileImages/two.jpg"
_SELFIE = f"{_HASH}/Selfie/s.jpg"


def _conn(*, fetchall):
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchall.return_value = fetchall
    conn.cursor.return_value = cur
    return conn, cur


def _legacy(jobs=None):
    legacy = MagicMock()
    legacy.is_flat_photo_key = script._load_legacy_import().is_flat_photo_key
    legacy.PhotoLimitReached = script._load_legacy_import().PhotoLimitReached
    legacy.start_import.return_value = jobs or []
    return legacy


_ARGS = dict(male_bucket="male-b", female_bucket="female-b", photos_function="knotify-photos-dev")


def test_given_dry_run_then_nothing_is_written_or_invoked():
    conn, _ = _conn(fetchall=[(_USER, "Male", [_KEY_1, _KEY_2])])
    lambda_client = MagicMock()
    legacy = _legacy()

    counts = script.run_import(conn, lambda_client, legacy, apply=False, **_ARGS)

    assert counts == {"users": 1, "keys": 2, "skipped": 0, "failed": 0}
    legacy.start_import.assert_not_called()
    lambda_client.invoke.assert_not_called()
    conn.commit.assert_not_called()


def test_given_apply_then_rows_inserted_and_processor_invoked_per_key_with_user_bucket():
    real = script._load_legacy_import()
    jobs = [real.ImportJob("p1", _KEY_1, True), real.ImportJob("p2", _KEY_2, False)]
    conn, _ = _conn(fetchall=[(_USER, "Female", [_KEY_1, _KEY_2])])
    lambda_client = MagicMock()
    legacy = _legacy(jobs)

    counts = script.run_import(conn, lambda_client, legacy, apply=True, **_ARGS)

    assert counts["keys"] == 2 and counts["failed"] == 0
    legacy.start_import.assert_called_once()
    assert legacy.start_import.call_args.args[1:] == (_USER, [_KEY_1, _KEY_2])
    payloads = [json.loads(c.kwargs["Payload"]) for c in lambda_client.invoke.call_args_list]
    assert [p["source_key"] for p in payloads] == [_KEY_1, _KEY_2]
    assert [p["prefer_main"] for p in payloads] == [True, False]
    assert {p["bucket"] for p in payloads} == {"female-b"}
    assert all(p["action"] == "process_photo" for p in payloads)
    assert lambda_client.invoke.call_args.kwargs["FunctionName"] == "knotify-photos-dev"
    assert lambda_client.invoke.call_args.kwargs["InvocationType"] == "Event"


def test_given_selfie_or_foreign_key_then_it_is_never_imported():
    conn, _ = _conn(fetchall=[(_USER, "Male", [_SELFIE, "other-hash/ProfileImages/x.jpg"])])
    lambda_client = MagicMock()
    legacy = _legacy()

    counts = script.run_import(conn, lambda_client, legacy, apply=True, **_ARGS)

    assert counts["keys"] == 0
    legacy.start_import.assert_not_called()
    lambda_client.invoke.assert_not_called()


def test_given_unknown_sex_then_user_skipped():
    conn, _ = _conn(fetchall=[(_USER, None, [_KEY_1])])

    counts = script.run_import(conn, MagicMock(), _legacy(), apply=True, **_ARGS)

    assert counts["skipped"] == 1 and counts["keys"] == 0


def test_given_invoke_failure_then_unstarted_rows_removed_and_user_counted_failed():
    real = script._load_legacy_import()
    jobs = [real.ImportJob("p1", _KEY_1, True), real.ImportJob("p2", _KEY_2, False)]
    conn, _ = _conn(fetchall=[(_USER, "Male", [_KEY_1, _KEY_2])])
    lambda_client = MagicMock()
    lambda_client.invoke.side_effect = [None, RuntimeError("boom")]
    legacy = _legacy(jobs)

    counts = script.run_import(conn, lambda_client, legacy, apply=True, **_ARGS)

    assert counts["failed"] == 1
    legacy.remove_rows.assert_called_once()
    assert legacy.remove_rows.call_args.args[1:] == (_USER, ["p2"])


def test_given_photo_limit_then_user_counted_failed_and_run_continues():
    real = script._load_legacy_import()
    conn, _ = _conn(fetchall=[(_USER, "Male", [_KEY_1]), ("u2", "Male", [])])
    legacy = _legacy()
    legacy.start_import.side_effect = real.PhotoLimitReached()

    counts = script.run_import(conn, MagicMock(), legacy, apply=True, **_ARGS)

    assert counts["failed"] == 1 and counts["users"] == 2
    conn.rollback.assert_called()


def _s3_with_versions():
    s3 = MagicMock()
    paginator = MagicMock()
    paginator.paginate.return_value = [
        {
            "Versions": [
                {"Key": _KEY_1, "VersionId": "v1"},
                {"Key": _KEY_1 + ".bak", "VersionId": "other"},  # prefix match, not this key
            ],
            "DeleteMarkers": [{"Key": _KEY_1, "VersionId": "dm1"}],
        }
    ]
    s3.get_paginator.return_value = paginator
    s3.delete_objects.return_value = {}
    return s3


def test_given_purge_dry_run_then_versions_counted_and_nothing_deleted():
    conn, _ = _conn(fetchall=[(_USER, "Male", _KEY_1)])
    s3 = _s3_with_versions()

    counts = script.run_purge(conn, s3, male_bucket="male-b", female_bucket="female-b", apply=False)

    assert counts == {"keys": 1, "versions": 2, "skipped": 0, "failed": 0}
    s3.delete_objects.assert_not_called()


def test_given_purge_apply_then_every_version_and_marker_of_exactly_that_key_deleted():
    conn, _ = _conn(fetchall=[(_USER, "Male", _KEY_1)])
    s3 = _s3_with_versions()

    counts = script.run_purge(conn, s3, male_bucket="male-b", female_bucket="female-b", apply=True)

    assert counts["failed"] == 0
    kwargs = s3.delete_objects.call_args.kwargs
    assert kwargs["Bucket"] == "male-b"
    assert kwargs["Delete"]["Objects"] == [
        {"Key": _KEY_1, "VersionId": "v1"},
        {"Key": _KEY_1, "VersionId": "dm1"},
    ]


def test_given_purge_query_then_only_ready_rows_are_selected():
    assert "p.status = 'ready'" in script._SELECT_READY_LEGACY_KEYS_SQL
    assert "Selfie" not in script._SELECT_READY_LEGACY_KEYS_SQL


def test_given_import_query_then_only_users_without_photo_rows():
    assert "NOT EXISTS (SELECT 1 FROM user_photos" in script._SELECT_CANDIDATES_SQL


def test_given_import_step_without_function_then_argument_error():
    with pytest.raises(SystemExit):
        script.main(
            ["x", "--step", "import", "--db-secret", "a", "--male-bucket", "m", "--female-bucket", "f"]
        )
