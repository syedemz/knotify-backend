"""orphan_photo_sweep Lambda: daily clean-up of photo folders nobody refers to (story 16.F7.1).

Runs once a day from EventBridge. For each photo bucket it lists every object
version, finds photo folders whose photo id has no `user_photos` row and that are
older than a day, logs the counts, and (when not a dry run) deletes every version
of those folders. See sweeper.py for the exact folder layout and the rules.

This is a destructive job, so a dry run is the DEFAULT:
  - the DRY_RUN environment variable defaults to "true" (Terraform variable
    `orphan_sweep_dry_run`); only the literal value "false" turns deletion on
  - a manual invoke may override it with {"dry_run": false} or {"dry_run": true}
  - a run that finds more than MAX_ORPHANS folders in one bucket deletes nothing
    and fails, which raises the Errors alarm (a wrong or empty database must
    never be able to wipe the buckets)

Counts are written as log lines and as CloudWatch Embedded Metric Format
(namespace Knotify/PhotoSweep: OrphanFolders, OrphanFoldersDeleted), so no extra
IAM permission is needed.

Environment variables:
    MALE_BUCKET_NAME, FEMALE_BUCKET_NAME
    DB_SECRET_NAME      Secrets Manager name of the app_user credential
    DRY_RUN             "true" (default) or "false"
    MAX_ORPHANS         per-bucket safety limit (default 500)
    LOG_LEVEL           default INFO
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

import knotify_db
import sweeper

logger = logging.getLogger(__name__)
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

METRIC_NAMESPACE = "Knotify/PhotoSweep"
_DB_SECRET_NAME: str = os.environ.get("DB_SECRET_NAME", "")

_conn = None


def _get_conn():
    global _conn
    if _conn is None or _conn.closed:
        _conn = knotify_db.get_connection(_DB_SECRET_NAME)
        _conn.autocommit = True
    return _conn


def _s3_client():
    import boto3  # deferred: not installed in the unit-test environment

    return boto3.client("s3")


def photo_ids_with_rows(photo_ids: list[str]) -> set[str]:
    with _get_conn().cursor() as cur:
        cur.execute("SELECT photo_id::text FROM user_photos WHERE photo_id = ANY(%s::uuid[])", (photo_ids,))
        return {row[0] for row in cur.fetchall()}


def resolve_dry_run(event: dict) -> bool:
    """Dry run unless the event says dry_run=false, or (without an event value) DRY_RUN=false."""
    if isinstance(event.get("dry_run"), bool):
        return event["dry_run"]
    return os.environ.get("DRY_RUN", "true").strip().lower() != "false"


def _log(message: str, fields: dict) -> None:
    logger.info(json.dumps({"event": message, **fields}))


def _metric_line(orphans: int, deleted: int, now: datetime) -> str:
    return json.dumps(
        {
            "_aws": {
                "Timestamp": int(now.timestamp() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": METRIC_NAMESPACE,
                        "Dimensions": [[]],
                        "Metrics": [
                            {"Name": "OrphanFolders", "Unit": "Count"},
                            {"Name": "OrphanFoldersDeleted", "Unit": "Count"},
                        ],
                    }
                ],
            },
            "OrphanFolders": orphans,
            "OrphanFoldersDeleted": deleted,
        }
    )


def handler(event: dict[str, Any], context: Any) -> dict:
    now = datetime.now(timezone.utc)
    dry_run = resolve_dry_run(event)
    max_orphans = int(os.environ.get("MAX_ORPHANS", sweeper.DEFAULT_MAX_ORPHANS))
    s3 = _s3_client()

    orphans = 0
    deleted_folders = 0
    results = {}
    for bucket in (os.environ["MALE_BUCKET_NAME"], os.environ["FEMALE_BUCKET_NAME"]):
        started = time.monotonic()
        result = sweeper.sweep_bucket(
            s3, bucket, photo_ids_with_rows, now, dry_run=dry_run, max_orphans=max_orphans, log=_log
        )
        results[bucket] = vars(result)
        orphans += result.orphan_folders
        deleted_folders += 0 if dry_run else result.orphan_folders
        _log("orphan_photo_sweep_bucket_done", {"bucket": bucket, "seconds": round(time.monotonic() - started, 1)})

    print(_metric_line(orphans, deleted_folders, now))
    return {"dry_run": dry_run, "buckets": results}
