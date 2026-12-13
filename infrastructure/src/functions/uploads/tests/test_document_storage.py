"""Unit tests for the identity-document S3 helpers (story 16.F3.2). No database needed."""

import identity_documents as documents
import pytest

from .fakes import FakeVersionedS3

BUCKET = "docs"


def test_given_key_with_versions_and_a_delete_marker_when_deleting_all_versions_then_nothing_remains():
    s3 = FakeVersionedS3()
    for body in (b"one", b"two", b"three"):
        s3.upload(BUCKET, "h/Document/a.pdf", body)
    s3.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": "h/Document/a.pdf"}]})

    documents.delete_all_versions(s3, BUCKET, "h/Document/a.pdf")

    assert s3.stored_versions(BUCKET, "h/Document/a.pdf") == []


def test_given_more_versions_than_one_page_when_deleting_all_versions_then_every_page_is_followed():
    s3 = FakeVersionedS3(page_size=2)
    for index in range(5):
        s3.upload(BUCKET, "h/Document/a.pdf", bytes([index]))

    documents.delete_all_versions(s3, BUCKET, "h/Document/a.pdf")

    assert s3.stored_versions(BUCKET, "h/Document/a.pdf") == []


def test_given_a_key_that_is_a_prefix_of_another_when_deleting_then_the_other_key_survives():
    s3 = FakeVersionedS3()
    s3.upload(BUCKET, "h/Document/a.pdf", b"target")
    s3.upload(BUCKET, "h/Document/a.pdf.bak", b"neighbour")

    documents.delete_all_versions(s3, BUCKET, "h/Document/a.pdf")

    assert s3.live_keys(BUCKET) == ["h/Document/a.pdf.bak"]


def test_given_missing_key_when_deleting_all_versions_then_it_is_a_no_op():
    documents.delete_all_versions(FakeVersionedS3(), BUCKET, "h/Document/none.pdf")


@pytest.mark.parametrize(
    ("content_type", "first_bytes", "expected"),
    [
        ("application/pdf", b"%PDF-1.4", True),
        ("application/pdf", b"MZ\x90\x00\x03", False),
        ("application/pdf", b"\xff\xd8\xff\xe0\x00", False),
        ("image/jpeg", b"\xff\xd8\xff\xe0\x00", True),
        ("image/jpeg", b"%PDF-1.4", False),
        ("image/jpeg", b"", False),
    ],
)
def test_given_first_bytes_when_matching_declared_type_then_only_real_signatures_pass(
    content_type, first_bytes, expected
):
    assert documents.matches_declared_type(content_type, first_bytes) is expected
