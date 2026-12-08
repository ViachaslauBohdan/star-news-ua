import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import Settings
from app.db import Database
from app.models import ItemStatus, NormalizedItem, RawItem
from app.services.relevance import RelevanceEngine
from app.services.source_runner import RunStats, SourceRunner
from app.utils.dates import extract_date_from_url, parse_date


def make_item(
    published_at: datetime | None,
    category: str = "lifestyle",
    *,
    fingerprint: str = "fresh",
    title: str = "Зіркова новина",
    url: str = "https://example.com/story",
    raw_body: str = "",
) -> NormalizedItem:
    return NormalizedItem(
        source_name="Test Stars",
        title=title,
        url=url,
        canonical_url=url,
        published_at=published_at,
        raw_snippet="snippet",
        raw_body=raw_body,
        matched_entities=["NK"],
        category=category,
        fingerprint=fingerprint,
        similarity_key=title.casefold(),
    )


def runner_with_freshness(hours: int = 24, require_date: bool = False) -> SourceRunner:
    runner = object.__new__(SourceRunner)
    runner.settings = Settings(
        dry_run=True,
        auto_publish=False,
        max_item_age_hours=hours,
        require_published_at_for_freshness=require_date,
    )
    return runner


def test_stars_item_older_than_freshness_window_is_rejected() -> None:
    runner = runner_with_freshness(24)
    item = make_item(datetime.now(UTC) - timedelta(hours=30))

    assert runner._is_too_old_for_publishing(item) is True


def test_concert_items_are_not_rejected_by_article_freshness() -> None:
    runner = runner_with_freshness(4, require_date=True)
    ticket_item = make_item(None, category="concerts", raw_body="source_kind=ticket")
    old_concert_article = make_item(datetime.now(UTC) - timedelta(days=365), category="concerts")

    assert runner._is_too_old_for_publishing(ticket_item) is False
    assert runner._is_too_old_for_publishing(old_concert_article) is True


def test_missing_published_at_can_be_allowed_for_sources_without_dates() -> None:
    runner = runner_with_freshness(24, require_date=False)

    assert runner._is_too_old_for_publishing(make_item(None)) is False


def test_missing_published_at_is_rejected_when_strict_freshness_enabled() -> None:
    runner = runner_with_freshness(2, require_date=True)

    assert runner._is_too_old_for_publishing(make_item(None)) is True


def test_news_profile_uses_shorter_freshness_window() -> None:
    runner = runner_with_freshness(6)
    item = make_item(datetime.now(UTC) - timedelta(hours=7), category="politics")

    assert runner._is_too_old_for_publishing(item) is True


def test_ready_queue_orders_newest_breaking_news_first(tmp_path: Path) -> None:
    db = Database(tmp_path / "queue.db")
    db.migrate()
    now = datetime.now(UTC)
    db.insert_discovered_item(
        make_item(now - timedelta(minutes=90), category="war", fingerprint="older", title="Старіша новина", url="https://ex.com/1"),
        status=ItemStatus.READY,
    )
    db.insert_discovered_item(
        make_item(now - timedelta(minutes=3), category="war", fingerprint="newest", title="Свіжа блискавка", url="https://ex.com/2"),
        status=ItemStatus.READY,
    )
    db.insert_discovered_item(
        make_item(now - timedelta(minutes=25), category="war", fingerprint="mid", title="Середня новина", url="https://ex.com/3"),
        status=ItemStatus.READY,
    )

    ordered = db.ready_items_for_publish(limit=10)

    assert [item.fingerprint for _id, item in ordered] == ["newest", "mid", "older"]


def test_expire_stale_ready_items_purges_old_and_undated_backlog(tmp_path: Path) -> None:
    db = Database(tmp_path / "expire.db")
    db.migrate()
    now = datetime.now(UTC)
    db.insert_discovered_item(
        make_item(now - timedelta(hours=10), category="politics", fingerprint="stale", url="https://ex.com/stale"),
        status=ItemStatus.READY,
    )
    db.insert_discovered_item(
        make_item(None, category="politics", fingerprint="undated", url="https://ex.com/undated"),
        status=ItemStatus.READY,
    )
    db.insert_discovered_item(
        make_item(now - timedelta(minutes=20), category="politics", fingerprint="fresh", url="https://ex.com/fresh"),
        status=ItemStatus.READY,
    )
    db.insert_discovered_item(
        make_item(now - timedelta(days=5), category="concerts", fingerprint="concert-ticket", url="https://ex.com/ticket", raw_body="source_kind=ticket"),
        status=ItemStatus.READY,
    )
    db.insert_discovered_item(
        make_item(now - timedelta(days=200), category="concerts", fingerprint="old-concert-news", url="https://ex.com/dorofeeva-2025"),
        status=ItemStatus.READY,
    )

    expired = db.expire_stale_ready_items(2, require_published_at=True, now=now)

    assert expired == 3
    remaining = [item.fingerprint for _id, item in db.ready_items_for_publish(limit=10)]
    assert set(remaining) == {"fresh", "concert-ticket"}


def test_parse_ukrainian_dates_and_archive_url_dates() -> None:
    ref = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    parsed_uk = parse_date("8 грудня 2026, 12:30", now=ref)
    parsed_dmy = parse_date("08.12.2026 11:45", now=ref)
    parsed_yesterday = parse_date("Вчора, 18:10", now=ref)
    archive_date = extract_date_from_url("https://www.pravda.com.ua/news/2024/05/12/7455000/")

    assert parsed_uk is not None and (parsed_uk.year, parsed_uk.month, parsed_uk.day) == (2026, 12, 8)
    assert parsed_dmy is not None and (parsed_dmy.hour, parsed_dmy.minute) == (11, 45)
    assert parsed_yesterday is not None and (parsed_yesterday.year, parsed_yesterday.month, parsed_yesterday.day) == (2026, 12, 7)
    assert archive_date is not None and (archive_date.year, archive_date.month, archive_date.day) == (2024, 5, 12)


def test_lazy_metadata_enrichment_rejects_old_undated_card(tmp_path: Path) -> None:
    db = Database(tmp_path / "lazy.db")
    db.migrate()
    db.seed_defaults("news")
    settings = Settings(
        app_profile="news",
        content_scope="ukraine_news",
        dry_run=True,
        auto_publish=False,
        max_item_age_hours=2,
        require_published_at_for_freshness=True,
        db_path=tmp_path / "lazy.db",
    )
    runner = SourceRunner(settings, db)
    stats = RunStats()

    class FakeSource:
        def extract_page_metadata(self, _url: str) -> dict:
            return {
                "published_at": datetime.now(UTC) - timedelta(hours=18),
                "image_url": "https://example.com/old.jpg",
                "description": "Стара новина з архіву",
            }

    raw = RawItem(
        source_name="Ukrainska Pravda News",
        source_url="https://www.pravda.com.ua/news/",
        title="Україна отримала нову партію техніки від союзників",
        url="https://www.pravda.com.ua/news/old-archive-story/",
        published_at=None,
        snippet="Короткий опис без дати",
    )
    relevance = RelevanceEngine([], threshold=60, content_scope="ukraine_news")
    asyncio.run(runner._handle_item(raw, relevance, stats, source=FakeSource(), enrich_budget=[3]))

    assert db.ready_items_for_publish(limit=10) == []
    assert stats.source("Ukrainska Pravda News").too_old == 1
