"""Identity documents (story 16.F3.2): SQL, S3 layout and the upload flow.

Key layout in the document bucket (``<h>`` = sha256(user_id), same as photos):

    Incoming/<h>/<document_id>.<pdf|jpg>    upload target, expires after 1 day
    <h>/Document/<document_id>.<pdf|jpg>    final key, set when the upload is verified

Nothing here returns or logs an object key. The only URL that ever leaves the
service is the presigned POST target of a new upload.

The bucket is versioned, so a plain delete would leave a readable noncurrent
version. `delete_all_versions` removes every version and delete marker of a key
instead; the 1-day noncurrent expiry stays only as a safety net.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass

from botocore.exceptions import ClientError

MIN_BYTES = 1024
MAX_BYTES = 10 * 1024 * 1024
PRESIGN_EXPIRES_IN = 300

# content type -> (key extension, required first bytes)
DOCUMENT_TYPES: dict[str, tuple[str, bytes]] = {
    "application/pdf": ("pdf", b"%PDF-"),
    "image/jpeg": ("jpg", b"\xff\xd8\xff"),
}
_SIGNATURE_LENGTH = max(len(signature) for _, signature in DOCUMENT_TYPES.values())
_DELETE_BATCH_SIZE = 1000


class DocumentError(Exception):
    """A request-level failure; the handler turns it into an HTTP answer."""

    def __init__(self, status_code: int, error: str) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error


@dataclass(frozen=True)
class DocumentRow:
    document_id: str
    content_type: str
    size_bytes: int
    status: str


def user_hash(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


def incoming_key(hashed_user: str, document_id: str, extension: str) -> str:
    return f"Incoming/{hashed_user}/{document_id}.{extension}"


def final_key(hashed_user: str, document_id: str, extension: str) -> str:
    return f"{hashed_user}/Document/{document_id}.{extension}"


def matches_declared_type(content_type: str, first_bytes: bytes) -> bool:
    return first_bytes.startswith(DOCUMENT_TYPES[content_type][1])


# ---------------------------------------------------------------------------
# SQL (cursor already inside a transaction that holds the users row lock)
# ---------------------------------------------------------------------------


def lock_user(cur, user_id: str) -> bool:
    cur.execute(
        "SELECT 1 FROM users WHERE user_id = %s::uuid AND deleted_at IS NULL FOR UPDATE",
        (user_id,),
    )
    return cur.fetchone() is not None


def replace_pending(cur, user_id: str, document_id: str, key: str, content_type: str, size: int) -> None:
    """Drop the user's unfinished uploads and record the new one."""
    cur.execute(
        "DELETE FROM identity_documents WHERE user_id = %s::uuid AND status = 'pending'",
        (user_id,),
    )
    cur.execute(
        "INSERT INTO identity_documents (document_id, user_id, s3_key, content_type, size_bytes) "
        "VALUES (%s::uuid, %s::uuid, %s, %s, %s)",
        (document_id, user_id, key, content_type, size),
    )


def get_document(cur, user_id: str, document_id: str) -> DocumentRow | None:
    cur.execute(
        "SELECT document_id::text, content_type, size_bytes, status FROM identity_documents "
        "WHERE user_id = %s::uuid AND document_id = %s::uuid",
        (user_id, document_id),
    )
    row = cur.fetchone()
    return DocumentRow(*row) if row else None


def mark_uploaded(cur, user_id: str, document_id: str) -> None:
    cur.execute(
        "UPDATE identity_documents SET status = 'uploaded', uploaded_at = now() "
        "WHERE user_id = %s::uuid AND document_id = %s::uuid",
        (user_id, document_id),
    )


def delete_row(cur, user_id: str, document_id: str) -> None:
    cur.execute(
        "DELETE FROM identity_documents WHERE user_id = %s::uuid AND document_id = %s::uuid",
        (user_id, document_id),
    )


def delete_earlier_rows(cur, user_id: str, keep_document_id: str) -> list[str]:
    """Remove every other document row of the user; return their final keys."""
    cur.execute(
        "DELETE FROM identity_documents WHERE user_id = %s::uuid AND document_id <> %s::uuid "
        "AND status = 'uploaded' RETURNING s3_key",
        (user_id, keep_document_id),
    )
    return [row[0] for row in cur.fetchall()]


def overall_status(cur, user_id: str) -> str:
    cur.execute(
        "SELECT COALESCE(bool_or(status = 'uploaded'), false) FROM identity_documents "
        "WHERE user_id = %s::uuid",
        (user_id,),
    )
    if cur.fetchone()[0]:
        return "uploaded"
    cur.execute("SELECT EXISTS (SELECT 1 FROM identity_documents WHERE user_id = %s::uuid)", (user_id,))
    return "pending" if cur.fetchone()[0] else "none"


def has_uploaded(cur, user_id: str) -> bool:
    cur.execute(
        "SELECT EXISTS (SELECT 1 FROM identity_documents "
        "WHERE user_id = %s::uuid AND status = 'uploaded')",
        (user_id,),
    )
    return cur.fetchone()[0]


# ---------------------------------------------------------------------------
# S3
# ---------------------------------------------------------------------------


def delete_all_versions(s3, bucket: str, key: str) -> None:
    """Remove every version and delete marker of one key, leaving nothing readable."""
    targets: list[dict] = []
    markers: dict = {}
    while True:
        page = s3.list_object_versions(Bucket=bucket, Prefix=key, **markers)
        for entry in (*page.get("Versions", []), *page.get("DeleteMarkers", [])):
            if entry["Key"] == key:
                targets.append({"Key": key, "VersionId": entry["VersionId"]})
        if not page.get("IsTruncated"):
            break
        markers = {
            "KeyMarker": page["NextKeyMarker"],
            "VersionIdMarker": page["NextVersionIdMarker"],
        }
    for start in range(0, len(targets), _DELETE_BATCH_SIZE):
        response = s3.delete_objects(
            Bucket=bucket,
            Delete={"Objects": targets[start : start + _DELETE_BATCH_SIZE], "Quiet": True},
        )
        if response.get("Errors"):
            raise RuntimeError(f"identity document delete failed for {len(response['Errors'])} version(s)")


def _inspect_upload(s3, bucket: str, key: str) -> tuple[int, bytes] | None:
    """Return (size, first bytes) of the uploaded object, or None if it is missing."""
    try:
        size = s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
        first = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{_SIGNATURE_LENGTH - 1}")
        return size, first["Body"].read()
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404", "NotFound"):
            return None
        raise


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def create_upload(cur, s3, bucket: str, user_id: str, content_type: object, size_bytes: object) -> dict:
    if content_type not in DOCUMENT_TYPES:
        raise DocumentError(400, "unsupported_content_type")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or not MIN_BYTES <= size_bytes <= MAX_BYTES:
        raise DocumentError(400, "invalid_size")
    if not lock_user(cur, user_id):
        raise DocumentError(404, "user_not_found")

    extension = DOCUMENT_TYPES[content_type][0]
    document_id = str(uuid.uuid4())
    hashed_user = user_hash(user_id)
    replace_pending(
        cur, user_id, document_id, final_key(hashed_user, document_id, extension), content_type, size_bytes
    )
    post = s3.generate_presigned_post(
        Bucket=bucket,
        Key=incoming_key(hashed_user, document_id, extension),
        Fields={"Content-Type": content_type},
        Conditions=[
            ["content-length-range", MIN_BYTES, MAX_BYTES],
            {"Content-Type": content_type},
        ],
        ExpiresIn=PRESIGN_EXPIRES_IN,
    )
    return {
        "documentId": document_id,
        "upload": {"url": post["url"], "fields": post["fields"]},
        "minBytes": MIN_BYTES,
        "maxBytes": MAX_BYTES,
        "expiresAt": (datetime.now(tz=timezone.utc) + timedelta(seconds=PRESIGN_EXPIRES_IN)).isoformat(),
    }


@dataclass(frozen=True)
class CompleteResult:
    accepted: bool
    incoming_key: str


def complete_upload(cur, s3, bucket: str, user_id: str, document_id: str) -> CompleteResult | None:
    """Verify the upload and promote it. Returns None when it was already done.

    A rejected file (wrong size or first bytes) is deleted and its row removed;
    the caller commits that and answers 422.
    """
    if not lock_user(cur, user_id):
        raise DocumentError(404, "user_not_found")
    document = get_document(cur, user_id, document_id)
    if document is None:
        raise DocumentError(404, "not_found")
    if document.status == "uploaded":
        return None

    extension = DOCUMENT_TYPES[document.content_type][0]
    hashed_user = user_hash(user_id)
    source_key = incoming_key(hashed_user, document_id, extension)
    inspected = _inspect_upload(s3, bucket, source_key)
    if inspected is None:
        raise DocumentError(409, "upload_missing")

    size, first_bytes = inspected
    if size != document.size_bytes or not matches_declared_type(document.content_type, first_bytes):
        delete_all_versions(s3, bucket, source_key)
        delete_row(cur, user_id, document_id)
        return CompleteResult(accepted=False, incoming_key=source_key)

    target_key = final_key(hashed_user, document_id, extension)
    s3.copy_object(
        Bucket=bucket,
        Key=target_key,
        CopySource={"Bucket": bucket, "Key": source_key},
        MetadataDirective="REPLACE",
        ContentType=document.content_type,
    )
    mark_uploaded(cur, user_id, document_id)
    # Any failure below rolls the row back to pending, so the client can retry.
    for earlier_key in delete_earlier_rows(cur, user_id, document_id):
        delete_all_versions(s3, bucket, earlier_key)
    return CompleteResult(accepted=True, incoming_key=source_key)
