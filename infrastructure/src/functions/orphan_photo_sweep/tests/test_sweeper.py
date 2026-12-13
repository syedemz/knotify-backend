"""Tests for the orphan photo sweep logic (story 16.F7.1) against the versioned S3 fake."""

from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sweeper

_FAKES = os.path.join(os.path.dirname(__file__), "..", "..", "uploads", "tests", "fakes.py")
_spec = importlib.util.spec_from_file_location("versioned_s3_fakes", _FAKES)
_fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fakes)

BUCKET = "male"
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=3)
FRESH = NOW - timedelta(hours=2)
HASH = "a" * 64
OTHER_HASH = "b" * 64


def _photo_id() -> str:
    return str(uuid.uuid4())


def _put_photo(s3, hashed: str, photo_id: str, when: datetime, *, versions: int = 2) -> list[str]:
    keys = [
        f"{hashed}/ProfileImages/{photo_id}/original.webp",
        f"{hashed}/ProfileImages/{photo_id}/thumb.webp",
        f"{hashed}/MainProfilePic/{photo_id}/original.webp",
        f"Incoming/{hashed}/{photo_id}.jpg",
    ]
    for key in keys:
        for _ in range(versions):
            s3.upload(BUCKET, key, b"x", modified=when)
    return keys


def _run(s3, rows: set[str], *, dry_run: bool, max_orphans: int = 500):
    logs: list[tuple[str, dict]] = []
    asked: list[list[str]] = []

    def lookup(ids: list[str]) -> set[str]:
        asked.append(ids)
        return rows & set(ids)

    result = sweeper.sweep_bucket(
        s3, BUCKET, lookup, NOW, dry_run=dry_run, max_orphans=max_orphans, log=lambda m, f: logs.append((m, f))
    )
    return result, logs, asked


def test_given_old_photo_without_row_when_applied_then_every_version_in_all_its_folders_is_deleted():
    s3 = _fakes.FakeVersionedS3()
    orphan = _photo_id()
    _put_photo(s3, HASH, orphan, OLD)

    result, _, _ = _run(s3, rows=set(), dry_run=False)

    assert s3.all_keys_with_any_version(BUCKET) == []
    assert (result.orphan_folders, result.deleted_versions) == (3, 8)


def test_given_old_photo_with_a_row_when_applied_then_it_is_kept():
    s3 = _fakes.FakeVersionedS3()
    kept = _photo_id()
    keys = _put_photo(s3, HASH, kept, OLD)

    result, _, _ = _run(s3, rows={kept}, dry_run=False)

    assert sorted(s3.all_keys_with_any_version(BUCKET)) == sorted(keys)
    assert result.orphan_folders == 0


def test_given_photo_without_row_younger_than_a_day_when_applied_then_it_is_kept_and_the_db_is_not_asked():
    s3 = _fakes.FakeVersionedS3()
    fresh = _photo_id()
    keys = _put_photo(s3, HASH, fresh, FRESH)

    result, _, asked = _run(s3, rows=set(), dry_run=False)

    assert sorted(s3.all_keys_with_any_version(BUCKET)) == sorted(keys)
    assert result.folders_too_new == 3
    assert asked == []


def test_given_one_new_version_in_an_old_folder_when_applied_then_the_whole_folder_is_kept():
    s3 = _fakes.FakeVersionedS3()
    photo = _photo_id()
    s3.upload(BUCKET, f"{HASH}/ProfileImages/{photo}/original.webp", b"x", modified=OLD)
    s3.upload(BUCKET, f"{HASH}/ProfileImages/{photo}/original.webp", b"y", modified=FRESH)

    result, _, _ = _run(s3, rows=set(), dry_run=False)

    assert len(s3.all_keys_with_any_version(BUCKET)) == 1
    assert result.orphan_folders == 0


def test_given_dry_run_when_orphans_exist_then_counts_are_logged_and_nothing_is_deleted():
    s3 = _fakes.FakeVersionedS3()
    _put_photo(s3, HASH, _photo_id(), OLD)
    before = len(s3.all_keys_with_any_version(BUCKET))

    result, logs, _ = _run(s3, rows=set(), dry_run=True)

    assert len(s3.all_keys_with_any_version(BUCKET)) == before
    assert (result.dry_run, result.orphan_folders, result.orphan_versions, result.deleted_versions) == (True, 3, 8, 0)
    assert logs[0][0] == "orphan_photo_sweep_counts"
    assert logs[0][1]["orphan_folders"] == 3


def test_given_apply_when_counts_are_logged_then_they_are_logged_before_any_delete():
    s3 = _fakes.FakeVersionedS3()
    _put_photo(s3, HASH, _photo_id(), OLD)
    order: list[str] = []
    real_delete = s3.delete_objects
    s3.delete_objects = lambda **kw: (order.append("delete"), real_delete(**kw))[1]

    sweeper.sweep_bucket(s3, BUCKET, lambda ids: set(), NOW, dry_run=False, max_orphans=500, log=lambda m, f: order.append("log"))

    assert order[0] == "log" and "delete" in order


@pytest.mark.parametrize(
    "key",
    [
        f"{HASH}/Selfie/legacy.jpg",
        f"{HASH}/ProfileImages/legacy-photo.jpg",
        f"{HASH}/ProfileImages/not-a-uuid/original.webp",
        f"{HASH}/Document/{_photo_id()}.pdf",
        f"Incoming/{HASH}/{_photo_id()}.png",
        f"short/ProfileImages/{_photo_id()}/original.webp",
        f"{HASH}/ProfileImages/{_photo_id()}/nested/deeper.webp",
        "README.txt",
    ],
)
def test_given_key_outside_the_known_layout_when_applied_then_it_is_never_touched(key):
    s3 = _fakes.FakeVersionedS3()
    s3.upload(BUCKET, key, b"x", modified=OLD)

    result, _, asked = _run(s3, rows=set(), dry_run=False)

    assert s3.all_keys_with_any_version(BUCKET) == [key]
    assert (result.folders_seen, asked) == (0, [])


def test_given_more_orphans_than_the_limit_when_applied_then_it_raises_and_deletes_nothing():
    s3 = _fakes.FakeVersionedS3()
    for _ in range(4):
        _put_photo(s3, HASH, _photo_id(), OLD, versions=1)
    before = s3.all_keys_with_any_version(BUCKET)

    with pytest.raises(sweeper.TooManyOrphans):
        _run(s3, rows=set(), dry_run=False, max_orphans=5)

    assert s3.all_keys_with_any_version(BUCKET) == before


def test_given_more_orphans_than_the_limit_when_dry_run_then_it_only_reports():
    s3 = _fakes.FakeVersionedS3()
    for _ in range(4):
        _put_photo(s3, HASH, _photo_id(), OLD, versions=1)

    result, _, _ = _run(s3, rows=set(), dry_run=True, max_orphans=5)

    assert result.orphan_folders == 12


def test_given_orphan_with_delete_marker_when_applied_then_marker_and_old_versions_are_gone():
    s3 = _fakes.FakeVersionedS3()
    photo = _photo_id()
    key = f"{HASH}/ProfileImages/{photo}/original.webp"
    s3.upload(BUCKET, key, b"x", modified=OLD)
    s3.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": key}]})
    for version in s3._versions[(BUCKET, key)]:
        version["modified"] = OLD

    _run(s3, rows=set(), dry_run=False)

    assert s3.all_keys_with_any_version(BUCKET) == []


def test_given_two_users_when_one_photo_is_orphaned_then_only_that_photo_goes():
    s3 = _fakes.FakeVersionedS3()
    orphan, kept = _photo_id(), _photo_id()
    _put_photo(s3, HASH, orphan, OLD)
    kept_keys = _put_photo(s3, OTHER_HASH, kept, OLD)

    _run(s3, rows={kept}, dry_run=False)

    assert sorted(s3.all_keys_with_any_version(BUCKET)) == sorted(kept_keys)


def test_given_more_candidate_ids_than_a_lookup_chunk_when_swept_then_the_db_is_asked_in_chunks():
    s3 = _fakes.FakeVersionedS3()
    ids = [_photo_id() for _ in range(sweeper._LOOKUP_CHUNK + 5)]
    for photo in ids:
        s3.upload(BUCKET, f"Incoming/{HASH}/{photo}.jpg", b"x", modified=OLD)

    result, _, asked = _run(s3, rows=set(ids[:3]), dry_run=True)

    assert [len(chunk) for chunk in asked] == [sweeper._LOOKUP_CHUNK, 5]
    assert result.orphan_folders == len(ids) - 3
