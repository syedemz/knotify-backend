#!/usr/bin/env python3
"""
migrate_legacy_photos.py - one-off: run old JPEG profile uploads through the
phase 16 photo processor (story 16.F2.8).

Why this exists
---------------
Users created before phase 16 have `profile_image_keys` (flat JPEGs under
`<h>/ProfileImages/`) and no `user_photos` rows. The F2.4 legacy import turns
such keys into WebP variants + blur when a client PATCHes them again; this script
does the same for the existing test users without a client. It reuses
`functions/profile/legacy_photo_import.py` (key check, photo limit, row insert)
and invokes the deployed knotify-photos Lambda exactly as the profile Lambda does.

It needs the DEPLOYED processor, so it runs after the group A merge + apply.
Selfies (`<h>/Selfie/`) are never touched.

Steps (each is a dry run unless --apply is given)
-----
  --step import   For users with profile_image_keys and no user_photos rows:
                  insert one `processing` row per flat key and invoke
                  knotify-photos asynchronously (the processor writes the WebP
                  variants + blur and deletes the JPEG). Wait ~1 minute.
  --step purge    For every legacy key whose user_photos row is `ready`: delete
                  ALL versions and delete markers of that key (the processor's
                  delete leaves a noncurrent version behind on a versioned
                  bucket). A key whose row is not `ready` is never purged.

Usage
-----
    python migrate_legacy_photos.py --step import \
        --db-secret <SecretsManagerArn> --photos-function knotify-photos-dev \
        --male-bucket <name> --female-bucket <name> [--region eu-central-1] [--apply]
    python migrate_legacy_photos.py --step purge  (same connection args) [--apply]

DB_HOST / DB_NAME (and optional DB_PORT) come from the environment, as for
backfill_cognito_gender.py. Credentials must be the application role (bypasses
row level security, which this admin task needs).

Exit codes: 0 done, 1 argument/connection error, 2 at least one item failed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import sys
from typing import Iterable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("migrate_legacy_photos")

_LEGACY_MODULE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "functions", "profile", "legacy_photo_import.py"
)


def _load_legacy_import():
    if "legacy_photo_import_script" in sys.modules:
        return sys.modules["legacy_photo_import_script"]
    spec = importlib.util.spec_from_file_location("legacy_photo_import_script", _LEGACY_MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules["legacy_photo_import_script"] = module  # dataclasses needs this
    spec.loader.exec_module(module)
    return module


_SELECT_CANDIDATES_SQL = """
SELECT u.user_id::text, u.sex, u.profile_image_keys
FROM users u
WHERE u.deleted_at IS NULL
  AND cardinality(u.profile_image_keys) > 0
  AND NOT EXISTS (SELECT 1 FROM user_photos p WHERE p.user_id = u.user_id)
ORDER BY u.user_id
"""

_SELECT_READY_LEGACY_KEYS_SQL = """
SELECT u.user_id::text, u.sex, p.legacy_key
FROM user_photos p JOIN users u ON u.user_id = p.user_id
WHERE p.status = 'ready' AND p.legacy_key IS NOT NULL
ORDER BY p.user_id, p.created_at
"""


def bucket_for(sex: str | None, male_bucket: str, female_bucket: str) -> str | None:
    value = (sex or "").strip().lower()
    return {"male": male_bucket, "female": female_bucket}.get(value)


def import_user(
    conn,
    lambda_client,
    legacy,
    *,
    user_id: str,
    keys: list[str],
    bucket: str,
    photos_function: str,
    apply: bool,
) -> int:
    """Import one user's flat legacy keys. Returns the number of keys started."""
    flat = [key for key in keys if legacy.is_flat_photo_key(user_id, key)]
    if len(flat) != len(keys):
        logger.warning("skipping_non_flat_keys user_id=%s count=%d", user_id, len(keys) - len(flat))
    if not flat:
        return 0
    if not apply:
        logger.info("dry_run_import user_id=%s keys=%d", user_id, len(flat))
        return len(flat)

    with conn.cursor() as cur:
        jobs = legacy.start_import(cur, user_id, flat)
    conn.commit()
    started = 0
    try:
        for job in jobs:
            lambda_client.invoke(
                FunctionName=photos_function,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "action": "process_photo",
                        "user_id": user_id,
                        "photo_id": job.photo_id,
                        "bucket": bucket,
                        "source_key": job.source_key,
                        "prefer_main": job.prefer_main,
                    }
                ).encode(),
            )
            started += 1
    except Exception:
        # Same as the profile Lambda: rows that were not started are removed so a
        # re-run imports them.
        with conn.cursor() as cur:
            legacy.remove_rows(cur, user_id, [job.photo_id for job in jobs[started:]])
        conn.commit()
        raise
    logger.info("import_started user_id=%s keys=%d", user_id, started)
    return started


def run_import(conn, lambda_client, legacy, *, male_bucket, female_bucket, photos_function, apply) -> dict:
    with conn.cursor() as cur:
        cur.execute(_SELECT_CANDIDATES_SQL)
        candidates = cur.fetchall()
    counts = {"users": 0, "keys": 0, "skipped": 0, "failed": 0}
    for user_id, sex, keys in candidates:
        counts["users"] += 1
        bucket = bucket_for(sex, male_bucket, female_bucket)
        if not bucket:
            logger.warning("skipping_unknown_sex user_id=%s", user_id)
            counts["skipped"] += 1
            continue
        try:
            counts["keys"] += import_user(
                conn, lambda_client, legacy, user_id=user_id, keys=list(keys), bucket=bucket,
                photos_function=photos_function, apply=apply,
            )
        except legacy.PhotoLimitReached:
            conn.rollback()
            logger.warning("photo_limit_reached user_id=%s", user_id)
            counts["failed"] += 1
        except Exception as error:  # noqa: BLE001 - keep going, report at the end
            conn.rollback()
            logger.error("import_failed user_id=%s error=%s", user_id, error)
            counts["failed"] += 1
    return counts


def _all_versions(s3, bucket: str, key: str) -> list[dict]:
    """Every version and delete marker of exactly `key` (not of keys that merely start with it)."""
    found: list[dict] = []
    paginator = s3.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=key):
        for entry in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]:
            if entry["Key"] == key:
                found.append({"Key": key, "VersionId": entry["VersionId"]})
    return found


def run_purge(conn, s3, *, male_bucket, female_bucket, apply) -> dict:
    with conn.cursor() as cur:
        cur.execute(_SELECT_READY_LEGACY_KEYS_SQL)
        rows = cur.fetchall()
    counts = {"keys": 0, "versions": 0, "skipped": 0, "failed": 0}
    for user_id, sex, key in rows:
        bucket = bucket_for(sex, male_bucket, female_bucket)
        if not bucket:
            counts["skipped"] += 1
            continue
        counts["keys"] += 1
        try:
            versions = _all_versions(s3, bucket, key)
            counts["versions"] += len(versions)
            if not versions:
                continue
            if not apply:
                logger.info("dry_run_purge user_id=%s versions=%d", user_id, len(versions))
                continue
            response = s3.delete_objects(Bucket=bucket, Delete={"Objects": versions, "Quiet": True})
            if response.get("Errors"):
                raise RuntimeError(f"S3 delete failed for {len(response['Errors'])} versions")
            logger.info("purged user_id=%s versions=%d", user_id, len(versions))
        except Exception as error:  # noqa: BLE001
            logger.error("purge_failed user_id=%s error=%s", user_id, error)
            counts["failed"] += 1
    return counts


def _connect(secret: dict):
    import psycopg2

    return psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=secret["username"],
        password=secret["password"],
        connect_timeout=5,
    )


def main(argv: Iterable[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--step", required=True, choices=["import", "purge"])
    parser.add_argument("--db-secret", required=True, help="Secrets Manager ARN for Aurora creds")
    parser.add_argument("--photos-function", help="knotify-photos Lambda name (import step)")
    parser.add_argument("--male-bucket", required=True)
    parser.add_argument("--female-bucket", required=True)
    parser.add_argument("--region", default="eu-central-1")
    parser.add_argument("--apply", action="store_true", help="make changes; the default is a dry run")
    args = parser.parse_args(list(argv)[1:])
    if args.step == "import" and not args.photos_function:
        parser.error("--photos-function is required for --step import")

    import boto3

    logger.info("starting step=%s apply=%s", args.step, args.apply)
    try:
        secret = json.loads(
            boto3.client("secretsmanager", region_name=args.region).get_secret_value(
                SecretId=args.db_secret
            )["SecretString"]
        )
        conn = _connect(secret)
    except Exception as error:  # noqa: BLE001
        logger.error("setup_failed error=%s", error)
        return 1

    try:
        if args.step == "import":
            counts = run_import(
                conn, boto3.client("lambda", region_name=args.region), _load_legacy_import(),
                male_bucket=args.male_bucket, female_bucket=args.female_bucket,
                photos_function=args.photos_function, apply=args.apply,
            )
        else:
            counts = run_purge(
                conn, boto3.client("s3", region_name=args.region),
                male_bucket=args.male_bucket, female_bucket=args.female_bucket, apply=args.apply,
            )
    finally:
        conn.close()
    logger.info("done step=%s apply=%s counts=%s", args.step, args.apply, counts)
    return 2 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
