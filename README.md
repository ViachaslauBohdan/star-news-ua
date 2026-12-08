# UA Stars Money Bot

## Dual Telegram Publishing Pipelines

Two independent, Ukrainian-language Telegram publishing pipelines share one Python codebase:

- **UA Stars** (`@uastarsnews`) covers Ukrainian entertainment: public figures, music, concerts, showbiz and social-media stories.
- **TOPNEWS UA** (`@topnewsuaUKR`) covers Ukrainian and international general news.

Each profile has its own durable PostgreSQL database and publication queue. The system collects source items, checks freshness and relevance, deduplicates stories, formats a concise Telegram post, and publishes from the oldest eligible queue entry. The current production scheduler is GitHub Actions; OpenAI rewriting is off, so routine publishing does not incur model costs.

## At A Glance

| Area | Implementation |
| --- | --- |
| Runtime | Python 3.12, asyncio orchestration, bounded concurrent source fetches |
| Sources | RSS, selector-based HTML and event-listing adapters |
| Persistence | SQLite for local development; PostgreSQL for hosted queues |
| Delivery | Telegram Bot API, HTML-safe copy and image-to-text fallback |
| Scheduling | cron-job.org triggers the GitHub Actions workflow every five minutes (workflow_dispatch API); one oldest queued post per profile per run |
| Quality controls | Freshness window, entity relevance, exact and fuzzy deduplication, source diagnostics |
| Tests | Pytest suite covering formatting, filtering, deduplication, source parsing, queues and publishing |

## System Design

```mermaid
flowchart TB
    scheduler[cron-job.org → GitHub Actions<br/>every 5 minutes]
    code[Shared Python codebase]
    scheduler --> stars_job
    scheduler --> news_job
    stars_job[UA Stars job<br/>APP_PROFILE=stars]
    news_job[TOPNEWS UA job<br/>APP_PROFILE=news]
    stars_job --> code
    news_job --> code

    code --> stars_sources[Stars sources<br/>RSS / HTML / events]
    code --> news_sources[News sources<br/>RSS / HTML / optional broadcasters]
    stars_sources --> stars_pipeline
    news_sources --> news_pipeline

    stars_pipeline[Fetch concurrently<br/>normalize · freshness · relevance · deduplicate]
    news_pipeline[Fetch concurrently<br/>normalize · freshness · relevance · deduplicate]
    stars_pipeline --> stars_queue[(Stars PostgreSQL<br/>READY queue)]
    news_pipeline --> news_queue[(TOPNEWS PostgreSQL<br/>READY queue)]
    stars_queue --> stars_publish[Publish oldest READY item]
    news_queue --> news_publish[Publish oldest READY item]
    stars_publish --> stars_channel[@uastarsnews]
    news_publish --> news_channel[@topnewsuaUKR]

    stars_pipeline -. per-source results .-> diagnostics[Source health diagnostics]
    news_pipeline -. per-source results .-> diagnostics
```

The two scheduled jobs share application code but not state. `stars` writes to the stars database; `news` writes to the TOPNEWS database. A profile's scheduled run first publishes one previously queued item, then scans and appends newer discoveries. A backlog is not discarded when a run ends: later runs continue from the oldest remaining item. Queue ordering is insertion order, so newer discoveries cannot jump ahead of older READY items.

Source HTTP requests run concurrently with a configurable upper bound (`SOURCE_FETCH_CONCURRENCY`, default `4`). Results are processed in configured source-priority order. Article pages are fetched only to enrich a small number of listings per source, avoiding dozens of slow retries for metadata that feeds or listing cards already provide. Source-level and article-metadata failures are recorded separately.

## Repository Layout

```text
app/
  config.py                 Validated environment settings
  constants.py              Default source and tracked-entity catalogs
  db.py                     SQLite/PostgreSQL persistence and queue queries
  main.py                   CLI entry point
  sources/                  RSS, HTML, ticket and social-source adapters
  services/                 Collection, relevance, dedup, rewrite and publish pipeline
  telegram/                 Telegram Bot API integration
  utils/                    Dates, URLs, text and hashing helpers
tests/                      Offline unit and integration tests
.github/workflows/cron.yml  Independent scheduled jobs for both profiles
sql/schema_postgres.sql     PostgreSQL schema bootstrap
scripts/                    Local cron and database bootstrap helpers
```

## Run Locally

Python 3.12 is recommended.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Configure `.env` for the Stars profile. To run TOPNEWS locally, create an ignored `.env.news` overlay with `APP_PROFILE=news`, `CONTENT_SCOPE=ukraine_news`, `TELEGRAM_CHANNEL_ID=@topnewsuaUKR`, and a separate `DB_PATH` such as `data/news.db`.

Initialize and run a profile:

```bash
python -m app.main init-db
python -m app.main scan-once
python -m app.main summary
```

Run the news profile by loading `.env` first and applying the `.env.news` overrides:

```bash
python -m app.main --env-file .env.news init-db
python -m app.main --env-file .env.news scan-once
python -m app.main --env-file .env.news summary
```

Useful one-shot operations:

```bash
python -m app.main scan-only     # collect and queue; do not publish
python -m app.main publish-one   # publish at most the oldest queued post
python -m app.main run           # long-lived local worker
python -m app.main source-health # recent per-source outcomes
```

`MAX_PUBLISH_PER_RUN` limits each queue-drain pass in `scan-once`; the workflow uses `publish-one` so its scheduled publishing step always handles at most one item. `scan-only` is suitable for validating collection without sending to a channel. Keep `DRY_RUN=true` and `AUTO_PUBLISH=false` during local setup until credentials and source behavior are verified.

## Configuration

Settings are loaded from `.env`; `--env-file PATH` overlays that file. Environment variables take precedence. See [.env.example](.env.example) for the full default set.

| Variable | Purpose |
| --- | --- |
| `APP_PROFILE` | `stars` or `news`; selects profile-specific source seeding |
| `CONTENT_SCOPE` | `stars` or `ukraine_news`; selects editorial filtering and formatting |
| `TELEGRAM_BOT_TOKEN` | Bot credential; keep it in a secret manager |
| `TELEGRAM_CHANNEL_ID` | Destination channel, e.g. `@uastarsnews` |
| `DATABASE_URL` | Optional PostgreSQL connection; empty uses `DB_PATH` SQLite |
| `DB_PATH` | Local database file, isolated per profile |
| `AUTO_PUBLISH` / `DRY_RUN` | Delivery controls; use dry-run while validating |
| `MAX_ITEM_AGE_HOURS` | Rejects stale material; concert/event listings are exempt |
| `REQUIRE_PUBLISHED_AT_FOR_FRESHNESS` | Optionally reject items with no trustworthy publication date |
| `RELEVANCE_THRESHOLD` | Minimum relevance score for queue eligibility |
| `FUZZY_DUP_THRESHOLD` | Similarity threshold for near-duplicate detection |
| `SOURCE_FETCH_CONCURRENCY` | Maximum simultaneous source fetches, range 1–8 |
| `HTTP_TIMEOUT_SECONDS` | Per-request timeout before retry handling |
| `MAX_PUBLISH_PER_RUN` | Batch size per queue-drain pass; the scheduled workflow uses `publish-one` for one item per run |
| `DELAYED_PUBLISH_SECONDS` | Spacing between posts in a multi-post local/long-lived run; the scheduled workflow publishes one per invocation |
| `ENABLE_TELETHON_SOURCES` | Includes optional broadcaster/public-service sources for TOPNEWS |
| `ENABLE_OPENAI` | Optional AI rewrite; disabled in the no-API-cost deployment |

Do not commit `.env`, `.env.news`, database files, bot tokens, database URLs, or provider credentials. The repository's `.gitignore` excludes environment files and local databases.

## Sources And Editorial Scope

The Stars profile seeds entertainment and concert sources, including TSN Glamur, UNIAN Lite Stars, Oboz Show, NV Life, Tabloid Pravda, RBC Ukraine Lite, ICTV Fakty Entertainment and ticket/event listings. TOPNEWS seeds a separate set of Ukrainian news portals including Ukrainska Pravda, Suspilne, TSN, UNIAN, RBC Ukraine, NV, Liga, Hromadske, BBC Ukraine, Ukrinform and others. Optional TV/broadcaster sources can be enabled for the news profile with `ENABLE_TELETHON_SOURCES=true`.

External sites can rate-limit, change markup or become unavailable. One source failure does not invalidate items fetched from other sources. Each completed scan logs per-source fetched counts, duration and failures; source-health snapshots are written next to the selected database under `data/monitoring/`.

Sources should be used in accordance with their terms and applicable laws. Social integrations are opt-in and require a compliant provider feed or exported data; the project does not scrape private accounts or bypass login controls.

## Telegram Publishing

Posts are written in Ukrainian. TOPNEWS uses its general-news format with a bold headline, a factual and compact context line when the source provides one, the linked TOPNEWS UA footer, and a source link. If no useful context is available, the formatter avoids generic filler. The entertainment profile uses its own short, emotion-forward format; political-news formatting does not leak into that profile.

Formatting escapes source-controlled HTML values. When an article/card image is available, the bot publishes it with the post; if Telegram cannot fetch the image, delivery falls back to a text post. Exact URL/fingerprint checks and fuzzy title matching prevent repeated stories from entering the queue.

## Production: GitHub Actions + Supabase

The production workflow is [`.github/workflows/cron.yml`](.github/workflows/cron.yml). It runs two independent jobs every five minutes and supports manual dispatch:

1. Initialize that profile's PostgreSQL schema and seed defaults.
2. Publish at most one oldest queued item.
3. Fetch enabled sources and append eligible new stories to that profile's queue.

Create two separate Supabase PostgreSQL projects (or equivalent databases) so profile state and queues remain isolated. Store connection URLs as GitHub Actions repository secrets:

- `DATABASE_URL_STARS`
- `SUPABASE_NEWS_DATABASE_URL`

Create the GitHub Actions environment named `ua stars` and add `TELEGRAM_BOT_TOKEN` there. The workflow directs the posts to `@uastarsnews` and `@topnewsuaUKR`; the bot must have posting rights in both channels. The Supabase Data API is not needed for this worker; database access uses PostgreSQL.

To verify the setup, open **Actions → Telegram news bot → Run workflow**. Inspect both job logs for successful database initialization, queue handling and `source_breakdown` output. Partial source failures are visible in logs and monitoring; they should be distinguished from database, Telegram or whole-job failures.

This is a low-cost scheduled system, not an always-on service-level guarantee. GitHub may delay scheduled events, especially for public repositories during periods of high load. Each successful run processes one queued post per profile, so a backlog drains over subsequent runs while new discoveries are appended behind older items. GitHub Actions schedules have a minimum interval and should not be treated as real-time news delivery.

## Monitoring And Troubleshooting

- **See profile totals:** `python -m app.main summary` (add `--env-file .env.news` for TOPNEWS).
- **Inspect source fetches:** review workflow logs for `source_scan_completed`, `source_fetch_failed`, and `article_metadata_fetch_failed`.
- **Inspect recent health:** run `python -m app.main source-health` (add `--env-file .env.news` for TOPNEWS). Per-source counts, duration and failures are stored in the profile database. Local JSON snapshots under `data/monitoring/` are convenient exports, not the durable record.
- **No Telegram post:** check `AUTO_PUBLISH`, `DRY_RUN`, the target channel, token validity, bot channel permissions and whether the queue contains READY items.
- **Many source errors:** check HTTP status, site markup changes, rate limits and `HTTP_TIMEOUT_SECONDS`; optionally lower `SOURCE_FETCH_CONCURRENCY` to reduce load.
- **Stale story rejected:** verify the source publication date and `MAX_ITEM_AGE_HOURS`; concerts are intentionally treated as future events rather than ordinary news.
- **Queue is growing:** inspect posting cadence and backlog size. A 5-minute scheduler is paced for steady publishing; do not drop READY items to hide backlog.

## Development And Tests

Install dependencies and run the offline suite:

```bash
python -m pip install -r requirements.txt
PYTHONPATH="$PWD" python -m pytest -q
python -m compileall -q app tests
```

Tests use temporary databases and mocked source/Telegram responses. They do not publish messages or require production credentials. GitHub Actions runs the suite and bytecode compilation on pushes and pull requests. Keep source parsers resilient to missing fields and test representative HTML/feed fixtures when adding an adapter.

### Adding A Source

1. Add a focused adapter or `SourceConfig` under `app/sources/`.
2. Register the factory in `SourceRunner._build_sources()` and seed the source with the correct profile group in `app/constants.py`.
3. Keep selectors narrow, set a sensible item limit, and avoid article-page fan-out. Use `metadata_fetch_limit` only when listing/feed metadata is insufficient.
4. Add offline parser tests and run the full suite.

## Security And Operations

- Use GitHub Secrets/Environments for Telegram and PostgreSQL credentials; never paste secret values into logs or commits.
- Keep database projects separate between profiles and restrict database permissions to the worker's needs.
- Pin production dependencies in `requirements.txt` and review upgrades with tests.
- The workflow uses a per-profile GitHub concurrency group to avoid overlapping scheduled jobs for the same queue.
- Review external source failures and editorial output regularly; automated relevance and deduplication reduce noise but do not replace editorial oversight.
