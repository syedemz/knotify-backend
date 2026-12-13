"""Tests for the shared versioned-delete helper, against the in-memory versioned S3 fake."""

from __future__ import annotations

import importlib.util
import os

import pytest
import s3_versions

_FAKES = os.path.join(os.path.dirname(__file__), "..", "..", "functions", "uploads", "tests", "fakes.py")
_spec = importlib.util.spec_from_file_location("versioned_s3_fakes", _FAKES)
_fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fakes)

BUCKET = "bucket"


def _s3_with_history(page_size: int = 1000):
    s3 = _fakes.FakeVersionedS3(page_size=page_size)
    s3.upload(BUCKET, "h/a.webp", b"1")
    s3.upload(BUCKET, "h/a.webp", b"2")
    s3.upload(BUCKET, "h/sub/b.webp", b"3")
    s3.upload(BUCKET, "other/c.webp", b"4")
    s3.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": "h/sub/b.webp"}]})
    return s3


def test_given_versions_and_markers_when_purge_prefix_then_nothing_remains_under_it():
    s3 = _s3_with_history()

    removed = s3_versions.purge_prefix(s3, BUCKET, "h/")

    assert removed == 4
    assert list(s3_versions.iter_versions(s3, BUCKET, "h/")) == []
    assert s3.all_keys_with_any_version(BUCKET) == ["other/c.webp"]


def test_given_empty_prefix_when_purge_prefix_then_zero_and_no_error():
    s3 = _s3_with_history()

    assert s3_versions.purge_prefix(s3, BUCKET, "nobody/") == 0
    assert s3.all_keys_with_any_version(BUCKET) == ["h/a.webp", "h/sub/b.webp", "other/c.webp"]


@pytest.mark.parametrize("prefix", ["", "h", "h/a"])
def test_given_prefix_without_trailing_slash_when_purge_prefix_then_refused_and_nothing_deleted(prefix):
    s3 = _s3_with_history()

    with pytest.raises(ValueError):
        s3_versions.purge_prefix(s3, BUCKET, prefix)

    assert len(s3.all_keys_with_any_version(BUCKET)) == 3


def test_given_more_versions_than_one_page_when_purge_prefix_then_all_pages_are_removed():
    s3 = _fakes.FakeVersionedS3(page_size=3)
    for index in range(10):
        s3.upload(BUCKET, "h/k.webp", str(index).encode())

    assert s3_versions.purge_prefix(s3, BUCKET, "h/") == 10
    assert s3.all_keys_with_any_version(BUCKET) == []


def test_given_key_that_prefixes_another_when_purge_key_then_only_the_exact_key_is_removed():
    s3 = _fakes.FakeVersionedS3()
    s3.upload(BUCKET, "doc.pdf", b"1")
    s3.upload(BUCKET, "doc.pdf", b"2")
    s3.upload(BUCKET, "doc.pdf.bak", b"3")

    assert s3_versions.purge_key(s3, BUCKET, "doc.pdf") == 2
    assert s3.all_keys_with_any_version(BUCKET) == ["doc.pdf.bak"]


def test_given_s3_reports_an_error_when_delete_versions_then_it_raises():
    class Refusing(_fakes.FakeVersionedS3):
        def delete_objects(self, **kwargs):
            return {"Errors": [{"Key": "h/a.webp", "Code": "AccessDenied"}]}

    s3 = Refusing()
    s3.upload(BUCKET, "h/a.webp", b"1")

    with pytest.raises(RuntimeError):
        s3_versions.purge_prefix(s3, BUCKET, "h/")
