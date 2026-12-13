#!/usr/bin/env python3
"""Add or remove hand-picked Instagram reels (story 16.F6.3).

The reels live in the Reels DynamoDB table next to the YouTube Shorts, so a
reel added here shows up in GET /v1/reels within the reader's 5-minute cache,
with no deploy and no app release.

    add_reel.py <link>                           validate through Meta's oEmbed, then add
    add_reel.py <link> --title "Dal lake" --author @user
    add_reel.py --file links.txt                 one link per line; prints a summary
    add_reel.py <link> --remove                  delete it (nothing is checked first)
    add_reel.py --file links.txt --remove

Links: public https://www.instagram.com/reel/<id>/ or /p/<id>/ (a link copied
as instagram.com/<user>/reel/<id> also gives the author). A file line is
`<link>` or `<link> | <@author> | <title>` (author and title may be left empty);
blank lines and lines starting with # are ignored.

Meta's tokenless oEmbed answers only for public posts and returns no title or
author, so the title and author are what you give here (or the link's user
name); otherwise the app shows "Instagram reel" by "Instagram". Nothing is
downloaded and no Instagram account or token is used.

The AWS account is the one your credentials point at (AWS_PROFILE). The first
line printed names the account, region and identity so you can see which
environment you are changing. Every change is written to stderr as one JSON line
and an added row stores who added it (added_by). Exit code 0 means no link was
rejected and none failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, TextIO

_SRC = Path(__file__).resolve().parents[1] / "infrastructure" / "src"
for _directory in (_SRC / "functions" / "reels_ingest", _SRC / "shared"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

import reel_instagram  # noqa: E402
import reel_store  # noqa: E402
import safe_fetch  # noqa: E402

DEFAULT_REELS_TABLE = "Reels"
PAUSE_BETWEEN_CHECKS_SECONDS = 1.0


class Tally:
    def __init__(self) -> None:
        self.done = 0
        self.skipped = 0
        self.rejected = 0
        self.failed = 0

    def summary(self, verb: str) -> str:
        return (
            f"summary: {self.done} {verb}, {self.skipped} skipped, {self.rejected} rejected, "
            f"{self.failed} could not be checked"
        )


def _log_change(action: str, actor: str, sort_key: str) -> None:
    print(
        json.dumps(
            {"level": "INFO", "source": "add_reel", "message": "reel_changed", "action": action,
             "actor": actor, "sort_key": sort_key}
        ),
        file=sys.stderr,
    )


def read_entries(args: argparse.Namespace) -> list[tuple[str, str | None, str | None]]:
    """(link, author, title) for the command line link and every line of --file."""
    entries: list[tuple[str, str | None, str | None]] = []
    if args.link:
        entries.append((args.link, args.author, args.title))
    if args.file:
        for line in Path(args.file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            link, _, rest = line.partition("|")
            author, _, title = rest.partition("|")
            entries.append((link.strip(), author.strip() or None, title.strip() or None))
    return entries


def _add_one(link_text, author, title, *, store, check, actor, now, out, tally) -> None:
    try:
        link = reel_instagram.parse_link(link_text)
        user_name = reel_instagram.normalize_user_name(author) if author else None
    except reel_instagram.LinkError as exc:
        tally.rejected += 1
        print(f"rejected {link_text}: {exc}", file=out)
        return
    key = reel_instagram.sort_key(link.shortcode)
    if store.get(key) is not None:
        tally.skipped += 1
        print(f"skipped {link_text}: already in the table ({key})", file=out)
        return
    verdict = check(link.shortcode)
    if verdict.outcome == reel_instagram.NO_ANSWER:
        tally.failed += 1
        print(f"could not check {link_text}: {verdict.detail}. Nothing was added; try again later.", file=out)
        return
    if verdict.outcome != reel_instagram.OK:
        tally.rejected += 1
        print(f"rejected {link_text}: {verdict.detail}", file=out)
        return
    record = reel_instagram.build_instagram_record(
        link, title=title, user_name=user_name, added_by=actor, now=now
    )
    if not store.add_new(record):
        tally.skipped += 1
        print(f"skipped {link_text}: added by someone else a moment ago ({key})", file=out)
        return
    tally.done += 1
    _log_change("add", actor, key)
    print(f"added {record['permalink']} ({record['title']} by {record['author_name']})", file=out)


def _remove_one(link_text, *, store, actor, out, tally) -> None:
    try:
        link = reel_instagram.parse_link(link_text)
    except reel_instagram.LinkError as exc:
        tally.rejected += 1
        print(f"rejected {link_text}: {exc}", file=out)
        return
    key = reel_instagram.sort_key(link.shortcode)
    if store.get(key) is None:
        tally.skipped += 1
        print(f"skipped {link_text}: not in the table ({key})", file=out)
        return
    store.delete(key)
    tally.done += 1
    _log_change("remove", actor, key)
    print(f"removed {key}", file=out)


def run(
    argv: list[str],
    *,
    store: reel_store.ReelStore,
    fetch_response: Callable[[str], tuple[int, bytes]],
    actor: str,
    now: datetime,
    out: TextIO,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.link and not args.file:
        parser.error("give a link, or --file <links.txt>")
    if args.remove and (args.title or args.author):
        parser.error("--title and --author only apply when adding")
    try:
        entries = read_entries(args)
    except OSError as exc:
        print(f"error: cannot read {args.file}: {exc}", file=sys.stderr)
        return 1
    tally = Tally()
    asked = []

    def check(shortcode: str) -> reel_instagram.Verdict:
        if asked:
            sleep(PAUSE_BETWEEN_CHECKS_SECONDS)
        asked.append(shortcode)
        return reel_instagram.check_embed(shortcode, fetch_response)

    for link_text, author, title in entries:
        if args.remove:
            _remove_one(link_text, store=store, actor=actor, out=out, tally=tally)
            continue
        _add_one(link_text, author, title, store=store, check=check, actor=actor, now=now, out=out, tally=tally)
    print(tally.summary("removed" if args.remove else "added"), file=out)
    return 0 if tally.rejected == 0 and tally.failed == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("link", nargs="?", help="a public instagram.com/reel/<id> or /p/<id> link")
    parser.add_argument("--file", help="a text file with one link per line")
    parser.add_argument("--remove", action="store_true", help="delete the reel(s) instead of adding")
    parser.add_argument("--title", help="shown in the app (oEmbed gives none); default 'Instagram reel'")
    parser.add_argument("--author", help="Instagram user name of the creator, for example @someone")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "eu-central-1"))
    parser.add_argument("--reels-table", default=DEFAULT_REELS_TABLE)
    return parser


def main(argv: list[str]) -> int:
    import boto3

    args = build_parser().parse_args(argv)
    session = boto3.Session(region_name=args.region)
    identity = session.client("sts").get_caller_identity()
    print(f"account {identity['Account']} region {args.region} as {identity['Arn']}", file=sys.stderr)
    store = reel_store.ReelStore(session.resource("dynamodb").Table(args.reels_table))
    return run(
        argv,
        store=store,
        fetch_response=safe_fetch.build_fetch_response(user_agent=reel_instagram.USER_AGENT),
        actor=identity["Arn"],
        now=datetime.now(timezone.utc),
        out=sys.stdout,
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
