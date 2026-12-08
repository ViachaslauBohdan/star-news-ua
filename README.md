# UA Stars Money Bot

UA Stars Money Bot is a Telegram-first media engine for Ukrainian celebrities, singers, public figures, and entertainment news. It scans selected sources, filters for tracked stars, removes duplicate stories, rewrites relevant items into short Telegram posts, and publishes them in dry-run, admin-review, or auto-publish mode.

The product is designed around monetization from day one: category tagging, source performance, artist frequency, posting cadence, future engagement metrics, sponsored post support, affiliate ticket links, and ad-slot insertion hooks.

## What It Does

- Monitors entertainment/news websites by RSS or HTML scraping.
- Detects stories about a tracked Ukrainian entertainment figure list.
- Normalizes title, URL, source, date, snippet/body preview, matched people, and category.
- Blocks exact duplicates with canonical URLs and fingerprints.
- Blocks near-duplicates with RapidFuzz title similarity.
- Rewrites stories into Telegram-ready Ukrainian posts by default.
- Uses OpenAI when enabled, with a safe template fallback when disabled.
- Publishes to Telegram with HTML formatting and an optional source button.
- Stores analytics for discovered, relevant, and published content.

## Project Structure

```text
ua-stars-money-bot/
  app/
    main.py
    config.py
    logging_config.py
    models.py
    db.py
    prompts.py
    constants.py
    sources/
    services/
    telegram/
    utils/
  data/
  tests/
  .env.example
  requirements.txt
  README.md
```

## Setup

Use Python 3.12.

```bash
cd ua-stars-money-bot
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m app.main init-db
```

Edit `.env` with your Telegram bot token and target chats.

## Environment Variables

- `TELEGRAM_BOT_TOKEN`: Bot token from BotFather.
- `TELEGRAM_CHANNEL_ID`: Public channel or chat ID for auto-publishing.
- `TELEGRAM_ADMIN_CHAT_ID`: Admin chat for review drafts.
- `OPENAI_API_KEY`: Optional key for AI rewriting.
- `APP_PROFILE`: `stars` for the entertainment channel, `news` for a separate general UA news aggregator.
- `CONTENT_SCOPE`: `stars` for entertainment-only filtering, `ukraine_news` for the broad news profile.
- `APP_LANGUAGE`: `uk` by default. Posts should stay Ukrainian-only.
- `DRY_RUN`: When `true`, no real Telegram messages are sent.
- `AUTO_PUBLISH`: When `true`, posts go directly to `TELEGRAM_CHANNEL_ID`.
- `PREVIEW_MODE`: Logs drafts without publishing or review sending.
- `ENABLE_OPENAI`: Enables OpenAI rewriting if an API key is present.
- `SCAN_INTERVAL_MINUTES`: Default `15`.
- `RELEVANCE_THRESHOLD`: Default `60`.
- `FUZZY_DUP_THRESHOLD`: Default `88`.
- `AD_SLOT_EVERY_N_POSTS`: Reserved monetization knob for ad placement cadence.
- `DELAYED_PUBLISH_SECONDS`: Minimum delay between posts in a long-lived worker. Scheduled GitHub runs publish at most one post each, so the workflow schedule controls spacing.
- `MAX_PUBLISH_PER_RUN`: Batch size for a long-lived worker. Scheduled publishing uses `publish-one` and always processes one oldest queued post.
- `ENABLE_INSTAGRAM`: Enables Instagram ingestion from a compliant provider feed or local JSON exports.
- `INSTAGRAM_EXPORT_DIR`: Folder for JSON exports. Default `data/social/instagram`.
- `INSTAGRAM_FEED_URL`: Optional JSON endpoint from a provider/export pipeline.
- `INSTAGRAM_HANDLES_JSON`: JSON object mapping tracked entity names to Instagram handles.
- `DB_PATH`: Default `data/app.db`.
- `DATABASE_URL`: Optional PostgreSQL URL (recommended for Vercel/Supabase production).
- `CRON_SECRET`: Shared bearer token for `/api/cron` protection (`Authorization: Bearer <CRON_SECRET>`).
- `LOG_LEVEL`: Default `INFO`.

## Separate General News Channel

The stars channel and the broad news channel should run as separate profiles so politics/general news never leaks into the entertainment channel.

Local overlay already prepared:

```bash
python -m app.main --env-file .env.news init-db
python -m app.main --env-file .env.news scan-once
python -m app.main --env-file .env.news run
```

`.env.news` loads `.env` first, then overrides only the news profile values:

- `APP_PROFILE=news`
- `CONTENT_SCOPE=ukraine_news`
- `TELEGRAM_CHANNEL_ID=@topnewsuaUKR`
- `DB_PATH=data/news.db`

The news profile enables only sources marked as the general news group and writes to its own SQLite database.

Optional TV/telethon-adjacent sources can be enabled for TOPNEWS with:

```env
ENABLE_TELETHON_SOURCES=true
```

This adds lower-priority sources such as ICTV Fakty, 1+1/TSN main news, Rada, Dim/UATV, Freedom/UATV, We Ukraine, and Podrobnosti. They are intentionally separated from the default portal list so they can be disabled quickly if they become duplicate-heavy or slower than the primary web-native sources.

## Running Locally

Initialize the database and seed default sources/entities:

```bash
python -m app.main init-db
```

Run one scan:

```bash
python -m app.main scan-once
```

Run one scan for the separate news aggregator:

```bash
python -m app.main --env-file .env.news scan-once
```

Run continuously:

```bash
python -m app.main run
```

Print an admin analytics summary:

```bash
python -m app.main summary
```

## Source Pipeline

Every source adapter exposes:

```python
fetch_items() -> list[RawItem]
```

The current adapters are:

- `TSN Glamur`
- `UNIAN Lite Stars`
- `Oboz Show`
- `Lux FM Stars`
- `Viva Stars`
- `Concert.ua Concerts`
- `Karabas Concerts`
- `Kontramarka Concerts`
- `TicketsBox Events`
- `ICTV Fakty Entertainment`
- `Novyny LIVE Showbiz`
- `RBC Ukraine Lite`
- `Clutch Showbiz`
- `Glavred Stars`
- `1plus1 Star Life`
- `1plus1 Show`
- `Tabloid Pravda`
- `NV Life Celebrities`
- `Insider UA`
- `UKR.NET Show Business`
- `Novyny LIVE Stars`
- `Zirky Showbiz`
- `Odna Hvylyna Showbiz`

RSS support is implemented in `app/sources/rss_source.py`. Selector-based HTML support is implemented in `app/sources/html_source.py`. Ticket marketplaces use `app/sources/ticket_source.py`, which scans event-like links and marks matched items as `concerts`.

Site-specific files only define the base URL and selectors, so parser changes stay isolated.

Future social source stubs live in `app/sources/social_stubs.py` for Instagram, YouTube, and TikTok. They intentionally return no items until a compliant API/export integration is added.

Instagram can be enabled without login scraping by setting `ENABLE_INSTAGRAM=true` and providing either local JSON exports or a provider JSON endpoint. Example export:

```json
[
  {
    "username": "jamalajaaa",
    "caption": "Новий закулісний момент зі зйомок.",
    "shortcode": "ABC123",
    "timestamp": "2026-04-19T13:00:00+00:00"
  }
]
```

Example handle mapping:

```env
INSTAGRAM_HANDLES_JSON={"Jamala":"jamalajaaa","Tina Karol":"tina_karol"}
```

If one source fails, it logs a warning and the rest of the pipeline continues.

Sources include scoring fields:

- `priority`: scan order and monetization importance
- `credibility_score`: editorial trust level
- `entertainment_bias_score`: how focused the source is on showbiz content

## Relevance And Categories

The relevance engine checks the title, snippet, and body against active tracked entities and aliases. It assigns:

- matched celebrities
- main celebrity
- category
- relevance score from 0 to 100

Categories include:

- `scandal`
- `relationships`
- `money`
- `concerts`
- `lifestyle`
- `interviews`
- `social`
- `releases`
- `charity`
- `tv`
- `other`

Only items above `RELEVANCE_THRESHOLD` are eligible for publishing.

Each discovered item also stores `primary_entity`, `relevance_score`, `relevance_explanation`, `is_primary_story`, and `duplicate_group_id` for review, analytics, and future dashboard workflows.

## Tracked Artists

The default tracked list includes Jerry Heil, alyona alyona, DOROFEEVA, Tina Karol, Anna Trincher, KOLA, FIЇNKA, Olya Polyakova, Zlata Ognevich, MAMARIKA, YAKTAK, Artem Pivovarov, MÉLOVIN, SKOFKA, Kalush Orchestra, Okean Elzy, Klavdia Petrivna, MONATIK, Max Barskih, NK, Ivan NAVI, Wellboy, Parfeniuk, SadSvit, DOVI, Iryna Bilyk, Verka Serduchka, Sofia Rotaru, The Hardkiss, Antytila, and KAZKA.

Aliases cover Ukrainian, Russian, and Latin transliteration variants where practical.

## Duplicate Detection

There are two levels:

1. Exact duplicate detection by canonical URL and stable fingerprint.
2. Near-duplicate detection by normalized title similarity with RapidFuzz.

The fingerprint is derived from source, normalized title, and canonical URL. The fuzzy threshold is controlled by `FUZZY_DUP_THRESHOLD`.

## Telegram Publishing

The publisher supports:

- dry-run mode
- preview mode
- admin review mode
- auto-publish mode
- ad-slot insertion after every configured number of organic posts
- HTML-safe Telegram formatting
- source attribution
- inline "Більше в джерелі" button
- image-aware publishing: when a source provides an article/card image URL, Telegram sends a photo with the post as caption and falls back to text otherwise
- message length guardrails

Default Telegram template:

```text
🔥 {hook}

{text body}

Джерело: {source}
Читати: {url}

#artist #category
```

When `AUTO_PUBLISH=false`, drafts are sent to `TELEGRAM_ADMIN_CHAT_ID` if configured. When `AUTO_PUBLISH=true`, posts go to `TELEGRAM_CHANNEL_ID`.

## AI Rewriting

Two modes are supported:

- OpenAI mode with `ENABLE_OPENAI=true` and `OPENAI_API_KEY`.
- Fallback template rewrite with no external AI dependency.

Editorial rules:

- preserve facts
- do not fabricate claims or quotes
- label uncertainty softly
- avoid defamatory wording
- attribute the source
- keep the tone punchy but safe

## Adding A New Source

For a selector-based page, add a file under `app/sources/`:

```python
from app.sources.base import SourceConfig
from app.sources.html_source import HTMLSource

def make_source(timeout: int, user_agent: str) -> HTMLSource:
    return HTMLSource(
        SourceConfig(
            name="New Source",
            base_url="https://example.com/stars",
            selectors={
                "article": "article, .news-card",
                "title": "a, h2, h3",
                "link": "a",
                "snippet": "p, .excerpt",
            },
        ),
        timeout=timeout,
        user_agent=user_agent,
    )
```

Then insert it into the `sources` table and add the factory mapping in `SourceRunner._build_sources()`.

## Adding A Tracked Artist

Use SQLite or add to `DEFAULT_TRACKED_ENTITIES` in `app/constants.py`.

Database fields:

- `name`
- `entity_type`
- `aliases_json`
- `is_active`

Example alias list:

```json
["Tina Karol", "Тіна Кароль", "Тина Кароль"]
```

## Running On A VPS

Install Python 3.12, clone or copy the project, configure `.env`, then run it under systemd.

Example service:

```ini
[Unit]
Description=UA Stars Money Bot
After=network.target

[Service]
WorkingDirectory=/opt/ua-stars-money-bot
ExecStart=/opt/ua-stars-money-bot/.venv/bin/python -m app.main run
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

## Running On Local Cron (macOS/Linux)

Use this mode when you keep the bot on your own host and want periodic one-shot scans.

1) Ensure virtualenv and env files exist (`.env` for stars, optional `.env.news` for news):

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2) Install cron entries:

```bash
chmod +x scripts/cron_run_profile.sh scripts/install_cron.sh
scripts/install_cron.sh
```

3) Schedule installed by default:

- stars profile: every `15` minutes
- news profile: every `15` minutes with `+7` minute offset (to avoid overlap)

4) Verify:

```bash
crontab -l
tail -f logs/cron-stars.log
tail -f logs/cron-news.log
```

`scripts/cron_run_profile.sh` uses a per-profile lock directory in `data/locks/` so overlapping cron ticks skip safely instead of running twice in parallel.

## Running On Vercel Cron (Every 15 Minutes)

Use this mode for serverless scheduling and persistent cloud state.

1) Create a Supabase project (free/cheap tier with web dashboard) and copy the Postgres connection string.

2) Open Supabase SQL Editor and run `sql/schema_postgres.sql` once to bootstrap tables.

Quick local alternative (same result, from terminal):

```bash
export DATABASE_URL='postgresql://...'
chmod +x scripts/bootstrap_supabase.sh
scripts/bootstrap_supabase.sh
```

This applies `sql/schema_postgres.sql` through `psql` and then runs `init-db` so default sources/entities are present for both profiles (`stars`, and `news` if `.env.news` exists).

3) In Vercel project environment variables, set:

- `DATABASE_URL` to the Supabase Postgres connection string
- `CRON_SECRET` to a long random value
- Telegram/OpenAI variables you already use (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`, etc.)
- strongly recommended for serverless: `DELAYED_PUBLISH_SECONDS=0`, `MAX_PUBLISH_PER_RUN=1` (or `2`)

4) Deploy with `vercel.json` included. The schedule/runtime are:

- `*/15 * * * *` on path `/api/cron`
- Python runtime pinned to `python3.12`
- function `maxDuration` set to `60` seconds

5) Vercel will call the serverless function in `api/cron.py`, which runs one `scan-once` cycle and writes state to Postgres.

6) Manual verification after deploy:

```bash
curl -i \
  -H "Authorization: Bearer <CRON_SECRET>" \
  https://<your-vercel-domain>/api/cron
```

Expected result:

- HTTP `200`
- JSON payload with `ok=true` and run counters (`scanned_sources`, `discovered_count`, `published_count`, `duration_ms`)

7) In Vercel logs confirm one scheduled run appears within the next 15 minutes.

Local smoke test (without Vercel runtime):

```bash
python -m app.main scan-once
```

Production notes:

- Keep `MAX_PUBLISH_PER_RUN` conservative to keep each publish wave short on serverless.
- If you keep `DELAYED_PUBLISH_SECONDS` high, a single run may approach Vercel timeout limits.
- Dedup uniqueness in the DB helps protect against occasional cron retries.

## Free GitHub Actions Deployment

The recommended $0 setup for this project uses the public GitHub repository for scheduled jobs and two free Supabase Postgres projects for durable queues. Separate databases keep the stars and general-news profiles isolated. GitHub-hosted Actions minutes are free for public repositories; Supabase Free projects can pause after a week of low activity, so this bot's scheduled database traffic should keep them active. GitHub may delay scheduled events, and this is a low-cost scheduled service rather than an always-on worker.

Create two Supabase Free projects, one for stars and one for news. In each project's SQL Editor, run `sql/schema_postgres.sql`. Add `TELEGRAM_BOT_TOKEN` to the GitHub Environment named `ua stars`. Add these repository secrets in Settings > Secrets and variables > Actions:

- `DATABASE_URL_STARS` (stars project's Postgres connection string)
- `SUPABASE_NEWS_DATABASE_URL` (news project's Postgres connection string)

The workflow targets `@uastarsnews` and `@topnewsuaUKR` directly; admin-chat secrets are not needed while auto-publishing is enabled.

The workflow initializes each database, publishes at most the oldest queued post, then scans and appends newly found stories. It runs every five minutes, with a separate concurrency group per channel. This keeps the queue durable and FIFO while allowing the two profiles to run independently. The source scan may take several minutes; scheduled GitHub events can be delayed during high load. Open Actions and run `Telegram news bot` once with `workflow_dispatch` after adding secrets to initialize and verify both channels.

OpenAI rewriting is disabled in this free configuration to avoid API charges. The existing deterministic Ukrainian formatter is used instead. The workflow never prints secret values; Telegram tokens and database URLs must only be stored as GitHub Actions secrets.

## Analytics

`python -m app.main summary` answers:

- total discovered
- total relevant
- total published
- top 10 celebrities by published mention count
- top categories
- top sources
- posts per day
- most used posting hours

The schema is ready for future Telegram engagement metrics:

- views
- forwards
- reactions
- sponsored post type
- ad slots sold
- affiliate clicks

## Monetization Roadmap

Near-term:

- grow a focused Telegram channel around Ukrainian star news
- measure which artists and categories generate the most publishable content
- insert direct ad slots after every N posts
- sell sponsored placements

Next:

- add affiliate ticket links for concerts and tours
- extract article images and create richer Telegram posts
- redirect selected stories to SEO pages
- track Telegram views, forwards, and reactions
- add sponsor inventory and simple CRM tables
- support additional language variants only when a separate channel needs them
- add an admin dashboard for approvals and performance

## Tests

```bash
pytest
```

Current tests cover relevance matching, duplicate detection, and Telegram formatting.
