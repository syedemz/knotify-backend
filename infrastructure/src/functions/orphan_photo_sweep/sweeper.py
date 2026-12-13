"""Find and remove photo folders that no `user_photos` row refers to (story 16.F7.1).

Only folders of the known photo layout are ever considered:

    <h>/ProfileImages/<photo_id>/...      <h> = 64 hex characters
    <h>/MainProfilePic/<photo_id>/...     <photo_id> = a UUID
    Incoming/<h>/<photo_id>.jpg

Anything else in the bucket (legacy flat keys, `<h>/Selfie/`, documents) is left
alone. A folder is an orphan when its photo id has no `user_photos` row AND every
version in it, delete markers included, is older than the grace period. Deletion
removes every version of the folder, so nothing stays readable.

The module does no AWS or database setup: the caller passes the S3 client and a
function that says which photo ids still have a row.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import s3_versions

_HASH = r"[0-9a-f]{64}"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_FOLDER_KEY = re.compile(rf"^({_HASH})/(ProfileImages|MainProfilePic)/({_UUID})/[^/]+$")
_INCOMING_KEY = re.compile(rf"^Incoming/({_HASH})/({_UUID})\.jpg$")

GRACE_PERIOD = timedelta(days=1)
DEFAULT_MAX_ORPHANS = 500
_LOOKUP_CHUNK = 1000


class TooManyOrphans(Exception):
    """More orphan folders than the safety limit; nothing was deleted."""


@dataclass
class Folder:
    prefix: str  # "<h>/ProfileImages/<id>/" or the exact key "Incoming/<h>/<id>.jpg"
    photo_id: str
    is_single_key: bool
    versions: list[dict] = field(default_factory=list)

    def newest(self) -> datetime:
        return max(entry["LastModified"] for entry in self.versions)


@dataclass
class SweepResult:
    folders_seen: int = 0
    folders_too_new: int = 0
    orphan_folders: int = 0
    orphan_versions: int = 0
    deleted_versions: int = 0
    dry_run: bool = True


def classify(key: str) -> tuple[str, str, bool] | None:
    """(folder prefix or exact key, photo id, is single key) for a key of the known layout, else None."""
    folder = _FOLDER_KEY.match(key)
    if folder:
        hashed, kind, photo_id = folder.groups()
        return f"{hashed}/{kind}/{photo_id}/", photo_id, False
    incoming = _INCOMING_KEY.match(key)
    if incoming:
        return key, incoming.group(2), True
    return None


def scan_folders(s3, bucket: str) -> list[Folder]:
    folders: dict[str, Folder] = {}
    for entry in s3_versions.iter_versions(s3, bucket):
        found = classify(entry["Key"])
        if found is None:
            continue
        prefix, photo_id, is_single_key = found
        folder = folders.setdefault(prefix, Folder(prefix, photo_id, is_single_key))
        folder.versions.append(entry)
    return list(folders.values())


def _chunks(items: list[str]) -> Iterable[list[str]]:
    for start in range(0, len(items), _LOOKUP_CHUNK):
        yield items[start : start + _LOOKUP_CHUNK]


def find_orphans(
    folders: list[Folder],
    photo_ids_with_rows: Callable[[list[str]], set[str]],
    now: datetime,
) -> tuple[list[Folder], int]:
    """(orphan folders, number of folders skipped as too new). The DB is asked only about old folders."""
    old = [folder for folder in folders if now - folder.newest() >= GRACE_PERIOD]
    candidate_ids = sorted({folder.photo_id for folder in old})
    known: set[str] = set()
    for chunk in _chunks(candidate_ids):
        known |= photo_ids_with_rows(chunk)
    orphans = [folder for folder in old if folder.photo_id not in known]
    return orphans, len(folders) - len(old)


def sweep_bucket(
    s3,
    bucket: str,
    photo_ids_with_rows: Callable[[list[str]], set[str]],
    now: datetime,
    *,
    dry_run: bool,
    max_orphans: int,
    log: Callable[[str, dict], None],
) -> SweepResult:
    folders = scan_folders(s3, bucket)
    orphans, too_new = find_orphans(folders, photo_ids_with_rows, now)
    result = SweepResult(
        folders_seen=len(folders),
        folders_too_new=too_new,
        orphan_folders=len(orphans),
        orphan_versions=sum(len(folder.versions) for folder in orphans),
        dry_run=dry_run,
    )
    log("orphan_photo_sweep_counts", {"bucket": bucket, **vars(result)})

    if dry_run:
        return result
    if len(orphans) > max_orphans:
        raise TooManyOrphans(
            f"{len(orphans)} orphan folders in {bucket} exceed the limit of {max_orphans}; nothing deleted"
        )
    for folder in orphans:
        # Delete the versions listed during the scan: they belong to this folder
        # by construction, so a re-list cannot widen the delete.
        s3_versions.delete_versions(s3, bucket, folder.versions)
        result.deleted_versions += len(folder.versions)
    return result
