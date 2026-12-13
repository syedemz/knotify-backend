#!/usr/bin/env python3
"""Manage the YouTube channels the reels ingest reads (story 16.F6.1).

The channels live in the ReelChannels DynamoDB table. The ingest job reads the
table on every run, so a change made here needs no app build and no deploy.

    manage_channels.py add @handle --category Food
    manage_channels.py disable @handle        stop ingesting, keep the row
    manage_channels.py enable @handle         resume a disabled channel
    manage_channels.py remove @handle         delete the row (a later discovery may suggest it again; use reject to prevent that)
    manage_channels.py list [--status candidate]
    manage_channels.py approve @handle [--category Food]   candidate -> active
    manage_channels.py reject @handle         never ingest, never suggest again
    manage_channels.py import questions/reel_channels_seed.json

The AWS account is the one your credentials point at (AWS_PROFILE); `--env`
only picks which Secrets Manager key `add` uses to ask YouTube for the channel
id. The first line printed names the account and identity so you can see which
environment you are changing. Every change is also written to stderr as one JSON
line and stored on the row (last_changed_by, last_changed_at, last_change).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TextIO

_SRC = Path(__file__).resolve().parents[1] / "infrastructure" / "src"
for _directory in (_SRC / "functions" / "reels_ingest", _SRC / "shared"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

import channel_registry  # noqa: E402
import youtube_api  # noqa: E402

DEFAULT_CHANNELS_TABLE = "ReelChannels"


class CommandError(Exception):
    """A request that is refused; the message is printed and the exit code is 1."""


def _log_change(action: str, actor: str, row: dict[str, Any]) -> None:
    print(
        json.dumps(
            {
                "level": "INFO",
                "source": "manage_channels",
                "message": "channel_changed",
                "action": action,
                "actor": actor,
                "channel_id": row["channel_id"],
                "handle": row["handle"],
            }
        ),
        file=sys.stderr,
    )


def _require_status(row: dict[str, Any], allowed: tuple[str, ...], action: str) -> None:
    if row["status"] not in allowed:
        raise CommandError(
            f"cannot {action} {row['handle']}: its status is {row['status']} (needs {' or '.join(allowed)})"
        )


def _change_status(
    store: channel_registry.ChannelStore,
    row: dict[str, Any],
    status: str,
    action: str,
    actor: str,
    now: datetime,
    out: TextIO,
) -> None:
    store.set_status(row["channel_id"], status, by=actor, now=now, change=action)
    _log_change(action, actor, row)
    print(f"{action}: {row['handle']} ({row['name']}) is now {status}", file=out)


def _add(args, store, api_factory, actor, now, out) -> None:
    handle = channel_registry.normalize_handle(args.handle)
    profile = api_factory().channel_by_handle(handle)
    if profile is None:
        raise CommandError(f"YouTube has no channel with the handle {handle}")
    existing = {row["channel_id"]: row for row in store.list_all()}
    if profile.channel_id in existing:
        found = existing[profile.channel_id]
        raise CommandError(f"{handle} is already in the table (status {found['status']})")
    row = channel_registry.build_channel_row(
        channel_id=profile.channel_id, handle=handle, name=profile.name, category=args.category,
        status=channel_registry.STATUS_ACTIVE, added_by=actor, now=now,
    )
    if not store.add(row):
        raise CommandError(f"{handle} was added by someone else a moment ago")
    _log_change("add", actor, row)
    print(f"added {handle} ({profile.name}) as active in category '{args.category}'", file=out)


def _approve(args, store, actor, now, out) -> None:
    row = channel_registry.find_by_handle(store.list_all(), args.handle)
    _require_status(row, (channel_registry.STATUS_CANDIDATE,), "approve")
    category = args.category or row["category"]
    if category == "uncategorized":
        raise CommandError("this candidate has no category yet: run approve again with --category <name>")
    if category != row["category"]:
        store.set_category(row["channel_id"], category)
    _change_status(store, row, channel_registry.STATUS_ACTIVE, "approve", actor, now, out)


def _list(args, store, out) -> None:
    rows = store.list_all()
    if args.status:
        rows = [row for row in rows if row["status"] == args.status]
    rows = (
        channel_registry.newest_first(rows)
        if args.status == channel_registry.STATUS_CANDIDATE
        else sorted(rows, key=lambda row: (row["status"], row["category"], row["name"].lower()))
    )
    for row in rows:
        line = f"{row['status']:<9} {row['handle']:<32} {row['category']:<28} {row['name']}"
        if row["status"] == channel_registry.STATUS_CANDIDATE:
            line += (
                f" | subscribers={row.get('subscriber_count', 'hidden')}"
                f" recent_shorts={row.get('recent_shorts', '?')}"
                f" samples={row.get('sample_titles', [])}"
            )
        elif row.get("last_error"):
            line += f" | last_error={row['last_error']}"
        print(line, file=out)
    print(f"{len(rows)} channel(s)", file=out)


def _import(args, store, actor, now, out) -> None:
    entries = json.loads(Path(args.file).read_text(encoding="utf-8"))
    rows = channel_registry.parse_seed(entries, added_by=actor, now=now)
    added = skipped = 0
    for row in rows:
        if store.add(row):
            added += 1
            _log_change("import", actor, row)
        else:
            skipped += 1
    print(f"import: {added} added, {skipped} already in the table, {len(rows)} in the file", file=out)


def run(
    argv: list[str],
    *,
    store: channel_registry.ChannelStore,
    api_factory: Callable[[], youtube_api.YouTubeApi],
    actor: str,
    now: datetime,
    out: TextIO,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "add":
            _add(args, store, api_factory, actor, now, out)
        elif args.command == "approve":
            _approve(args, store, actor, now, out)
        elif args.command == "list":
            _list(args, store, out)
        elif args.command == "import":
            _import(args, store, actor, now, out)
        else:
            row = channel_registry.find_by_handle(store.list_all(), args.handle)
            if args.command == "disable":
                _require_status(row, (channel_registry.STATUS_ACTIVE,), "disable")
                _change_status(store, row, channel_registry.STATUS_DISABLED, "disable", actor, now, out)
            elif args.command == "enable":
                _require_status(row, (channel_registry.STATUS_DISABLED,), "enable")
                _change_status(store, row, channel_registry.STATUS_ACTIVE, "enable", actor, now, out)
            elif args.command == "reject":
                _require_status(
                    row,
                    (channel_registry.STATUS_CANDIDATE, channel_registry.STATUS_ACTIVE, channel_registry.STATUS_DISABLED),
                    "reject",
                )
                _change_status(store, row, channel_registry.STATUS_REJECTED, "reject", actor, now, out)
            else:
                store.remove(row["channel_id"])
                _log_change("remove", actor, row)
                print(f"remove: {row['handle']} ({row['name']}) deleted from the table", file=out)
    except (CommandError, channel_registry.RegistryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", choices=("dev", "prod"), default="dev", help="picks the YouTube key secret for 'add'")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "eu-central-1"))
    parser.add_argument("--channels-table", default=DEFAULT_CHANNELS_TABLE)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="resolve a handle through YouTube and add it as active")
    add.add_argument("handle")
    add.add_argument("--category", required=True, help="free text, for example Food")
    for name in ("disable", "enable", "remove", "reject"):
        commands.add_parser(name).add_argument("handle")
    approve = commands.add_parser("approve", help="make a candidate active")
    approve.add_argument("handle")
    approve.add_argument("--category", help="needed when the candidate is still 'uncategorized'")
    listing = commands.add_parser("list")
    listing.add_argument("--status", choices=channel_registry.STATUSES)
    commands.add_parser("import", help="add every channel of a JSON file as active (or disabled)").add_argument("file")
    return parser


def _api_key(env: str, region: str, secrets_client) -> str:
    from_env = os.environ.get("YOUTUBE_API_KEY")
    if from_env:
        return from_env.strip()
    secret = secrets_client.get_secret_value(SecretId=f"knotify/{env}/youtube-api-key")["SecretString"].strip()
    return json.loads(secret)["api_key"] if secret.startswith("{") else secret


def main(argv: list[str]) -> int:
    import boto3

    logging.basicConfig(level=logging.WARNING)
    args = build_parser().parse_args(argv)
    session = boto3.Session(region_name=args.region)
    identity = session.client("sts").get_caller_identity()
    print(f"account {identity['Account']} region {args.region} as {identity['Arn']}", file=sys.stderr)
    store = channel_registry.ChannelStore(session.resource("dynamodb").Table(args.channels_table))
    api_factory = lambda: youtube_api.build_api(  # noqa: E731
        _api_key(args.env, args.region, session.client("secretsmanager")), youtube_api.QuotaMeter()
    )
    return run(
        argv, store=store, api_factory=api_factory, actor=identity["Arn"],
        now=datetime.now(timezone.utc), out=sys.stdout,
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
