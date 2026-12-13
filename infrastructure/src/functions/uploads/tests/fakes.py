"""In-memory stand-in for a versioned S3 bucket (the identity-document bucket).

Only AWS is faked. The database in the document tests is always a real Postgres.
"""

from __future__ import annotations

import io
import itertools
from datetime import datetime, timezone

from botocore.exceptions import ClientError


def _not_found(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, operation)


class FakeVersionedS3:
    """Every key keeps a list of versions; a delete without VersionId adds a marker."""

    def __init__(self, page_size: int = 1000) -> None:
        self._versions: dict[tuple[str, str], list[dict]] = {}
        self._ids = itertools.count(1)
        self.page_size = page_size
        self.last_post: dict = {}

    # -- test helpers -------------------------------------------------------

    def upload(self, bucket: str, key: str, body: bytes, modified: datetime | None = None) -> None:
        self._put(bucket, key, body, None, modified)

    def live_keys(self, bucket: str) -> list[str]:
        return sorted(k for (b, k), versions in self._versions.items()
                      if b == bucket and versions and not versions[-1]["marker"])

    def stored_versions(self, bucket: str, key: str) -> list[dict]:
        """Every version and delete marker still readable or recoverable for a key."""
        return list(self._versions.get((bucket, key), []))

    def all_keys_with_any_version(self, bucket: str) -> list[str]:
        return sorted(k for (b, k), versions in self._versions.items() if b == bucket and versions)

    # -- S3 API -------------------------------------------------------------

    def _put(self, bucket, key, body, content_type, modified=None) -> None:
        self._versions.setdefault((bucket, key), []).append(
            {
                "id": f"v{next(self._ids)}",
                "marker": False,
                "body": body,
                "content_type": content_type,
                "modified": modified or datetime.now(timezone.utc),
            }
        )

    def _current(self, bucket, key, operation):
        versions = self._versions.get((bucket, key))
        if not versions or versions[-1]["marker"]:
            raise _not_found(operation)
        return versions[-1]

    def head_object(self, *, Bucket, Key):
        return {"ContentLength": len(self._current(Bucket, Key, "HeadObject")["body"])}

    def get_object(self, *, Bucket, Key, Range=None):
        body = self._current(Bucket, Key, "GetObject")["body"]
        if Range:
            start, end = Range.removeprefix("bytes=").split("-")
            body = body[int(start) : int(end) + 1]
        return {"Body": io.BytesIO(body)}

    def copy_object(self, *, Bucket, Key, CopySource, ContentType=None, **_):
        source = self._current(CopySource["Bucket"], CopySource["Key"], "CopyObject")
        self._put(Bucket, Key, source["body"], ContentType)

    def list_object_versions(self, *, Bucket, Prefix="", KeyMarker=None, VersionIdMarker=None):
        entries = [
            (key, version)
            for (bucket, key), versions in sorted(self._versions.items())
            if bucket == Bucket and key.startswith(Prefix)
            for version in versions
        ]
        start = 0
        if VersionIdMarker:
            start = next(i for i, (k, v) in enumerate(entries) if v["id"] == VersionIdMarker) + 1
        page = entries[start : start + self.page_size]
        truncated = start + self.page_size < len(entries)
        result = {
            "Versions": [
                {"Key": k, "VersionId": v["id"], "LastModified": v["modified"]}
                for k, v in page
                if not v["marker"]
            ],
            "DeleteMarkers": [
                {"Key": k, "VersionId": v["id"], "LastModified": v["modified"]}
                for k, v in page
                if v["marker"]
            ],
            "IsTruncated": truncated,
        }
        if truncated:
            result["NextKeyMarker"], result["NextVersionIdMarker"] = page[-1][0], page[-1][1]["id"]
        return result

    def delete_objects(self, *, Bucket, Delete, **_):
        for item in Delete["Objects"]:
            versions = self._versions.get((Bucket, item["Key"]), [])
            if "VersionId" in item:
                versions[:] = [v for v in versions if v["id"] != item["VersionId"]]
            else:
                versions.append(
                    {
                        "id": f"v{next(self._ids)}",
                        "marker": True,
                        "body": b"",
                        "content_type": None,
                        "modified": datetime.now(timezone.utc),
                    }
                )
        return {}

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn, HttpMethod):
        return f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}?signed=1"

    def generate_presigned_post(self, *, Bucket, Key, Fields, Conditions, ExpiresIn):
        self.last_post = {"Bucket": Bucket, "Key": Key, "Fields": Fields,
                          "Conditions": Conditions, "ExpiresIn": ExpiresIn}
        return {"url": f"https://{Bucket}.s3.amazonaws.com/", "fields": {**Fields, "key": Key}}
