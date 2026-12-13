"""NewsStore against a real DynamoDB endpoint (story 16.F5.1).

Skipped unless DDB_ENDPOINT points at DynamoDB Local (or any DynamoDB). The
test creates and deletes its own throw-away table with the production key
schema, so nothing else is touched.

Run, for example:
    docker run -d -p 8000:8000 amazon/dynamodb-local
    DDB_ENDPOINT=http://localhost:8000 AWS_ACCESS_KEY_ID=x AWS_SECRET_ACCESS_KEY=x \
        pytest infrastructure/src/functions/news_ingest/tests/test_news_store_dynamodb.py -m integration
"""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import article_store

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


def record(category, url, age):
    return article_store.build_record(
        category=category, source="Test", title=f"title {url}", snippet="", url=url,
        image_url=None, published_at=NOW - age,
    )


def test_given_stored_articles_when_known_hashes_are_read_then_only_the_category_and_last_7_days_count(table):
    store = article_store.NewsStore(table)
    store.put(record("kashmir", "https://k.example.com/new", timedelta(hours=1)))
    store.put(record("kashmir", "https://k.example.com/edge", timedelta(days=6, hours=23)))
    store.put(record("kashmir", "https://k.example.com/too-old", timedelta(days=8)))
    store.put(record("international", "https://i.example.com/other", timedelta(hours=1)))

    hashes = store.known_url_hashes("kashmir", NOW)

    assert hashes == {
        article_store.url_hash("https://k.example.com/new"),
        article_store.url_hash("https://k.example.com/edge"),
    }


def test_given_articles_when_queried_newest_first_then_the_sort_key_returns_them_in_publish_order(table):
    store = article_store.NewsStore(table)
    for hours in (5, 1, 3):
        store.put(record("international", f"https://i.example.com/{hours}", timedelta(hours=hours)))

    rows = table.query(
        KeyConditionExpression="#c = :c",
        ExpressionAttributeNames={"#c": "category"},
        ExpressionAttributeValues={":c": "international"},
        ScanIndexForward=False,
    )["Items"]

    assert [row["url"].rsplit("/", 1)[1] for row in rows] == ["1", "3", "5"]
