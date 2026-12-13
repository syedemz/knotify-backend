"""knotify-news-reader Lambda handler (story 16.F5.2).

GET /v1/news?category=&seed=&cursor=&limit=

Behind the Cognito JWT authorizer. News is public content, so the handler needs
no user identity. The ordering, cursor and seed rules are in news_feed.py; the
table read and 5-minute cache are in news_cache.py. See
docs/architecture/api-phase-16.md for the request and response contract.

No layers: standard library and boto3 only.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from datetime import datetime, timezone
from typing import Any

import news_cache
import news_feed

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(message)s")
logger = logging.getLogger("knotify_news_reader")

_reader: news_cache.NewsReader | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _get_reader() -> news_cache.NewsReader:
    global _reader
    if _reader is None:
        import boto3  # deferred: not installed in the unit-test environment

        table = boto3.resource("dynamodb").Table(os.environ["NEWS_TABLE_NAME"])
        _reader = news_cache.NewsReader(table, _utc_now)
    return _reader


def _json_response(status_code: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def build_response(request: news_feed.NewsRequest, reader: news_cache.NewsReader, now: int) -> dict[str, Any]:
    if request.cursor is not None:
        state = news_feed.decode_cursor(request.cursor, request.category, request.seed, now)
        seed, offset, not_before = state.seed, state.offset, state.snapshot
    else:
        seed, offset, not_before = request.seed or secrets.token_urlsafe(9), 0, None

    snapshot, articles = reader.load(request.category, not_before)
    snapshot = not_before if not_before is not None else snapshot

    ordered = news_feed.order_articles(articles, seed, snapshot)
    page = news_feed.build_page(ordered, offset, request.limit)
    next_offset = offset + request.limit
    next_cursor = (
        news_feed.encode_cursor(request.category, seed, snapshot, next_offset)
        if next_offset < len(ordered)
        else None
    )
    return {"articles": [news_feed.public_article(a) for a in page], "next_cursor": next_cursor}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    try:
        request = news_feed.parse_request(event.get("queryStringParameters"))
        body = build_response(request, _get_reader(), int(_utc_now().timestamp()))
    except news_feed.RequestError as error:
        return _json_response(400, {"error": error.code})
    except Exception:
        logger.exception(json.dumps({"level": "ERROR", "source": "news_reader", "message": "news_read_failed"}))
        return _json_response(503, {"error": "news_unavailable"})

    logger.info(
        json.dumps(
            {
                "level": "INFO",
                "source": "news_reader",
                "message": "news_served",
                "category": request.category,
                "returned": len(body["articles"]),
                "has_more": body["next_cursor"] is not None,
            }
        )
    )
    return _json_response(200, body)
