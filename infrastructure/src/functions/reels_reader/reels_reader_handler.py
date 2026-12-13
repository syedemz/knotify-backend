"""knotify-reels-reader Lambda handler (story 16.F6.2).

GET /v1/reels?seed=&cursor=&limit=

Behind the Cognito JWT authorizer. Reels are public content, so the handler
needs no user identity (seen-tracking is done on the device). The ordering,
cursor and seed rules are in reel_feed.py and the shared seeded_feed.py; the
table read and 5-minute cache are in reel_cache.py. See
docs/architecture/api-phase-16.md for the request and response contract.

REELS_ENABLED_SOURCES (comma separated, set from the Terraform variable
reels_enabled_sources) lists the sources that are served, so a source can be
switched off without an app release.

No layers: standard library and boto3 only.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from datetime import datetime, timezone
from typing import Any

import reel_cache
import reel_feed

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(message)s")
logger = logging.getLogger("knotify_reels_reader")

_reader: reel_cache.ReelReader | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_reader() -> reel_cache.ReelReader:
    global _reader
    if _reader is None:
        import boto3  # deferred: not installed in the unit-test environment

        table = boto3.resource("dynamodb").Table(os.environ["REELS_TABLE_NAME"])
        enabled = frozenset(name for name in os.environ["REELS_ENABLED_SOURCES"].split(",") if name)
        _reader = reel_cache.ReelReader(table, _utc_now, enabled)
    return _reader


def _json_response(status_code: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def build_response(request: reel_feed.ReelsRequest, reader: reel_cache.ReelReader, now: int) -> dict[str, Any]:
    if request.cursor is not None:
        state = reel_feed.decode_cursor(request.cursor, reel_feed.CURSOR_SCOPE, request.seed, now)
        seed, offset, not_before = state.seed, state.offset, state.snapshot
    else:
        seed, offset, not_before = request.seed or secrets.token_urlsafe(9), 0, None

    snapshot, reels = reader.load(not_before)
    snapshot = not_before if not_before is not None else snapshot

    ordered = reel_feed.order_reels(reels, seed, snapshot)
    page = reel_feed.build_page(ordered, offset, request.limit)
    next_offset = offset + request.limit
    next_cursor = (
        reel_feed.encode_cursor(reel_feed.CURSOR_SCOPE, seed, snapshot, next_offset)
        if next_offset < len(ordered)
        else None
    )
    return {"reels": [reel_feed.public_reel(r) for r in page], "next_cursor": next_cursor}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    try:
        request = reel_feed.parse_request(event.get("queryStringParameters"))
        body = build_response(request, _get_reader(), int(_utc_now().timestamp()))
    except reel_feed.RequestError as error:
        return _json_response(400, {"error": error.code})
    except Exception:
        logger.exception(json.dumps({"level": "ERROR", "source": "reels_reader", "message": "reels_read_failed"}))
        return _json_response(503, {"error": "reels_unavailable"})

    logger.info(
        json.dumps(
            {
                "level": "INFO",
                "source": "reels_reader",
                "message": "reels_served",
                "returned": len(body["reels"]),
                "has_more": body["next_cursor"] is not None,
            }
        )
    )
    return _json_response(200, body)
