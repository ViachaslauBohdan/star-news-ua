from pathlib import Path

from app.db import Database
from app.models import ItemStatus, NormalizedItem
from app.services.dedup import DedupService


def make_item(title: str, url: str, fingerprint: str) -> NormalizedItem:
    return NormalizedItem(
        source_id=None,
        source_name="Test",
        title=title,
        url=url,
        canonical_url=url,
        raw_snippet="snippet",
        matched_entities=["Jerry Heil"],
        category="social",
        fingerprint=fingerprint,
        similarity_key=title.casefold(),
        relevance_score=90,
    )


def test_exact_fingerprint_duplicate(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    item = make_item("Jerry Heil показала нове фото", "https://example.com/a", "same")
    item_id = db.insert_discovered_item(item, status=ItemStatus.PUBLISHED)
    db.insert_published_post(item_id, 123, "@channel", "text", item.category, "Jerry Heil", item.source_name)

    duplicate, reason = DedupService(db).is_duplicate(item)

    assert duplicate is True
    assert reason == "fingerprint"


def test_fuzzy_duplicate(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    db.insert_discovered_item(make_item("Jerry Heil показала нове фото", "https://example.com/a", "a"))

    incoming = make_item("Jerry Heil показала нові фото", "https://example.com/b", "b")
    duplicate, reason = DedupService(db, fuzzy_threshold=80).is_duplicate(incoming)

    assert duplicate is True
    assert reason is not None
    assert reason.startswith("fuzzy:")


def test_duplicate_group_id_for_fuzzy_match(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    original_id = db.insert_discovered_item(
        make_item("YAKTAK оголосив концерт у Києві", "https://example.com/a", "a")
    )

    incoming = make_item("YAKTAK анонсував концерт у Києві", "https://example.com/b", "b")
    result = DedupService(db, fuzzy_threshold=70).check_duplicate(incoming)

    assert result.is_duplicate is True
    assert result.duplicate_group_id == original_id
    assert result.reason is not None
    assert result.reason.startswith("fuzzy:")


def test_previously_irrelevant_exact_item_can_be_reactivated(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    item = make_item("Бумбокс. Презентація міні-альбому", "https://concert.ua/uk/events/bumboks", "b")
    db.insert_discovered_item(item, status=ItemStatus.IRRELEVANT)

    result = DedupService(db).check_duplicate(item)

    assert result.is_duplicate is False
    assert result.reason == "reactivate:fingerprint"

    reactivated_id = db.reactivate_irrelevant_item(item, status=ItemStatus.READY)

    assert reactivated_id is not None


def test_reactivate_by_url_does_not_steal_existing_fingerprint(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    url = "https://example.com/story"
    old_id = db.insert_discovered_item(make_item("Стара версія новини", url, "old-fp"), status=ItemStatus.IRRELEVANT)
    db.insert_discovered_item(make_item("Інша новина", "https://example.com/other", "new-fp"), status=ItemStatus.READY)

    # Same URL, but a fingerprint that another row already owns: must not raise a unique violation.
    reactivated_id = db.reactivate_irrelevant_item(make_item("Оновлена новина", url, "new-fp"), status=ItemStatus.READY)

    assert reactivated_id == old_id
    assert db.item_status_by_fingerprint("old-fp") == ItemStatus.READY.value


def test_unpublished_ready_item_can_be_retried(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    item = make_item("Головна новина України", "https://example.com/news", "news")
    item_id = db.insert_discovered_item(item, status=ItemStatus.READY)

    result = DedupService(db).check_duplicate(item)

    assert result.is_duplicate is False
    assert result.reason == "retry:fingerprint"
    assert result.duplicate_group_id == item_id


def test_failed_items_requeued_after_restart(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    item = make_item("Тестова новина", "https://example.com/retry", "retry-item")
    item_id = db.insert_discovered_item(item, status=ItemStatus.FAILED)

    changed = db.requeue_failed_items()

    assert item_id is not None
    assert changed == 1
    assert db.item_status_by_fingerprint("retry-item") == ItemStatus.READY.value


def test_deduplicate_ready_queue_removes_same_url_and_already_published(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    first = make_item("TSN новина про подію", "https://tsn.ua/news/123.html", "fp-source-a")
    second = make_item("TSN новина про подію", "https://tsn.ua/news/123.html", "fp-source-b")
    db.insert_discovered_item(first, status=ItemStatus.READY)
    db.insert_discovered_item(second, status=ItemStatus.READY)

    removed = db.deduplicate_ready_queue()

    assert removed == 1
    assert len(db.ready_items_for_publish(limit=10)) == 1


def test_publish_queue_blocks_duplicate_url_image_and_story_in_same_wave(tmp_path: Path) -> None:
    import asyncio
    from datetime import UTC, datetime, timedelta
    from app.config import Settings
    from app.services.source_runner import RunStats, SourceRunner

    db = Database(tmp_path / "wave.db")
    db.migrate()
    now = datetime.now(UTC)
    item1 = make_item("Україна отримала нову партію ППО від союзників", "https://site-a.ua/news/1", "fp-1")
    item1.published_at = now
    item1.raw_body = "image_url=https://cdn.example.com/same-photo.jpg"
    item2 = make_item("Зовсім інший заголовок але та сама картинка", "https://site-b.ua/news/2", "fp-2")
    item2.published_at = now - timedelta(seconds=10)
    item2.raw_body = "image_url=https://cdn.example.com/same-photo.jpg"
    item3 = make_item("Україна отримала нову партію ППО від партнерів", "https://site-c.ua/news/3", "fp-3")
    item3.published_at = now - timedelta(seconds=20)
    item3.raw_body = "image_url=https://cdn.example.com/other.jpg"

    db.insert_discovered_item(item1, status=ItemStatus.READY)
    db.insert_discovered_item(item2, status=ItemStatus.READY)
    db.insert_discovered_item(item3, status=ItemStatus.READY)

    settings = Settings(
        app_profile="news",
        content_scope="ukraine_news",
        dry_run=True,
        auto_publish=True,
        delayed_publish_seconds=0,
        max_publish_per_run=5,
        max_item_age_hours=2,
        require_published_at_for_freshness=True,
        db_path=tmp_path / "wave.db",
    )
    runner = SourceRunner(settings, db)
    stats = RunStats()
    asyncio.run(runner._publish_ready_queue(stats, max_items=5))

    assert stats.published_count == 1
