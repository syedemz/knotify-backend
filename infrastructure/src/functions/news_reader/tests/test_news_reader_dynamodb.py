"""NewsReader against a real DynamoDB (story 16.F5.2).

Skipped unless DDB_ENDPOINT points at DynamoDB Local (or any DynamoDB):

    DDB_ENDPOINT=http://localhost:8000 AWS_ACCESS_KEY_ID=x AWS_SECRET_ACCESS_KEY=x \\
    AWS_DEFAULT_REGION=eu-central-1 pytest infrastructure/src/functions/news_reader/tests/test_news_reader_dynamodb.py
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import news_cache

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
        TableName=f"NewsArticles-test-{uuid.uuid4().hex[:8]}",
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "category", "KeyType": "HASH"},
            {"AttributeName": "sort_key", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "category", "AttributeType": "S"},
            {"AttributeName": "sort_key", "AttributeType": "S"},
        ],
    )
    created.wait_until_exists()
    yield created
    created.delete()


def put(table, category: str, n: int, age: timedelta, image: bool = False) -> None:
    published = (NOW - age).strftime("%Y-%m-%dT%H:%M:%SZ")
    item = {
        "category": category,
        "sort_key": f"{published}#{n:032x}",
        "id": f"{n:032x}",
        "title": f"t{n}",
        "snippet": "s",
        "source": "Test",
        "url": f"https://example.com/{n}",
        "published_at": published,
        "ttl": 1,
    }
    if image:
        item["image_url"] = f"https://example.com/{n}.jpg"
    table.put_item(Item=item)


def test_given_stored_rows_when_loaded_then_only_the_category_and_last_7_days_come_back_newest_first(table):
    put(table, "kashmir", 1, timedelta(hours=3), image=True)
    put(table, "kashmir", 2, timedelta(hours=1))
    put(table, "kashmir", 3, timedelta(days=6, hours=23))
    put(table, "kashmir", 4, timedelta(days=8))
    put(table, "international", 5, timedelta(hours=1))

    snapshot, articles = news_cache.NewsReader(table, lambda: NOW).load("kashmir", None)

    assert [a.id for a in articles] == [f"{n:032x}" for n in (2, 1, 3)]
    assert articles[1].image_url and articles[0].image_url is None
    assert snapshot == int(NOW.timestamp())
