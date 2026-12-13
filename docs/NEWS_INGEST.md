# News ingest (phase 16, story 16.F5.1)

The `knotify-news-ingest-<env>` Lambda reads the publisher feeds listed in
`infrastructure/src/functions/news_ingest/news_feeds.json` and stores the newest
articles in the `NewsArticles` DynamoDB table. `GET /v1/news` (story 16.F5.2)
serves them to the app.

## Schedule

Every `news_refresh_rate` (Terraform variable, default `1 hour`). Not VPC-attached.

## What is stored

Per article: title, plain-text snippet (200 characters at most), source name,
article URL, one image URL, published time. Never the article body. Items older
than 7 days are skipped, future dates are set to now, a missing date counts as now,
and each URL is stored once per category.

| Attribute | Notes |
|---|---|
| `category` (key) | `kashmir` or `international` |
| `sort_key` (key) | `2026-12-13T10:15:00Z#<32 hex of sha256(url)>`; descending query = newest first |
| `id` | the URL hash (same as the part after `#`) |
| `title`, `snippet`, `source`, `url`, `published_at` | `published_at` is `YYYY-MM-DDTHH:MM:SSZ` |
| `image_url` | absent when no image was found |
| `ttl` | epoch seconds, published time + 7 days (DynamoDB removes rows up to ~48 h late, so readers filter on `published_at`) |

Image order: feed media tag (largest), enclosure, first `<img>` in the feed text, then
the article page's `og:image` (fetched once, when the article is new).

## Changing the feed list

Edit `news_feeds.json` (fields `name`, `url`, `category`, `enabled`) and merge. The
file is validated at every run and by the unit tests: https only, known category,
unique names and URLs. A feed that is `enabled` gets a CloudWatch alarm
`knotify-news-ingest-<env>-feed-<name>` that fires when none of its 10 newest items
is at most 7 days old for 24 hourly runs in a row (this is what catches a feed that
silently died, like CNN's since 2023). Disabled feeds are listed but never fetched
and have no alarm. Do not disguise the client to get past a 403: the User-Agent is
`KnotifyNewsIngest/1.0 (feed reader for the Knotify app)`.

## Safety rules (all enforced in `safe_fetch.py`)

https only, default port, no credentials in the URL; the host must resolve to
public addresses only (private, loopback, link-local and carrier-grade ranges are
refused, also after every redirect, and the connection goes to the address that
was checked); 5 s socket timeout, 15 s per request, 2 MB limit (also after gzip);
feeds that declare XML entities are refused; all HTML is stripped from titles and
snippets.

## Metrics and logs

One CloudWatch Embedded Metric line per feed and run, namespace `Knotify/News`,
dimension `FeedName`: `ItemsUsable` (usable items in the feed's 10 newest) and
`FetchFailed` (0 or 1). Logs are JSON lines with `level`, `source`, `message`.

## Manual run

`aws lambda invoke --function-name knotify-news-ingest-dev --payload '{}' out.json`
