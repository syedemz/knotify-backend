"""delete_user_files Lambda: removes a deleted user's files from S3 (story 16.F7.1).

Step of the account-deletion state machine, in both the soft and the hard
branch. For the three buckets that can hold a user's files (male photos, female
photos, identity documents) it deletes EVERY version and delete marker under the
user's two known folders:

    <h>/            variants, main copy, legacy images, selfie, document
    Incoming/<h>/   raw uploads not yet processed

`<h>` = sha256(user_id) hex. The user's sex is not looked up: a folder that does
not exist in a bucket simply lists as empty, so the step never needs a database
and never asks Cognito. Running it twice, or for a user with no files, succeeds
and deletes nothing.

Deleting versions by id needs s3:ListBucketVersions and s3:DeleteObjectVersion
only. The document bucket's policy denies GetObject/PutObject to everyone but
the uploads role and does not need to be loosened for this.

Environment variables:
    MALE_BUCKET_NAME, FEMALE_BUCKET_NAME, DOCUMENT_BUCKET_NAME
    LOG_LEVEL  (default INFO)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any

import s3_versions

logger = logging.getLogger(__name__)
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def _s3_client():
    import boto3  # deferred: not installed in the unit-test environment

    return boto3.client("s3")


def _bucket_names() -> list[str]:
    return [
        os.environ["MALE_BUCKET_NAME"],
        os.environ["FEMALE_BUCKET_NAME"],
        os.environ["DOCUMENT_BUCKET_NAME"],
    ]


def user_prefixes(user_id: str) -> list[str]:
    hashed = hashlib.sha256(user_id.encode()).hexdigest()
    return [f"{hashed}/", f"Incoming/{hashed}/"]


def handler(event: dict, context: Any) -> dict:
    """Input: {"user_id": ...}. Returns {"user_id": ..., "versions_deleted": <count>}."""
    user_id: str = event["user_id"]
    s3 = _s3_client()

    versions_deleted = 0
    for bucket in _bucket_names():
        for prefix in user_prefixes(user_id):
            versions_deleted += s3_versions.purge_prefix(s3, bucket, prefix)

    logger.info(json.dumps({"event": "delete_user_files_complete", "user_id": user_id, "versions_deleted": versions_deleted}))
    return {"user_id": user_id, "versions_deleted": versions_deleted}
