"""Test doubles shared by the reels_ingest tests: a scripted YouTube API and in-memory tables."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import youtube_api

FIXTURES = Path(__file__).parent / "fixtures"
CHANNEL_A = "UCaaaaaaaaaaaaaaaaaaaaaa"
CHANNEL_B = "UCbbbbbbbbbbbbbbbbbbbbbb"
CHANNEL_C = "UCcccccccccccccccccccccc"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str):
    return json.loads(fixture_bytes(name))


def video_resource(video_id: str, *, duration: str = "PT30S", channel: str = CHANNEL_C, **status) -> dict:
    return {
        "id": video_id,
        "snippet": {
            "publishedAt": "2026-12-11T10:00:00Z",
            "channelId": channel,
            "title": f"Title {video_id}",
            "channelTitle": "Chan C",
            "liveBroadcastContent": "none",
        },
        "contentDetails": {"duration": duration, "contentRating": {}},
        "status": {
            "uploadStatus": "processed",
            "privacyStatus": "public",
            "embeddable": True,
            "madeForKids": False,
            **status,
        },
    }


def listing(*items: dict) -> bytes:
    return json.dumps({"items": list(items)}).encode()


class FakeYouTube:
    """A `fetch(url)` that answers from a script and records every call.

    Keys: "videos" answers every videos call; "playlistItems:UUSH..." answers one
    playlist (key is resource:value of the single query parameter named after
    the colon, so use the helper `when`). A value that is an Exception is raised.
    """

    def __init__(self) -> None:
        self._answers: dict[str, object] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.urls: list[str] = []

    def when(self, resource: str, answer: object, **param: str) -> "FakeYouTube":
        key = resource + "".join(f":{k}={v}" for k, v in sorted(param.items()))
        self._answers[key] = answer
        return self

    def __call__(self, url: str) -> bytes:
        parts = urlsplit(url)
        resource = parts.path.rsplit("/", 1)[1]
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append((resource, params))
        self.urls.append(url)
        for key in (
            *(f"{resource}:{k}={v}" for k, v in sorted(params.items())),
            resource,
        ):
            if key in self._answers:
                answer = self._answers[key]
                if isinstance(answer, Exception):
                    raise answer
                return answer(params) if callable(answer) else answer
        raise AssertionError(f"unscripted API call: {resource} {params}")

    def count(self, resource: str) -> int:
        return sum(1 for name, _ in self.calls if name == resource)


def make_api(fake: FakeYouTube) -> tuple[youtube_api.YouTubeApi, youtube_api.QuotaMeter]:
    meter = youtube_api.QuotaMeter()
    return youtube_api.YouTubeApi(fake, meter), meter


class _ConditionalCheckFailed(Exception):
    pass


class FakeReelsTable:
    """Enough of a DynamoDB table for ReelStore: one partition, begins_with on the sort key."""

    def __init__(self, items: list[dict] | None = None) -> None:
        self.items: dict[tuple[str, str], dict] = {(i["feed"], i["sort_key"]): i for i in items or []}

    def query(self, **request):
        prefix = request["ExpressionAttributeValues"][":prefix"]
        feed = request["ExpressionAttributeValues"][":feed"]
        rows = [
            copy.deepcopy(row)
            for (f, sort_key), row in sorted(self.items.items())
            if f == feed and sort_key.startswith(prefix)
        ]
        if "ProjectionExpression" in request:
            names = request["ProjectionExpression"].split(",")
            rows = [{name: row[name] for name in names} for row in rows]
        return {"Items": rows}

    def get_item(self, Key):
        item = self.items.get((Key["feed"], Key["sort_key"]))
        return {"Item": copy.deepcopy(item)} if item else {}

    def put_item(self, Item, ConditionExpression=None):
        if ConditionExpression == "attribute_not_exists(sort_key)" and (Item["feed"], Item["sort_key"]) in self.items:
            raise _ConditionalCheckFailed()
        self.items[(Item["feed"], Item["sort_key"])] = copy.deepcopy(Item)

    def delete_item(self, Key):
        self.items.pop((Key["feed"], Key["sort_key"]), None)

    meta = type(
        "Meta",
        (),
        {
            "client": type(
                "Client",
                (),
                {"exceptions": type("Exc", (), {"ConditionalCheckFailedException": _ConditionalCheckFailed})},
            )
        },
    )


class FakeOembed:
    """A `fetch_response(url)` for Instagram oEmbed: scripted by shortcode, records the URLs asked."""

    def __init__(self, **answers) -> None:
        self.answers = answers
        self.urls: list[str] = []

    def __call__(self, url: str):
        from urllib.parse import parse_qs, urlsplit

        self.urls.append(url)
        asked = parse_qs(urlsplit(url).query)["url"][0]
        shortcode = asked.rstrip("/").rsplit("/", 1)[1]
        answer = self.answers[shortcode]
        if isinstance(answer, Exception):
            raise answer
        return answer


def oembed_answer(fixture: str, status: int = 200):
    return status, fixture_bytes(fixture)


class FakeChannelsTable:
    """Enough of a DynamoDB table for ChannelStore, including the exact update expressions it sends."""

    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows: dict[str, dict] = {r["channel_id"]: copy.deepcopy(r) for r in rows or []}
        self.meta = type(
            "Meta",
            (),
            {
                "client": type(
                    "Client",
                    (),
                    {"exceptions": type("Exc", (), {"ConditionalCheckFailedException": _ConditionalCheckFailed})},
                )
            },
        )

    def scan(self, **request):
        return {"Items": [copy.deepcopy(r) for r in self.rows.values()]}

    def put_item(self, Item, ConditionExpression=None):
        if ConditionExpression == "attribute_not_exists(channel_id)" and Item["channel_id"] in self.rows:
            raise _ConditionalCheckFailed()
        self.rows[Item["channel_id"]] = copy.deepcopy(Item)

    def delete_item(self, Key):
        self.rows.pop(Key["channel_id"], None)

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues=None, ExpressionAttributeNames=None):
        row = self.rows[Key["channel_id"]]
        names = ExpressionAttributeNames or {}
        set_part, _, remove_part = UpdateExpression.removeprefix("SET ").partition(" REMOVE ")
        for assignment in set_part.split(", "):
            attribute, _, placeholder = assignment.partition(" = ")
            row[names.get(attribute, attribute)] = ExpressionAttributeValues[placeholder]
        if remove_part:
            row.pop(remove_part.strip(), None)
