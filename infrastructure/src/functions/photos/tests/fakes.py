"""In-memory stand-ins for the AWS clients the photos handler talks to.

Only AWS is faked. The database in these tests is always a real Postgres.
"""

from __future__ import annotations

import json

from botocore.exceptions import ClientError


class FakeS3:
    """Just enough of the S3 client: objects keep body, content type and cache header."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict] = {}
        self.fail_copy_after: int | None = None
        self._copies = 0

    def put_object(self, *, Bucket, Key, Body, ContentType=None, CacheControl=None, **_):
        self.objects[(Bucket, Key)] = {
            "Body": Body, "ContentType": ContentType, "CacheControl": CacheControl,
        }

    def get_object(self, *, Bucket, Key):
        try:
            stored = self.objects[(Bucket, Key)]
        except KeyError:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": Key}}, "GetObject") from None
        return {"Body": _Body(stored["Body"])}

    def copy_object(self, *, Bucket, Key, CopySource, ContentType=None, CacheControl=None, **_):
        if self.fail_copy_after is not None and self._copies >= self.fail_copy_after:
            raise ClientError({"Error": {"Code": "InternalError", "Message": "boom"}}, "CopyObject")
        self._copies += 1
        source = self.objects[(CopySource["Bucket"], CopySource["Key"])]
        self.objects[(Bucket, Key)] = {
            "Body": source["Body"], "ContentType": ContentType, "CacheControl": CacheControl,
        }

    def delete_objects(self, *, Bucket, Delete, **_):
        for item in Delete["Objects"]:
            self.objects.pop((Bucket, item["Key"]), None)
        return {}

    def generate_presigned_post(self, *, Bucket, Key, Fields, Conditions, ExpiresIn):
        self.last_post = {"Bucket": Bucket, "Key": Key, "Fields": Fields,
                          "Conditions": Conditions, "ExpiresIn": ExpiresIn}
        return {"url": f"https://{Bucket}.s3.amazonaws.com/", "fields": {**Fields, "key": Key}}

    def keys(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for (b, k) in self.objects if b == bucket and k.startswith(prefix))

    def upload_original(self, bucket: str, key: str, body: bytes) -> None:
        self.objects[(bucket, key)] = {"Body": body, "ContentType": "image/jpeg", "CacheControl": None}


class _Body:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data


class FakeLambda:
    """Records asynchronous invocations instead of running them."""

    def __init__(self) -> None:
        self.invocations: list[dict] = []
        self.fail = False

    def invoke(self, *, FunctionName, InvocationType, Payload):
        if self.fail:
            raise ClientError({"Error": {"Code": "ServiceException", "Message": "boom"}}, "Invoke")
        assert InvocationType == "Event"
        self.invocations.append(json.loads(Payload))
