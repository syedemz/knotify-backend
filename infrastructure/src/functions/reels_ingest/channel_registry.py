"""The ReelChannels table and the rules for its rows (story 16.F6.1).

Table layout:

    channel_id         (partition key) "UC" + 22 characters
    handle             "@name" as YouTube reports it
    name, category     free text; a new genre is only a new value
    status             active | disabled | candidate | rejected
    added_at, added_by ISO time and who (an IAM identity, or "discovery")
    last_ingested_at, last_error    written by the ingest after every channel
    last_changed_at, last_changed_by, last_change    written by manage_channels
    candidates only:   subscriber_count (when public), recent_shorts,
                       sample_titles (up to 3), found_via (search terms)

Only `active` channels are ingested. The ingest job reads the whole table on
every run, so changing a row takes effect at the next run with no deploy.

The functions are pure; `ChannelStore` is the only part that touches DynamoDB
and takes the table as an argument.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable

STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
STATUS_CANDIDATE = "candidate"
STATUS_REJECTED = "rejected"
STATUSES = (STATUS_ACTIVE, STATUS_DISABLED, STATUS_CANDIDATE, STATUS_REJECTED)

DISCOVERY_ACTOR = "discovery"
_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_HANDLE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_SEED_FIELDS = {"channel_id", "handle", "name", "category", "enabled"}


class RegistryError(ValueError):
    """A request the registry refuses; the message is meant for the person running the script."""


def format_timestamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_TIMESTAMP_FORMAT)


def normalize_handle(raw: str) -> str:
    handle = raw.strip()
    if not handle.startswith("@"):
        handle = f"@{handle}"
    if not _HANDLE.match(handle):
        raise RegistryError(f"'{raw}' is not a valid YouTube handle")
    return handle


def check_channel_id(channel_id: str) -> str:
    if not _CHANNEL_ID.match(channel_id):
        raise RegistryError(f"'{channel_id}' is not a YouTube channel id (UC followed by 22 characters)")
    return channel_id


def shorts_playlist_id(channel_id: str) -> str:
    """The Shorts-only playlist: 'UUSH' + the channel id without 'UC' (works, but is undocumented)."""
    return "UUSH" + channel_id[2:]


def uploads_playlist_id(channel_id: str) -> str:
    return "UU" + channel_id[2:]


def channel_url(channel_id: str) -> str:
    return f"https://www.youtube.com/channel/{channel_id}"


def build_channel_row(
    *,
    channel_id: str,
    handle: str,
    name: str,
    category: str,
    status: str,
    added_by: str,
    now: datetime,
) -> dict[str, Any]:
    if status not in STATUSES:
        raise RegistryError(f"unknown status '{status}'")
    if not name.strip() or not category.strip():
        raise RegistryError("name and category must not be empty")
    return {
        "channel_id": check_channel_id(channel_id),
        "handle": normalize_handle(handle),
        "name": name.strip(),
        "category": category.strip(),
        "status": status,
        "added_at": format_timestamp(now),
        "added_by": added_by,
    }


def parse_seed(entries: list[dict], *, added_by: str, now: datetime) -> list[dict[str, Any]]:
    """Rows for an import file. `enabled: true` becomes active, false becomes disabled.

    A mistake anywhere fails the whole import before anything is written.
    """
    rows: list[dict[str, Any]] = []
    for entry in entries:
        if set(entry) != _SEED_FIELDS or not isinstance(entry["enabled"], bool):
            raise RegistryError(f"import entry has unexpected fields: {sorted(entry)}")
        rows.append(
            build_channel_row(
                channel_id=entry["channel_id"],
                handle=entry["handle"],
                name=entry["name"],
                category=entry["category"],
                status=STATUS_ACTIVE if entry["enabled"] else STATUS_DISABLED,
                added_by=added_by,
                now=now,
            )
        )
    if len({row["channel_id"] for row in rows}) != len(rows):
        raise RegistryError("import file lists a channel id twice")
    return rows


def find_by_handle(rows: Iterable[dict[str, Any]], handle: str) -> dict[str, Any]:
    wanted = normalize_handle(handle).lower()
    for row in rows:
        if row["handle"].lower() == wanted:
            return row
    raise RegistryError(f"no channel with handle {handle} in the table")


def newest_first(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: row["added_at"], reverse=True)


class ChannelStore:
    """The ReelChannels table."""

    def __init__(self, table: Any) -> None:
        self._table = table

    def list_all(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        request: dict[str, Any] = {}
        while True:
            page = self._table.scan(**request)
            rows.extend(page["Items"])
            if "LastEvaluatedKey" not in page:
                return rows
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def add(self, row: dict[str, Any]) -> bool:
        """Insert a new channel. False (and no change) when the channel id already exists."""
        try:
            self._table.put_item(Item=row, ConditionExpression="attribute_not_exists(channel_id)")
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def set_status(self, channel_id: str, status: str, *, by: str, now: datetime, change: str) -> None:
        self._table.update_item(
            Key={"channel_id": channel_id},
            UpdateExpression=(
                "SET #status = :status, last_changed_at = :at, last_changed_by = :by, last_change = :change"
            ),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":status": status,
                ":at": format_timestamp(now),
                ":by": by,
                ":change": change,
            },
        )

    def set_category(self, channel_id: str, category: str) -> None:
        self._table.update_item(
            Key={"channel_id": channel_id},
            UpdateExpression="SET category = :category",
            ExpressionAttributeValues={":category": category},
        )

    def remove(self, channel_id: str) -> None:
        self._table.delete_item(Key={"channel_id": channel_id})

    def record_ingest(self, channel_id: str, now: datetime, error: str | None) -> None:
        if error is None:
            self._table.update_item(
                Key={"channel_id": channel_id},
                UpdateExpression="SET last_ingested_at = :at REMOVE last_error",
                ExpressionAttributeValues={":at": format_timestamp(now)},
            )
        else:
            self._table.update_item(
                Key={"channel_id": channel_id},
                UpdateExpression="SET last_ingested_at = :at, last_error = :error",
                ExpressionAttributeValues={":at": format_timestamp(now), ":error": error},
            )
