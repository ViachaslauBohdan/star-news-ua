from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os

from app.config import get_settings
from app.db import Database
from app.logging_config import configure_logging
from app.services.analytics import AnalyticsService
from app.services.source_runner import SourceRunner, run_forever


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="UA Stars Money Bot")
    parser.add_argument("--env-file", default=None, help="Optional env overlay, for example .env.news")
    parser.add_argument(
        "command",
        choices=["init-db", "scan-once", "scan-only", "publish-one", "publish-ready", "run", "summary", "source-health"],
        nargs="?",
        default="scan-once",
    )
    parser.add_argument("--limit", type=int, default=50, help="Maximum health rows to print")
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


async def async_main() -> None:
    args = build_parser().parse_args()
    settings = get_settings(args.env_file)
    configure_logging(settings.log_level)
    db = Database(settings.db_path, database_url=settings.database_url)
    try:
        db.migrate()
        db.seed_defaults(settings.app_profile, enable_telethon_sources=settings.enable_telethon_sources)

        if args.command == "init-db":
            print(f"Database initialized at {settings.db_path}")
            return
        if args.command == "summary":
            print(json.dumps(AnalyticsService(db).summary(), ensure_ascii=False, indent=2))
            return
        if args.command == "source-health":
            print(json.dumps(db.recent_source_health(args.limit), ensure_ascii=False, indent=2))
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
