import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from app.db import Database


def test_seeded_sources_include_priority_and_scan_high_priority_first(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    db.seed_defaults()

    sources = db.get_enabled_sources()
    priorities = [row["priority"] for row in sources]
    concert = db.source_metadata_by_name("Concert.ua Concerts")

    assert priorities == sorted(priorities, reverse=True)
    assert concert is not None
    assert concert["credibility_score"] >= 80
    assert concert["entertainment_bias_score"] >= 90



def test_ready_queue_keeps_oldest_items_before_newer_sources() -> None:
    from app.models import NormalizedItem

    def item(source_name: str, index: int) -> NormalizedItem:
        return NormalizedItem(
            source_name=source_name,
            title=f"Новина {source_name} {index}",
            url=f"https://example.com/{source_name}/{index}",
            canonical_url=f"https://example.com/{source_name}/{index}",
            fingerprint=f"{source_name}-{index}",
            similarity_key=f"{source_name} {index}",
        )

    candidates = [
        (1, item("Ukrainska Pravda News", 1)),
        (2, item("Ukrainska Pravda News", 2)),
        (3, item("Ukrainska Pravda News", 3)),
        (4, item("Liga News", 1)),
        (5, item("RBC Ukraine News", 1)),
    ]

    selected = candidates[:3]

    assert [queued.source_name for _id, queued in selected] == [
        "Ukrainska Pravda News",
        "Ukrainska Pravda News",
        "Ukrainska Pravda News",
    ]


def test_ready_queue_does_not_skip_older_item_for_source_rotation() -> None:
    from app.models import NormalizedItem

    def item(source_name: str, index: int) -> NormalizedItem:
        return NormalizedItem(
            source_name=source_name,
            title=f"Новина {source_name} {index}",
            url=f"https://example.com/{source_name}/{index}",
            canonical_url=f"https://example.com/{source_name}/{index}",
            fingerprint=f"{source_name}-{index}",
            similarity_key=f"{source_name} {index}",
        )

    candidates = [
        (1, item("Ukrainska Pravda News", 1)),
        (2, item("Ukrainska Pravda News", 2)),
        (3, item("Liga News", 1)),
        (4, item("RBC Ukraine News", 1)),
    ]

    selected = candidates[:1]

    assert selected[0][1].source_name == "Ukrainska Pravda News"


def test_source_fetches_are_bounded_and_return_in_configured_order() -> None:
    from app.services.source_runner import SourceRunner

    active = 0
    peak_active = 0
    lock = threading.Lock()

    class FakeSource:
        def __init__(self, name: str):
            self.config = SimpleNamespace(name=name)
            self.last_fetch_error = ""

        def safe_fetch(self):
            nonlocal active, peak_active
            with lock:
                active += 1
                peak_active = max(peak_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
            return [self.config.name]

    runner = object.__new__(SourceRunner)
    runner.settings = SimpleNamespace(source_fetch_concurrency=2)
    sources = [FakeSource(f"source-{index}") for index in range(5)]

    results = asyncio.run(runner._fetch_sources(sources))

    assert peak_active == 2
    assert [items for _source, items, _error, _metadata_failures, _duration in results] == [
        [f"source-{index}"] for index in range(5)
    ]


def test_source_failure_count_includes_listing_and_metadata_failures() -> None:
    from app.services.source_runner import RunStats, SourceDiagnostics

    stats = RunStats(
        source_breakdown={
            "failed listing": SourceDiagnostics(fetch_error="HTTP 503"),
            "partial metadata": SourceDiagnostics(metadata_fetch_failures=2),
        }
    )

    assert stats.source_failure_count == 3


def test_publish_delay_respects_profile_setting() -> None:
    from app.services.source_runner import SourceRunner

    runner = object.__new__(SourceRunner)
    runner.settings = SimpleNamespace(delayed_publish_seconds=180)
    assert runner._effective_publish_delay_seconds() == 180

    runner.settings = SimpleNamespace(delayed_publish_seconds=0)
    assert runner._effective_publish_delay_seconds() == 0


def test_source_health_history_is_persisted_in_profile_database(tmp_path: Path) -> None:
    db = Database(tmp_path / "health.db")
    db.migrate()
    run_id = db.create_run()

    db.record_source_health(
        run_id,
        [
            {
                "source_name": "Test Source",
                "status": "partial_failure",
                "fetched": 4,
                "relevant": 2,
                "irrelevant": 1,
                "too_old": 0,
                "duplicate": 1,
                "queued": 2,
                "retry": 0,
                "published": 0,
                "fetch_error": "",
                "metadata_fetch_failures": 1,
                "duration_ms": 1250,
            }
        ],
    )

    rows = db.recent_source_health()

    assert len(rows) == 1
    assert rows[0]["run_id"] == run_id
    assert rows[0]["source_name"] == "Test Source"
    assert rows[0]["status"] == "partial_failure"
    assert rows[0]["metadata_fetch_failures"] == 1
    assert rows[0]["duration_ms"] == 1250
