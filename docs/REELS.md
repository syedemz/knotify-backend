# Reels (phase 16, story 16.F6.1: YouTube Shorts)

The `knotify-reels-ingest-<env>` Lambda keeps the `Reels` DynamoDB table filled with
YouTube Shorts from a list of channels that the owner manages **without any deploy**.
`GET /v1/reels` (story 16.F6.2, Lambda `knotify-reels-reader-<env>`, contract in
`docs/architecture/api-phase-16.md`) serves them to the app, and story 16.F6.3 adds
hand-picked Instagram reels to the same table. The app never searches YouTube and never
holds a channel list.

## The pieces

| Piece | What it is |
|---|---|
| `ReelChannels` table | One row per channel: `channel_id` (key), `handle`, `name`, `category` (free text), `status` (`active` / `disabled` / `candidate` / `rejected`), `added_at`, `added_by`, `last_ingested_at`, `last_error`, and for candidates `subscriber_count`, `recent_shorts`, `sample_titles`, `found_via`. |
| `Reels` table | Key `feed` = `kashmir`, sort key `<source>#<external_id>`. YouTube items: `permalink`, `title`, `author_name`, `author_url`, `channel_id`, `published_at`, `duration_seconds`, `stored_at`, `ttl`. No view counts or other statistics are stored. |
| Lambda `knotify-reels-ingest-<env>` | One function, three tasks (below). Outside the VPC, 300 s, 256 MB. |
| `scripts/manage_channels.py` | Add, disable, enable, remove, list, approve, reject, import. |
| `scripts/run_reels_ingest.py` | Run a task now instead of waiting for the schedule. |
| Secret `knotify/<env>/youtube-api-key` | The YouTube Data API key. Created by the owner, never by Terraform. |

## Tasks and schedules

| Task | When (default) | What it does |
|---|---|---|
| `ingest` | every 3 hours (`reels_ingest_rate` Terraform variable) | Reads the `ReelChannels` table, then for every `active` channel the newest 10 entries of its Shorts-only playlist (`UUSH` + the channel id without `UC`; works but is undocumented). If that playlist is missing it reads the normal uploads playlist and keeps only videos of 180 s or less whose `youtube.com/shorts/<id>` address does not redirect to `/watch`. New videos go through `videos.list` (50 per call), which drops private, unprocessed, live, not embeddable, made-for-kids, age-restricted, India-blocked and over-180-second videos. |
| `recheck` | daily 03:30 UTC | Looks up every stored YouTube video again and deletes those that are gone or no longer qualify, and all videos of channels that are no longer `active`. If the API cannot be reached nothing is deleted. |
| `discover` | daily 02:30 UTC | Runs the searches in `reel_search_terms.json` (at most 40 a day, strict safe search, region IN, last 30 days) and writes every channel not yet in `ReelChannels` as a `candidate`. Found videos are never stored or shown. |

YouTube items expire after 14 days (`ttl` = stored time + 14 days), well inside YouTube's
30-day limit for stored API data. A Short that is still among a channel's newest 10 is
stored again on the next run. DynamoDB deletes expired rows up to about 48 hours late, so
readers must also check `ttl`.

## Owner setup (once per environment)

1. Put the API key in Secrets Manager. The name must be exactly `knotify/dev/youtube-api-key`
   (or `knotify/prod/youtube-api-key`, or whatever `youtube_api_key_secret_name` says):

   ```
   aws secretsmanager create-secret --name knotify/prod/youtube-api-key --secret-string "<the key>"
   ```

   The value is either the plain key or JSON like `{"api_key": "<the key>"}`. Restrict the
   key in Google Cloud to the YouTube Data API v3. The function reads it at run time; it is
   never in code, tfvars, state or logs, and requests carry it in the `X-Goog-Api-Key`
   header, not in the URL.
2. After the first deploy, load the 100 approved channels (they all become `active`):

   ```
   python scripts/manage_channels.py import questions/reel_channels_seed.json
   ```

   The first line printed names the AWS account and identity, so check it is the
   environment you mean. The import is safe to repeat: channels already in the table are
   skipped.
3. Run the first ingest now: `python scripts/run_reels_ingest.py` (add `--env prod` for prod).

## Managing channels (no deploy, no app release)

AWS credentials with access to the `ReelChannels` table are needed (`AWS_PROFILE` picks the
environment). `add` also needs read access to the key secret, or `YOUTUBE_API_KEY` in the
environment.

```
python scripts/manage_channels.py add @handle --category "Food"    # resolves the id (1 quota unit); refuses unknown handles and duplicates
python scripts/manage_channels.py disable @handle                  # stop ingesting; stored videos go at the next recheck
python scripts/manage_channels.py enable @handle
python scripts/manage_channels.py remove @handle                   # delete the row; a later discovery may suggest it again
python scripts/manage_channels.py list [--status candidate]        # candidates are listed newest first, with subscribers, recent Shorts and sample titles
python scripts/manage_channels.py approve @handle [--category X]   # candidate -> active (needs a category while it is "uncategorized")
python scripts/manage_channels.py reject @handle                   # never ingested, never suggested again
python scripts/manage_channels.py import <file.json>
```

Categories are free text: a new genre is just a new value. A change takes effect at the next
ingest. To see it within minutes run `python scripts/run_reels_ingest.py`, or without the
script:

```
aws lambda invoke --function-name knotify-reels-ingest-dev --payload '{"task":"ingest"}' \
    --cli-binary-format raw-in-base64-out out.json
```

Every change records who made it: the row gets `last_changed_by` (the IAM identity),
`last_changed_at` and `last_change`, and the script writes one JSON line to stderr. `add`,
`import` and discovery also store `added_by`. A removed row is gone, so for `remove` the
stderr line is the record.

Discovered channels are only ever suggestions. Kashmir is a conflict topic and unreviewed
search results could put violent or political clips in a matrimonial app, so nothing a
search finds is shown until you run `approve`. `rejected` channels stay in the table so they
are never suggested again.

The import file is a JSON list of `{channel_id, handle, name, category, enabled}`; `enabled:
true` imports as `active`, `false` as `disabled`. A mistake anywhere stops the import before
anything is written.

## Quota

YouTube's free quota is 10,000 units a day. The function counts what it spends (the API
gives no way to read the remaining quota) and writes it as the `QuotaUnitsUsed` metric.

| Call | Units | Used by |
|---|---|---|
| `playlistItems.list`, `videos.list`, `channels.list` | 1 | ingest (one per channel plus one per 50 new videos), recheck (one per 50 stored videos), `add`, discovery (profiles and Shorts counts of up to 50 candidates) |
| `search.list` | 100 | discovery, 40 searches = 4,000 |

About 800 units a day for 100 channels at the 3-hour rate, plus 4,000 for discovery and
a few dozen for the recheck. If the API answers 403 (key refused or quota spent) the run
stops at once and fails, so the errors alarm fires instead of units being wasted.

## Alarms (CloudWatch, in the `knotify-reels-ingest-<env>-` family)

| Alarm | Fires when |
|---|---|
| `-errors` | a run crashed, timed out, or YouTube refused the key or quota |
| `-quota-70-percent` | 7,000 units spent in one UTC day (YouTube's day resets at midnight Pacific, so treat this as a warning) |
| `-no-videos-seen` | no video at all was seen in any playlist for 24 hours (or no data arrived) |
| `-channels-failing` | 10 or more channels failed in an ingest run, twice in a row. One dead channel is normal: see `last_error` in `manage_channels.py list` |

There is no notification target in the project yet; the alarms are visible in CloudWatch.

## Safety rules

The function fetches only through `src/shared/safe_fetch.py` (shared with the news ingest):
https only, the host must resolve to public addresses and the connection is pinned to the
checked address, redirects are re-checked, 5 s socket and 15 s total timeouts, 2 MB cap even
after gzip, and an honest User-Agent (`KnotifyReelsIngest/1.0`). The only hosts it talks to
are `www.googleapis.com` and `www.youtube.com`.

## Switching a source off (no app release)

`GET /v1/reels` serves the sources listed in the Terraform variable `reels_enabled_sources`
(default `["youtube", "instagram"]`, at least one). To stop serving one, remove it from the
list in the environment's `terraform.tfvars` and apply. The reels stay in the table; the app
just stops receiving them, within the 5-minute cache of the reader Lambda. Add the source back
to bring them back.
