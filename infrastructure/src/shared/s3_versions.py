"""Remove every version of S3 objects in a versioned bucket.

On a versioned bucket a plain delete only adds a delete marker; the old content
stays readable to anyone who can ask for its version id. Account deletion and
the orphan sweep must leave nothing behind, so they delete each version and
delete marker by id. Used by the delete_user_files and orphan_photo_sweep
Lambdas and by the identity-document replace in the uploads Lambda.
"""

from __future__ import annotations

from collections.abc import Iterator

_DELETE_BATCH_SIZE = 1000


def iter_versions(s3, bucket: str, prefix: str = "") -> Iterator[dict]:
    """Every version and delete marker under `prefix`, with Key, VersionId and LastModified."""
    markers: dict = {}
    while True:
        page = s3.list_object_versions(Bucket=bucket, Prefix=prefix, **markers)
        yield from (*page.get("Versions", []), *page.get("DeleteMarkers", []))
        if not page.get("IsTruncated"):
            return
        markers = {
            "KeyMarker": page["NextKeyMarker"],
            "VersionIdMarker": page["NextVersionIdMarker"],
        }


def delete_versions(s3, bucket: str, versions: list[dict]) -> None:
    """Delete the given versions (dicts with Key and VersionId). Raises if S3 refuses any."""
    for start in range(0, len(versions), _DELETE_BATCH_SIZE):
        batch = [
            {"Key": entry["Key"], "VersionId": entry["VersionId"]}
            for entry in versions[start : start + _DELETE_BATCH_SIZE]
        ]
        response = s3.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
        if response.get("Errors"):
            raise RuntimeError(f"S3 version delete failed for {len(response['Errors'])} version(s) in {bucket}")


def purge_prefix(s3, bucket: str, prefix: str) -> int:
    """Delete every version under a folder prefix (must end in "/"). Returns the number removed."""
    if not prefix.endswith("/"):
        raise ValueError(f"purge_prefix needs a folder prefix ending in '/', got {prefix!r}")
    versions = list(iter_versions(s3, bucket, prefix))
    delete_versions(s3, bucket, versions)
    return len(versions)


def purge_key(s3, bucket: str, key: str) -> int:
    """Delete every version of exactly `key`, not of other keys that merely start with it."""
    versions = [entry for entry in iter_versions(s3, bucket, key) if entry["Key"] == key]
    delete_versions(s3, bucket, versions)
    return len(versions)
