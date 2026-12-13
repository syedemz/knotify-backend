"""ReelStore and ChannelStore against a real DynamoDB endpoint (story 16.F6.1).

Skipped unless DDB_ENDPOINT points at DynamoDB Local (or any DynamoDB). The tests
create and delete their own throw-away tables with the production key schemas.

    docker run -d -p 8000:8000 amazon/dynamodb-local
    DDB_ENDPOINT=http://localhost:8000 AWS_ACCESS_KEY_ID=x AWS_SECRET_ACCESS_KEY=x \
        pytest infrastructure/src/functions/reels_ingest/tests/test_reels_store_dynamodb.py -m integration
"""

import os
import uuid
from datetime import datetime, timezone

import pytest

import channel_registry
import reel_store
import youtube_api
from reel_fakes import CHANNEL_A, video_resource

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("DDB_ENDPOINT"), reason="DDB_ENDPOINT not set"),
]

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def make_table(name, hash_key, range_key=None):
    import boto3

    resource = boto3.resource(
        "dynamodb",
        endpoint_url=os.environ["DDB_ENDPOINT"],
        region_name=os.environ.get("AWS_DEFAULT_REGION", "eu-central-1"),
    )
    keys = [{"AttributeName": hash_key, "KeyType": "HASH"}]
    attributes = [{"AttributeName": hash_key, "AttributeType": "S"}]
    if range_key:
        keys.append({"AttributeName": range_key, "KeyType": "RANGE"})
        attributes.append({"AttributeName": range_key, "AttributeType": "S"})
    table = resource.create_table(
        TableName=f"{name}-test-{uuid.uuid4().hex[:8]}", BillingMode="PAY_PER_REQUEST",
        KeySchema=keys, AttributeDefinitions=attributes,
    )
    table.wait_until_exists()
    return table


@pytest.fixture
def reels():
    table = make_table("Reels", "feed", "sort_key")
    yield table
    table.delete()


@pytest.fixture
def channels():
    table = make_table("ReelChannels", "channel_id")
    yield table
    table.delete()


def test_given_stored_reels_when_listed_then_ids_and_items_come_back_and_delete_works(reels):
    store = reel_store.ReelStore(reels)
    for video_id in ("aaaaaaaaaaa", "bbbbbbbbbbb"):
        store.put(reel_store.build_youtube_record(youtube_api.to_video(video_resource(video_id)), NOW))
    reels.put_item(Item={"feed": "kashmir", "sort_key": "instagram#xyz", "source": "instagram"})

    assert store.known_youtube_ids() == {"aaaaaaaaaaa", "bbbbbbbbbbb"}
    assert len(store.youtube_items()) == 2
    store.delete("youtube#aaaaaaaaaaa")
    assert store.known_youtube_ids() == {"bbbbbbbbbbb"}


def test_given_a_channel_when_added_changed_and_ingested_then_the_real_table_follows(channels):
    store = channel_registry.ChannelStore(channels)
    row = channel_registry.build_channel_row(
        channel_id=CHANNEL_A, handle="@chan.a", name="Chan A", category="Food",
        status="active", added_by="t", now=NOW,
    )

    assert store.add(row) is True
    assert store.add(row) is False
    store.set_status(CHANNEL_A, "disabled", by="me", now=NOW, change="disable")
    store.record_ingest(CHANNEL_A, NOW, "http_404")
    store.record_ingest(CHANNEL_A, NOW, None)

    (saved,) = store.list_all()
    assert saved["status"] == "disabled" and saved["last_changed_by"] == "me"
    assert "last_error" not in saved
    store.remove(CHANNEL_A)
    assert store.list_all() == []


def test_given_instagram_rows_when_added_twice_read_and_deleted_then_the_real_table_follows(reels):
    import reel_instagram

    store = reel_store.ReelStore(reels)
    link = reel_instagram.parse_link("https://www.instagram.com/reel/CuE2WNQs6vH/")
    record = reel_instagram.build_instagram_record(link, title="t", user_name=None, added_by="o", now=NOW)
    store.put(reel_store.build_youtube_record(youtube_api.to_video(video_resource("aaaaaaaaaaa")), NOW))

    assert store.add_new(record) is True
    assert store.add_new(record) is False
    assert store.get("instagram#CuE2WNQs6vH")["permalink"] == record["permalink"]
    assert [row["external_id"] for row in store.instagram_items()] == ["CuE2WNQs6vH"]
    store.delete("instagram#CuE2WNQs6vH")
    assert store.get("instagram#CuE2WNQs6vH") is None
