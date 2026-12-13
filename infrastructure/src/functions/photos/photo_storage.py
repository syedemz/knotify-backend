"""S3 side of the photo gallery: key layout and object operations.

Key layout (``<h>`` = sha256(user_id), one bucket per sex):

    Incoming/<h>/<photo_id>.jpg                    raw upload, deleted after processing
    <h>/ProfileImages/<photo_id>/<variant>.webp    five files per photo
    <h>/MainProfilePic/<photo_id>/<variant>.webp   the same five files, main photo only

Every object this module writes is WebP with a long cache header. The only
non-WebP object a photo ever has is the `Incoming/` original, which is deleted
as soon as processing ends (and expires after one day if that delete is missed).
"""

from __future__ import annotations

import hashlib

from botocore.exceptions import ClientError
from knotify_image.photo_variants import VARIANT_SPECS

VARIANT_NAMES: tuple[str, ...] = tuple(spec.name for spec in VARIANT_SPECS)

WEBP_CONTENT_TYPE = "image/webp"
CACHE_CONTROL = "public, max-age=31536000, immutable"
SERVER_SIDE_ENCRYPTION = "AES256"

_DELETE_BATCH_SIZE = 1000


class UploadMissing(Exception):
    """The client reported the upload complete but no original is in S3."""


def user_hash(user_id: str) -> str:
    return hashlib.sha256(user_id.encode()).hexdigest()


def incoming_key(hashed_user: str, photo_id: str) -> str:
    return f"Incoming/{hashed_user}/{photo_id}.jpg"


def photo_prefix(hashed_user: str, photo_id: str) -> str:
    return f"{hashed_user}/ProfileImages/{photo_id}/"


def main_prefix(hashed_user: str, photo_id: str) -> str:
    return f"{hashed_user}/MainProfilePic/{photo_id}/"


def variant_key(prefix: str, variant_name: str) -> str:
    return f"{prefix}{variant_name}.webp"


def read_incoming(s3, bucket: str, key: str) -> bytes:
    try:
        return s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except ClientError as error:
        if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            raise UploadMissing(key) from error
        raise


def write_variants(
    s3, bucket: str, hashed_user: str, photo_id: str, variants: dict[str, bytes]
) -> None:
    prefix = photo_prefix(hashed_user, photo_id)
    for name, body in variants.items():
        s3.put_object(
            Bucket=bucket,
            Key=variant_key(prefix, name),
            Body=body,
            ContentType=WEBP_CONTENT_TYPE,
            CacheControl=CACHE_CONTROL,
            ServerSideEncryption=SERVER_SIDE_ENCRYPTION,
        )


def copy_to_main(s3, bucket: str, hashed_user: str, photo_id: str) -> None:
    source_prefix = photo_prefix(hashed_user, photo_id)
    target_prefix = main_prefix(hashed_user, photo_id)
    for name in VARIANT_NAMES:
        s3.copy_object(
            Bucket=bucket,
            Key=variant_key(target_prefix, name),
            CopySource={"Bucket": bucket, "Key": variant_key(source_prefix, name)},
            MetadataDirective="REPLACE",
            ContentType=WEBP_CONTENT_TYPE,
            CacheControl=CACHE_CONTROL,
            ServerSideEncryption=SERVER_SIDE_ENCRYPTION,
        )


def delete_keys(s3, bucket: str, keys: list[str]) -> None:
    """Delete keys in batches; a key that does not exist is not an error."""
    for start in range(0, len(keys), _DELETE_BATCH_SIZE):
        batch = keys[start : start + _DELETE_BATCH_SIZE]
        response = s3.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
        )
        if response.get("Errors"):
            raise RuntimeError(f"S3 delete failed for {response['Errors']}")


def delete_main_folder(s3, bucket: str, hashed_user: str, photo_id: str) -> None:
    prefix = main_prefix(hashed_user, photo_id)
    delete_keys(s3, bucket, [variant_key(prefix, name) for name in VARIANT_NAMES])


def delete_photo_objects(s3, bucket: str, hashed_user: str, photo_id: str) -> None:
    """Remove everything one photo can have: original, five files, main copy."""
    keys = [incoming_key(hashed_user, photo_id)]
    for prefix in (photo_prefix(hashed_user, photo_id), main_prefix(hashed_user, photo_id)):
        keys.extend(variant_key(prefix, name) for name in VARIANT_NAMES)
    delete_keys(s3, bucket, keys)
