from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os

from app.config import get_settings
from app.panel_settings import apply_panel_settings
from app.db import Database
from app.logging_config import configure_logging
from app.services.analytics import AnalyticsService
from app.services.digest import DigestService
from app.services.ig_analytics import InstagramAnalyticsService
from app.services.instagram import InstagramMirror
from app.services.monetization import MonetizationService
from app.services.source_runner import SourceRunner, run_forever
from app.telegram.bot_client import TelegramBotClient


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="UA Stars Money Bot")
    parser.add_argument("--env-file", default=None, help="Optional env overlay, for example .env.news")
    parser.add_argument(
        "command",
        choices=[
            "init-db",
            "scan-once",
            "scan-only",
            "publish-one",
            "publish-ready",
            "publish-digest",
            "publish-concert-afisha",
            "sync-ig-analytics",
            "ad-lifecycle",
            "ad-add",
            "ad-list",
            "ad-revenue",
            "media-kit",
            "run",
            "summary",
            "source-health",
        ],
        nargs="?",
        default="scan-once",
    )
    parser.add_argument("--limit", type=int, default=50, help="Maximum health rows to print")
    parser.add_argument("--slot", choices=["morning", "evening"], default="evening", help="Digest slot")
    parser.add_argument("--days", type=int, default=14, help="Lookback window in days for concert afisha")
    parser.add_argument("--force", action="store_true", help="Force digest even if already sent today")
    parser.add_argument("--advertiser", default="", help="Advertiser name for ad-add")
    parser.add_argument("--format", dest="ad_format", choices=["1/24", "2/48", "permanent"], default="1/24")
    parser.add_argument("--price", type=int, default=0, help="Campaign price in UAH")
    parser.add_argument("--text", default="", help="HTML ad copy for ad-add")
    parser.add_argument("--image-url", default="", help="Optional image URL for ad-add")
    parser.add_argument("--cta-label", default="", help="Optional CTA button label for ad-add")
    parser.add_argument("--cta-url", default="", help="Optional CTA button URL for ad-add")
    parser.add_argument("--scheduled-at", default="", help="ISO timestamp when the ad should publish (default: now)")
    return parser


def _single_instance_lock_path(db_path: str, app_profile: str, content_scope: str) -> str:
    db_filename = os.path.basename(db_path) or "app.db"
    db_stem = os.path.splitext(db_filename)[0] or "app"
    lock_dir = os.path.join(os.path.dirname(db_path) or ".", "locks")
    os.makedirs(lock_dir, exist_ok=True)
    return os.path.join(lock_dir, f"{db_stem}.{app_profile}.{content_scope}.run.lock")


def _acquire_run_lock(settings) -> tuple[bool, object | None, str]:
    path = _single_instance_lock_path(str(settings.db_path), settings.app_profile, settings.content_scope)
    lock_file = open(path, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return False, None, path
    lock_file.seek(0)
    lock_file.truncate(0)
    lock_file.write(str(os.getpid()))
    lock_file.flush()
    return True, lock_file, path



async def _log_telegram_audience(settings, db, every_hours: int = 6) -> None:
    """Log the channel's subscriber count a few times a day: the growth number to watch."""
    from datetime import UTC, datetime, timedelta

    import structlog

    stored = db.get_channel_settings("telegram_audience")
    checked_at = stored.get("checked_at")
    if checked_at and datetime.now(UTC) - datetime.fromisoformat(checked_at) < timedelta(hours=every_hours):
        return
    chat = settings.telegram_channel_id
    count = await TelegramBotClient(settings.telegram_bot_token, dry_run=settings.dry_run).member_count(chat)
    if count is None:
        return
    history = list(stored.get("history") or [])[-60:]
    history.append([datetime.now(UTC).date().isoformat(), count])
    db.save_channel_settings(
        {"checked_at": datetime.now(UTC).isoformat(), "subscribers": count, "history": history},
        key="telegram_audience",
    )
    structlog.get_logger().info("telegram_audience", channel=chat, subscribers=count)

async def async_main() -> None:
    args = build_parser().parse_args()
    settings = get_settings(args.env_file)
    configure_logging(settings.log_level)
    db = Database(settings.db_path, database_url=settings.database_url)
    try:
        db.migrate()
        db.seed_defaults(
            settings.app_profile,
            enable_telethon_sources=settings.enable_telethon_sources,
            enable_telegram_public_sources=settings.enable_telegram_public_sources,
        )
        settings = apply_panel_settings(settings, db.get_channel_settings())
        if args.command in {"scan-once", "publish-one", "publish-ready", "run"}:
            await asyncio.to_thread(InstagramMirror(settings, db).check_account)
            await _log_telegram_audience(settings, db)

        if args.command == "init-db":
            print(f"Database initialized at {settings.db_path}")
            return
        if args.command == "summary":
            print(json.dumps(AnalyticsService(db).summary(), ensure_ascii=False, indent=2))
            return
        if args.command == "source-health":
            print(json.dumps(db.recent_source_health(args.limit), ensure_ascii=False, indent=2))
            return
        if args.command == "media-kit":
            print(json.dumps(MonetizationService(settings, db).format_media_kit(), ensure_ascii=False, indent=2))
            return
        if args.command == "ad-add":
            if not args.advertiser or not args.text:
                raise SystemExit("--advertiser and --text are required for ad-add")
            campaign_id = db.create_ad_campaign(
                channel_profile=settings.app_profile,
                advertiser=args.advertiser,
                format_type=args.ad_format,
                text_html=args.text,
                price_uah=args.price,
                scheduled_at=args.scheduled_at or None,
                image_url=args.image_url or None,
                cta_label=args.cta_label or None,
                cta_url=args.cta_url or None,
            )
            print(json.dumps({"campaign_id": campaign_id, "status": "scheduled", "format": args.ad_format}, ensure_ascii=False))
            return
        if args.command == "ad-list":
            print(json.dumps(db.list_ad_campaigns(channel_profile=settings.app_profile), ensure_ascii=False, indent=2))
            return
        if args.command == "ad-revenue":
            print(json.dumps(db.ad_revenue_summary(channel_profile=settings.app_profile), ensure_ascii=False, indent=2))
            return
        if args.command == "ad-lifecycle":
            result = await MonetizationService(settings, db).process_ad_lifecycle()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command == "publish-digest":
            result = await DigestService(settings, db).publish_digest(slot=args.slot, force=args.force)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command == "publish-concert-afisha":
            result = await DigestService(settings, db).publish_concert_afisha(force=args.force, days=args.days)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command == "sync-ig-analytics":
            result = await asyncio.to_thread(InstagramAnalyticsService(settings, db).collect_and_save, limit=args.limit)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        if args.command == "run":
            acquired, lock_file, lock_path = _acquire_run_lock(settings)
            if not acquired:
                print(f"Run already active for this profile. Lock: {lock_path}")
                return
            try:
                await run_forever(settings, db)
            finally:
                if lock_file is not None:
                    lock_file.close()
            return

        if args.command in {"publish-one", "publish-ready"}:
            expired = db.expire_stale_ready_items(
                settings.max_item_age_hours,
                require_published_at=settings.require_published_at_for_freshness,
            )
            db.requeue_failed_items()
            runner = SourceRunner(settings, db)
            published = (
                await runner.publish_ready_once()
                if args.command == "publish-one"
                else await runner.publish_ready()
            )
            print(json.dumps({"published_count": published, "expired_stale": expired}, ensure_ascii=False))
            return

        stats = await SourceRunner(settings, db).run_once(publish_queue=args.command != "scan-only")
        print(
            json.dumps(
                {
                    "scanned_sources": stats.scanned_sources,
                    "discovered_count": stats.discovered_count,
                    "relevant_count": stats.relevant_count,
                    "published_count": stats.published_count,
                    "error_count": stats.error_count,
                    "source_failure_count": stats.source_failure_count,
                    "notes": stats.notes or [],
                    "source_breakdown": stats.source_breakdown_dict(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        db.close()


def main() -> None:
    asyncio.run(async_main())


if __name__ == "__main__":
    main()
