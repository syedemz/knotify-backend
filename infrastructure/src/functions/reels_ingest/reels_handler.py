"""knotify-reels-ingest Lambda handler (story 16.F6.1).

One function, three jobs, chosen by the event's `task`:

    {"task": "ingest"}    every 3 hours (default for an empty event): read the
                          active channels, store new Shorts
    {"task": "recheck"}   daily: remove stored videos and Instagram reels that no longer qualify
    {"task": "discover"}  daily: keyword searches, new channels become candidates

EventBridge supplies the task as constant input. The same function is started by
hand for an immediate run: `aws lambda invoke --payload '{"task":"ingest"}'` or
`scripts/run_reels_ingest.py`.

The YouTube API key is read from Secrets Manager (YOUTUBE_API_KEY_SECRET_ID) on
the first call of a container and never logged. Not VPC-attached: it needs the
public internet and talks to DynamoDB and Secrets Manager only. Metrics are
CloudWatch Embedded Metric Format log lines, so the role needs no PutMetricData.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import channel_registry
import reel_discovery
import reel_ingest
import reel_instagram
import reel_metrics
import reel_recheck
import reel_store
import safe_fetch
import youtube_api

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(message)s")
SEARCH_TERMS_FILE = Path(__file__).with_name("reel_search_terms.json")
TASKS = ("ingest", "recheck", "discover")
_resources: dict[str, Any] = {}


def _dynamodb_table(environment_variable: str) -> Any:
    import boto3  # deferred: not installed in the unit-test environment

    return boto3.resource("dynamodb").Table(os.environ[environment_variable])


def _api_key() -> str:
    if "api_key" not in _resources:
        import boto3

        secret = boto3.client("secretsmanager").get_secret_value(
            SecretId=os.environ["YOUTUBE_API_KEY_SECRET_ID"]
        )["SecretString"].strip()
        _resources["api_key"] = json.loads(secret)["api_key"] if secret.startswith("{") else secret
    return _resources["api_key"]


def _probe(url: str) -> tuple[int, str | None]:
    return safe_fetch.probe_redirect(url, user_agent=youtube_api.USER_AGENT)


def _check_instagram(shortcode: str) -> reel_instagram.Verdict:
    if "oembed" not in _resources:
        _resources["oembed"] = safe_fetch.build_fetch_response(user_agent=reel_instagram.USER_AGENT)
    return reel_instagram.check_embed(shortcode, _resources["oembed"])


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    task = (event or {}).get("task", "ingest")
    if task not in TASKS:
        raise ValueError(f"unknown task '{task}', expected one of {TASKS}")
    now = datetime.now(timezone.utc)
    meter = youtube_api.QuotaMeter()
    api = youtube_api.build_api(_api_key(), meter)
    channel_store = channel_registry.ChannelStore(_dynamodb_table("REEL_CHANNELS_TABLE_NAME"))
    store = reel_store.ReelStore(_dynamodb_table("REELS_TABLE_NAME"))
    channels = channel_store.list_all()
    values: dict[str, int]
    try:
        if task == "ingest":
            active = [c for c in channels if c["status"] == channel_registry.STATUS_ACTIVE]
            summary = reel_ingest.run_ingest(
                active, api=api, store=store, channel_store=channel_store, probe=_probe, now=now
            )
            values = {
                "ChannelsRead": summary.channels_read,
                "ChannelsFailed": summary.channels_failed,
                "VideosSeen": summary.videos_seen,
                "VideosStored": summary.videos_stored,
            }
            result: dict[str, Any] = {**vars(summary)}
        elif task == "recheck":
            instagram_summary = reel_recheck.run_instagram_recheck(store=store, check=_check_instagram)
            recheck_summary = reel_recheck.run_recheck(channels, api=api, store=store)
            values = {
                "VideosRechecked": recheck_summary.videos_rechecked,
                "VideosRemoved": recheck_summary.videos_removed,
                "InstagramRechecked": instagram_summary.instagram_rechecked,
                "InstagramRemoved": instagram_summary.instagram_removed,
                "InstagramUnanswered": instagram_summary.instagram_unanswered,
            }
            result = {**vars(recheck_summary), **vars(instagram_summary)}
        else:
            terms = reel_discovery.load_search_terms(
                json.loads(SEARCH_TERMS_FILE.read_text(encoding="utf-8"))
            )
            discovery_summary = reel_discovery.run_discovery(
                terms, api=api, channel_store=channel_store, now=now
            )
            values = {
                "SearchesRun": discovery_summary.searches_run,
                "CandidatesAdded": discovery_summary.candidates_added,
            }
            result = {**vars(discovery_summary)}
    except youtube_api.RunAborted as exc:
        reel_metrics.log_event(logging.ERROR, "run_aborted", task=task, reason=exc.reason)
        print(reel_metrics.metric_line(task, {"QuotaUnitsUsed": meter.units, "RunAborted": 1}, now))
        raise
    values["QuotaUnitsUsed"] = meter.units
    print(reel_metrics.metric_line(task, values, now))
    reel_metrics.log_event(logging.INFO, "task_finished", task=task, **result, quota_units=meter.units)
    return {"task": task, **result, "quota_units": meter.units}
