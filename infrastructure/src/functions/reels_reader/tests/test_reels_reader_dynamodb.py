"""ReelReader against a real DynamoDB (story 16.F6.2).

Skipped unless DDB_ENDPOINT points at DynamoDB Local (or any DynamoDB):

    DDB_ENDPOINT=http://localhost:8000 AWS_ACCESS_KEY_ID=x AWS_SECRET_ACCESS_KEY=x \\
    AWS_DEFAULT_REGION=eu-central-1 pytest infrastructure/src/functions/reels_reader/tests/test_reels_reader_dynamodb.py
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import reel_cache

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("DDB_ENDPOINT"), reason="DDB_ENDPOINT not set"),
]

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def table():
    import boto3

    resource = boto3.resource(
        "dynamodb",
        endpoint_url=os.environ["DDB_ENDPOINT"],
        region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-central-1"),
    )
    created = resource.create_table(
        TableName=f"Reels-test-{uuid.uuid4().hex[:8]}",
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "feed", "KeyType": "HASH"},
            {"AttributeName": "sort_key", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "feed", "AttributeType": "S"},
            {"AttributeName": "sort_key", "AttributeType": "S"},
        ],
    )
    created.wait_until_exists()
    yield created
    created.delete()


def put(table, n: int, source: str, ttl: int | None = None) -> None:
    item = {
        "feed": "kashmir",
        "sort_key": f"{source}#id{n}",
        "source": source,
        "external_id": f"id{n}",
        "permalink": f"https://example.com/{n}",
        "title": f"title {n}",
        "author_name": "channel",
        "author_url": f"https://example.com/@c{n}",
        "published_at": (NOW - timedelta(hours=n)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if ttl is not None:
        item["ttl"] = ttl
    table.put_item(Item=item)


def test_given_youtube_instagram_and_expired_rows_when_loaded_then_only_servable_enabled_rows_come_back(table):
    put(table, 1, "youtube", ttl=int(NOW.timestamp()) + 3600)
    put(table, 2, "youtube", ttl=int(NOW.timestamp()) - 3600)
    put(table, 3, "instagram")
    reader = reel_cache.ReelReader(table, lambda: NOW, frozenset({"youtube", "instagram"}))
    _, reels = reader.load(None)
    assert sorted(r.id for r in reels) == ["instagram#id3", "youtube#id1"]


def test_given_more_rows_than_one_query_page_when_loaded_then_every_row_is_read(table):
    for n in range(300):
        put(table, n, "youtube", ttl=int(NOW.timestamp()) + 3600)
    reader = reel_cache.ReelReader(table, lambda: NOW, frozenset({"youtube"}))
    assert len(reader.load(None)[1]) == 300
