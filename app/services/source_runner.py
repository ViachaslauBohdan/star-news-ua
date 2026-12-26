from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import structlog
from rapidfuzz import fuzz

from app.config import Settings
from app.db import Database
from app.models import ItemStatus, RawItem
from app.services.dedup import DedupService
from app.services.digest import DigestService
from app.services.extractor import Extractor
from app.services.ig_analytics import load_performance_context
from app.services.monetization import MonetizationService
from app.services.publisher import Publisher
from app.services.relevance import RelevanceEngine, is_radio_or_live_performance, is_russian_article, ticket_has_event_date
from app.services.rewrite import RewriteService
from app.utils.dates import KYIV_TZ
from app.sources.base import SourceConfig
from app.sources.instagram_discovery import InstagramBusinessDiscoverySource
from app.sources.optional_generic import build_generic_source
from app.sources.social_stubs import InstagramSource
from app.sources import (
    clutch,
    concert_ua,
    glavred,
    ictv_fakty,
    insider_ua,
    karabas,
    kontramarka,
    luxfm,
    novyny_live,
    novyny_live_stars,
    nv_life,
    oboz,
    odna_hvylyna,
    one_plus_one,
    rbc_lite,
    tabloid_pravda,
    ticketsbox,
    tsn,
    unian,
    viva,
    ukrnet_showbiz,
    zirki,
)

log = structlog.get_logger()


@dataclass(slots=True)
class SourceDiagnostics:
    fetched: int = 0
    relevant: int = 0
    irrelevant: int = 0
    too_old: int = 0
    duplicate: int = 0
    queued: int = 0
    retry: int = 0
    published: int = 0
    metadata_fetch_failures: int = 0
    duration_ms: int = 0
    fetch_error: str = ""

    def as_dict(self) -> dict[str, int | str]:
        data: dict[str, int | str] = {
            "fetched": self.fetched,
            "relevant": self.relevant,
            "irrelevant": self.irrelevant,
            "too_old": self.too_old,
            "duplicate": self.duplicate,
            "queued": self.queued,
            "retry": self.retry,
            "published": self.published,
            "metadata_fetch_failures": self.metadata_fetch_failures,
            "duration_ms": self.duration_ms,
        }
        if self.fetch_error:
            data["fetch_error"] = self.fetch_error
        return data


@dataclass(slots=True)
class RunStats:
    scanned_sources: int = 0
    discovered_count: int = 0
    relevant_count: int = 0
    published_count: int = 0
    error_count: int = 0
    notes: list[str] | None = None
    source_breakdown: dict[str, SourceDiagnostics] | None = None

    @property
    def source_failure_count(self) -> int:
        return sum(
            bool(source.fetch_error) + source.metadata_fetch_failures
            for source in (self.source_breakdown or {}).values()
        )

    def note(self, value: str) -> None:
        if self.notes is None:
            self.notes = []
        self.notes.append(value)

    def source(self, name: str) -> SourceDiagnostics:
        if self.source_breakdown is None:
            self.source_breakdown = {}
        if name not in self.source_breakdown:
            self.source_breakdown[name] = SourceDiagnostics()
        return self.source_breakdown[name]

    def source_breakdown_dict(self) -> dict[str, dict[str, int | str]]:
        return {
            name: data.as_dict()
            for name, data in sorted((self.source_breakdown or {}).items())
        }


class SourceRunner:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.extractor = Extractor()
        self.dedup = DedupService(db, fuzzy_threshold=settings.fuzzy_dup_threshold, use_similarity_cache=True)
        llm_api_key, llm_base_url, llm_model = settings.resolve_llm_config()
        self.rewriter = RewriteService(
            language=settings.app_language,
            enable_openai=settings.enable_openai,
            api_key=llm_api_key,
            model=llm_model,
            content_scope=settings.content_scope,
            base_url=llm_base_url,
        )
        self.publisher = Publisher(settings, db)
        self.monetization = self.publisher.monetization
        self._last_published_at: datetime | None = None
        self._source_catalog: dict[str, dict] = {}

    def _effective_publish_delay_seconds(self) -> int:
        return self.settings.delayed_publish_seconds

    async def run_once(self, *, publish_queue: bool = True) -> RunStats:
        run_id = self.db.create_run()
        stats = RunStats()
        try:
            self.dedup.reset_cache()
            expired_stale = self.db.expire_stale_ready_items(
                self.settings.max_item_age_hours,
                require_published_at=self.settings.require_published_at_for_freshness,
            )
            if expired_stale:
                stats.note(f"expired_stale:{expired_stale}")
            deduped_ready = self.db.deduplicate_ready_queue()
            if deduped_ready:
                stats.note(f"deduped_ready:{deduped_ready}")
            requeued_failed = self.db.requeue_failed_items()
            if requeued_failed:
                stats.note(f"requeued_failed:{requeued_failed}")
            self.dedup.preload()
            tracked = self.db.get_tracked_entities()
            relevance = RelevanceEngine(
                tracked,
                threshold=self.settings.relevance_threshold,
                content_scope=self.settings.content_scope,
                require_tracked_entity=self.settings.stars_require_tracked_entity,
            )
            sources = self._build_sources()
            stats.scanned_sources = len(sources)
            source_results = await self._fetch_sources(sources)

            # Collect candidates needing article-page metadata (dates/photos/lead) across all sources,
            # then enrich them in parallel instead of serially inside the loop.
            candidates_by_source: list[tuple[object, list[tuple[RawItem, int | None, object, object]]]] = []
            enrichment_tasks: list[tuple[RawItem, object]] = []
            max_total_enrich = 24
            for source, raw_items, fetch_error, metadata_failures, duration_ms in source_results:
                source_stats = stats.source(source.config.name)
                source_stats.fetch_error = fetch_error
                source_stats.metadata_fetch_failures = metadata_failures
                source_stats.duration_ms = duration_ms
                stats.error_count += int(bool(fetch_error)) + metadata_failures
                source_stats.fetched += len(raw_items)
                stats.discovered_count += len(raw_items)
                log.info(
                    "source_scan_completed",
                    source=source.config.name,
                    fetched=len(raw_items),
                    fetch_error=source_stats.fetch_error or None,
                    metadata_fetch_failures=metadata_failures,
                    duration_ms=duration_ms,
                )
                cached_source = self._source_catalog.get(source.config.name) or {}
                source_id = int(cached_source["id"]) if cached_source.get("id") is not None else None
                per_source_enrich = 0
                pending_for_source: list[tuple[RawItem, int | None, object, object]] = []
                for raw in raw_items:
                    raw.metadata.update(
                        {
                            "source_priority": cached_source.get("priority", 50),
                            "source_credibility": cached_source.get("credibility_score", 70),
                            "source_entertainment_bias": cached_source.get("entertainment_bias_score", 70),
                        }
                    )
                    result = relevance.analyze(raw)
                    if not result.is_relevant:
                        source_stats.irrelevant += 1
                        continue
                    stats.relevant_count += 1
                    source_stats.relevant += 1
                    normalized = self.extractor.normalize(raw, source_id, result)
                    if normalized.published_at is not None and self._is_too_old_for_publishing(normalized):
                        source_stats.too_old += 1
                        stats.note(f"too_old:{raw.source_name}:{raw.url}")
                        continue
                    duplicate = self.dedup.check_duplicate(normalized)
                    if duplicate.reason and duplicate.reason.startswith("retry:") and duplicate.duplicate_group_id:
                        if normalized.published_at is not None and self._is_too_old_for_publishing(normalized):
                            self.db.mark_item_status(duplicate.duplicate_group_id, ItemStatus.IRRELEVANT)
                            source_stats.too_old += 1
                            stats.note(f"too_old_retry:{raw.source_name}:{raw.url}")
                        else:
                            self.db.mark_item_status(duplicate.duplicate_group_id, ItemStatus.READY)
                            source_stats.retry += 1
                            source_stats.queued += 1
                            stats.note(f"queued_retry:{raw.source_name}:{raw.url}")
                        continue
                    if duplicate.is_duplicate:
                        source_stats.duplicate += 1
                        stats.note(f"duplicate:{duplicate.reason}:{raw.source_name}:{raw.url}")
                        continue
                    pending_for_source.append((raw, source_id, result, normalized))
                    if (
                        per_source_enrich < 3
                        and len(enrichment_tasks) < max_total_enrich
                        and self._needs_metadata_enrichment(raw, source)
                    ):
                        enrichment_tasks.append((raw, source))
                        per_source_enrich += 1
                if pending_for_source:
                    candidates_by_source.append((source, pending_for_source))

            if enrichment_tasks:
                await self._enrich_batch(enrichment_tasks)

            # Breaking Fast-Track: detect stories corroborated by 2+ independent sources in the same scan.
            all_pending_keys: list[tuple[str, str]] = [
                (raw.source_name, normalized.similarity_key)
                for _src, pending in candidates_by_source
                for raw, _sid, _res, normalized in pending
                if normalized.similarity_key
            ]

            for source, pending_for_source in candidates_by_source:
                source_stats = stats.source(source.config.name)
                for raw, source_id, result, _ in pending_for_source:
                    normalized = self.extractor.normalize(raw, source_id, result)
                    if self._is_too_old_for_publishing(normalized):
                        source_stats.too_old += 1
                        stats.note(f"too_old:{raw.source_name}:{raw.url}")
                        continue
                    corroborating_sources = {
                        other_src
                        for other_src, other_key in all_pending_keys
                        if other_src != raw.source_name
                        and normalized.similarity_key
                        and fuzz.token_set_ratio(normalized.similarity_key, other_key) >= 75
                    }
                    if corroborating_sources or self._is_breaking_item(normalized):
                        normalized.relevance_score = 100
                        if corroborating_sources:
                            stats.note(f"breaking_corroborated:{raw.source_name}:{len(corroborating_sources) + 1}")
                    duplicate = self.dedup.check_duplicate(normalized)
                    if duplicate.is_duplicate or (duplicate.reason and duplicate.reason.startswith("retry:")):
                        source_stats.duplicate += 1
                        stats.note(f"duplicate:{duplicate.reason}:{raw.source_name}:{raw.url}")
                        continue
                    item_id = self.db.insert_discovered_item(normalized, status=ItemStatus.READY)
                    if item_id is None:
                        try:
                            item_id = self.db.reactivate_irrelevant_item(normalized, status=ItemStatus.READY)
                        except Exception as exc:  # one bad row must not abort the whole run
                            log.warning("reactivate_failed", source=raw.source_name, url=raw.url, error=str(exc))
                            item_id = None
                        if item_id is None:
                            continue
                        stats.note(f"reactivated_previously_irrelevant:{raw.source_name}:{raw.url}")
                    self.dedup.record_seen(
                        item_id,
                        normalized.title,
                        normalized.similarity_key,
                        fingerprint=normalized.fingerprint,
                        canonical_url=normalized.canonical_url,
                    )
                    source_stats.queued += 1
                    stats.note(f"queued_for_publish:{raw.source_name}:{raw.url}")
            if publish_queue:
                await self._publish_ready_queue(stats, max_items=self.settings.max_publish_per_run or None)
        except Exception as exc:
            stats.error_count += 1
            stats.note(str(exc))
            log.exception("run_failed", error=str(exc))
        finally:
            self._write_source_monitoring(stats)
            self.db.record_source_health(run_id, self._source_health_records(stats))
            log.info("source_breakdown", sources=stats.source_breakdown_dict())
            self.db.finish_run(
                run_id=run_id,
                scanned_sources=stats.scanned_sources,
                discovered_count=stats.discovered_count,
                relevant_count=stats.relevant_count,
                published_count=stats.published_count,
                error_count=stats.error_count,
                notes="; ".join(stats.notes or []),
            )
        return stats

    def _source_health_records(self, stats: RunStats) -> list[dict[str, int | str]]:
        records = []
        for source_name, data in (stats.source_breakdown or {}).items():
            if data.fetch_error:
                status = "failed_fetch"
            elif data.metadata_fetch_failures:
                status = "partial_failure"
            elif data.fetched == 0:
                status = "no_items"
            else:
                status = "ok"
            records.append(
                {
                    "source_name": source_name,
                    "status": status,
                    "fetched": data.fetched,
                    "relevant": data.relevant,
                    "irrelevant": data.irrelevant,
                    "too_old": data.too_old,
                    "duplicate": data.duplicate,
                    "queued": data.queued,
                    "retry": data.retry,
                    "published": data.published,
                    "fetch_error": data.fetch_error,
                    "metadata_fetch_failures": data.metadata_fetch_failures,
                    "duration_ms": data.duration_ms,
                }
            )
        return records

    async def _fetch_sources(self, sources):
        """Fetch independently in parallel, then process in configured source order."""
        semaphore = asyncio.Semaphore(self.settings.source_fetch_concurrency)

        async def fetch(source):
            async with semaphore:
                started = time.monotonic()
                items = await asyncio.to_thread(source.safe_fetch)
                return (
                    source,
                    items,
                    getattr(source, "last_fetch_error", ""),
                    getattr(source, "metadata_fetch_failures", 0),
                    round((time.monotonic() - started) * 1000),
                )

        return await asyncio.gather(*(fetch(source) for source in sources))

    async def publish_ready_once(self) -> int:
        return await self.publish_ready(max_items=1)

    async def publish_ready(self, max_items: int | None = None) -> int:
        stats = RunStats()
        effective_max = max_items if max_items is not None else max(self.settings.max_publish_per_run or 1, 1)
        self.db.expire_stale_ready_items(
            self.settings.max_item_age_hours,
            require_published_at=self.settings.require_published_at_for_freshness,
        )
        await self._publish_ready_queue(stats, max_items=effective_max)
        return stats.published_count

    def _needs_metadata_enrichment(self, raw: RawItem, source) -> bool:
        if source is None or not hasattr(source, "extract_page_metadata"):
            return False
        if raw.metadata.get("source_kind") == "ticket":
            return False
        needs_date = raw.published_at is None
        needs_image = not (raw.metadata.get("image_url") or raw.metadata.get("imageUrl"))
        needs_snippet = len((raw.snippet or "").strip()) < 80
        return needs_date or needs_image or needs_snippet

    async def _enrich_batch(self, tasks: list[tuple[RawItem, object]]) -> None:
        semaphore = asyncio.Semaphore(self.settings.source_fetch_concurrency)

        async def enrich_one(raw: RawItem, source) -> None:
            async with semaphore:
                metadata = await asyncio.to_thread(source.extract_page_metadata, raw.url)
                if not isinstance(metadata, dict):
                    return
                if raw.published_at is None and metadata.get("published_at"):
                    raw.published_at = metadata["published_at"]
                if not (raw.metadata.get("image_url") or raw.metadata.get("imageUrl")) and metadata.get("image_url"):
                    raw.metadata["image_url"] = metadata["image_url"]
                if len((raw.snippet or "").strip()) < 80 and metadata.get("description"):
                    desc = str(metadata["description"]).strip()
                    if len(desc) > len((raw.snippet or "").strip()):
                        raw.snippet = desc

        await asyncio.gather(*(enrich_one(raw, source) for raw, source in tasks))

    async def _enrich_raw_item_if_needed(self, raw: RawItem, source, enrich_budget: list[int] | None) -> None:
        if source is None or enrich_budget is None or enrich_budget[0] <= 0:
            return
        if not hasattr(source, "extract_page_metadata"):
            return
        if raw.metadata.get("source_kind") == "ticket":
            return
        needs_date = raw.published_at is None
        needs_image = not (raw.metadata.get("image_url") or raw.metadata.get("imageUrl"))
        needs_snippet = len((raw.snippet or "").strip()) < 80
        if not (needs_date or needs_image or needs_snippet):
            return
        enrich_budget[0] -= 1
        metadata = await asyncio.to_thread(source.extract_page_metadata, raw.url)
        if not isinstance(metadata, dict):
            return
        if needs_date and metadata.get("published_at"):
            raw.published_at = metadata["published_at"]
        if needs_image and metadata.get("image_url"):
            raw.metadata["image_url"] = metadata["image_url"]
        if needs_snippet and metadata.get("description"):
            desc = str(metadata["description"]).strip()
            if len(desc) > len((raw.snippet or "").strip()):
                raw.snippet = desc

    async def _handle_item(
        self,
        raw: RawItem,
        relevance: RelevanceEngine,
        stats: RunStats,
        *,
        source=None,
        enrich_budget: list[int] | None = None,
    ) -> None:
        cached_source = self._source_catalog.get(raw.source_name)
        if cached_source is not None:
            source_id = int(cached_source["id"]) if cached_source.get("id") is not None else None
            source_meta = cached_source
        else:
            source_id = self.db.source_id_by_name(raw.source_name)
            source_meta = self.db.source_metadata_by_name(raw.source_name) or {}
        raw.metadata.update(
            {
                "source_priority": source_meta.get("priority", 50),
                "source_credibility": source_meta.get("credibility_score", 70),
                "source_entertainment_bias": source_meta.get("entertainment_bias_score", 70),
            }
        )
        result = relevance.analyze(raw)
        source_stats = stats.source(raw.source_name)
        if not result.is_relevant:
            normalized = self.extractor.normalize(raw, source_id, result)
            self.db.insert_discovered_item(normalized, status=ItemStatus.IRRELEVANT)
            source_stats.irrelevant += 1
            return

        stats.relevant_count += 1
        source_stats.relevant += 1
        normalized = self.extractor.normalize(raw, source_id, result)
        if normalized.published_at is not None and self._is_too_old_for_publishing(normalized):
            self.db.insert_discovered_item(normalized, status=ItemStatus.IRRELEVANT)
            source_stats.too_old += 1
            stats.note(f"too_old:{raw.source_name}:{raw.url}")
            return
        duplicate = self.dedup.check_duplicate(normalized)
        if duplicate.reason and duplicate.reason.startswith("retry:") and duplicate.duplicate_group_id:
            if self._is_too_old_for_publishing(normalized):
                self.db.mark_item_status(duplicate.duplicate_group_id, ItemStatus.IRRELEVANT)
                source_stats.too_old += 1
                stats.note(f"too_old_retry:{raw.source_name}:{raw.url}")
                return
            self.db.mark_item_status(duplicate.duplicate_group_id, ItemStatus.READY)
            source_stats.retry += 1
            source_stats.queued += 1
            stats.note(f"queued_retry:{raw.source_name}:{raw.url}")
            return
        if duplicate.is_duplicate:
            normalized.duplicate_group_id = duplicate.duplicate_group_id
            normalized.is_primary_story = False
            item_id = self.db.insert_discovered_item(normalized, status=ItemStatus.DUPLICATE)
            source_stats.duplicate += 1
            stats.note(f"duplicate:{duplicate.reason}:{raw.source_name}:{raw.url}")
            if item_id is None:
                return
            return

        await self._enrich_raw_item_if_needed(raw, source, enrich_budget)
        normalized = self.extractor.normalize(raw, source_id, result)
        if self._is_too_old_for_publishing(normalized):
            self.db.insert_discovered_item(normalized, status=ItemStatus.IRRELEVANT)
            source_stats.too_old += 1
            stats.note(f"too_old:{raw.source_name}:{raw.url}")
            return

        item_id = self.db.insert_discovered_item(normalized, status=ItemStatus.READY)
        if item_id is None:
            try:
                item_id = self.db.reactivate_irrelevant_item(normalized, status=ItemStatus.READY)
            except Exception as exc:  # one bad row must not abort the whole run
                log.warning("reactivate_failed", source=raw.source_name, url=raw.url, error=str(exc))
                item_id = None
            if item_id is None:
                return
            stats.note(f"reactivated_previously_irrelevant:{raw.source_name}:{raw.url}")
        self.dedup.record_seen(item_id, normalized.title, normalized.similarity_key)
        source_stats.queued += 1
        stats.note(f"queued_for_publish:{raw.source_name}:{raw.url}")

    def _extract_item_image_url(self, raw_body: str | None, raw_snippet: str | None) -> str:
        raw_value = f"{raw_body or ''}\n{raw_snippet or ''}"
        marker = "image_url="
        if marker in raw_value:
            return raw_value.split(marker, 1)[1].split("\n", 1)[0].strip()
        return ""

    def _is_breaking_item(self, item) -> bool:
        if item.category == "emergency":
            return True
        if item.source_name == "Air Force UA Telegram":
            return True
        lowered = (item.title or "").casefold()
        return any(
            token in lowered
            for token in ("терміново", "повітряна тривога", "ракетна небезпека", "пуски ракет", "зліт міг-31", "вибухи в")
        )

    def _is_same_day_live_appearance(self, item, now: datetime | None = None) -> bool:
        """Fast-track today's first live performance or radio appearance of a tracked star."""
        if self.settings.content_scope != "stars":
            return False
        if not (item.matched_entities or item.primary_entity):
            return False
        if "source_kind=ticket" in (item.raw_body or ""):
            return False
        if not is_radio_or_live_performance(item.source_name, item.title, item.raw_snippet):
            return False
        if item.published_at is None:
            return False
        ref = (now or datetime.now(UTC)).astimezone(KYIV_TZ)
        pub = item.published_at
        if pub.tzinfo is None:
            pub = pub.replace(tzinfo=UTC)
        return pub.astimezone(KYIV_TZ).date() == ref.date()

    def _is_quiet_hours(self, now: datetime | None = None) -> bool:
        if not self.settings.quiet_hours_enabled:
            return False
        hour = (now or datetime.now(UTC)).astimezone(KYIV_TZ).hour
        start = self.settings.quiet_hours_start
        end = self.settings.quiet_hours_end
        if start == end:
            return False
        if start > end:
            return hour >= start or hour < end
        return start <= hour < end

    async def _publish_ready_queue(self, stats: RunStats, max_items: int | None = None) -> None:
        # Preview mode does not change item statuses, so we avoid an infinite loop.
        single_pass = self.settings.preview_mode or not (
            self.settings.auto_publish or self.settings.telegram_admin_chat_id
        )
        # Process scheduled paid ads and 1/24 or 2/48 auto-deletions before organic posts.
        ad_state = await self.monetization.process_ad_lifecycle()
        if ad_state.get("published_ads"):
            stats.note(f"ad_published:{ad_state['published_ads']}")
        if ad_state.get("deleted_ads"):
            stats.note(f"ad_deleted:{ad_state['deleted_ads']}")
        top_hold_active = bool(ad_state.get("top_hold_active"))
        if top_hold_active:
            stats.note("ad_top_hold_active")

        quiet_now = self._is_quiet_hours()
        if quiet_now:
            stats.note("quiet_hours_active")

        last_channel_post_at = self._last_published_at or self.db.last_published_post_at()

        self.db.deduplicate_ready_queue()
        recent_pub = self.db.recent_published_items(limit=200)
        published_urls: set[str] = {row["canonical_url"] for row in recent_pub if row.get("canonical_url")}
        published_sim_keys: list[str] = [row["similarity_key"] for row in recent_pub if row.get("similarity_key")]
        recent_entity_stories: list[tuple[str, str]] = [
            (str(row.get("artist_main") or row.get("primary_entity") or ""), str(row.get("similarity_key") or ""))
            for row in recent_pub[:40]
            if (row.get("artist_main") or row.get("primary_entity")) and row.get("similarity_key")
        ]
        recent_entity_times: dict[str, datetime] = {}
        for row in recent_pub[:60]:
            ent = str(row.get("artist_main") or row.get("primary_entity") or "").strip()
            pub_raw = row.get("published_at")
            if ent and pub_raw and ent not in recent_entity_times:
                try:
                    dt = datetime.fromisoformat(str(pub_raw).replace("Z", "+00:00"))
                    recent_entity_times[ent] = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
                except Exception:
                    pass
        published_images: set[str] = {
            img
            for row in recent_pub[:50]
            if (img := self._extract_item_image_url(row.get("raw_body"), row.get("raw_snippet")))
        }
        fuzzy_limit = min(self.settings.fuzzy_dup_threshold, 84)

        if quiet_now and self.settings.instagram_during_quiet_hours:
            await self._instagram_quiet_hours_post(stats, published_urls, published_sim_keys, fuzzy_limit)

        p1_names = {e.name for e in self.db.get_tracked_entities() if e.priority == "P1"}
        perf_ctx = load_performance_context(self.db)
        perf_boost_entities = set(perf_ctx.get("boost_entities") or [])
        self.rewriter.performance_hint = str(perf_ctx.get("prompt_context") or "").strip()
        attempted = 0
        while True:
            if max_items is not None and attempted >= max_items:
                break
            wave_size = max(self.settings.max_publish_per_run or 50, 1)
            if max_items is not None:
                wave_size = min(wave_size, max_items - attempted)
            if self.settings.min_post_interval_minutes > 0:
                wave_size = 1
            candidates = self.db.ready_items_for_publish(limit=max(wave_size * 20, 100))
            if not candidates:
                break
            # Put breaking/corroborated (score >= 100 or emergency) and today's live/radio star appearances
            # at the very front, then whitelist P1 stories, keeping newest-first within tiers.
            candidates.sort(
                key=lambda pair: (
                    1
                    if (
                        self._is_breaking_item(pair[1])
                        or self._is_same_day_live_appearance(pair[1])
                        or pair[1].relevance_score >= 100
                    )
                    else 0,
                    1 if p1_names.intersection(pair[1].matched_entities or []) else 0,
                    1 if perf_boost_entities.intersection(pair[1].matched_entities or []) else 0,
                    (pair[1].published_at or datetime.min.replace(tzinfo=UTC)).astimezone(UTC)
                    if pair[1].published_at
                    else datetime.min.replace(tzinfo=UTC),
                    pair[0],
                ),
                reverse=True,
            )
            fresh_candidates: list[tuple[int, object]] = []
            wave_urls: set[str] = set()
            wave_sim_keys: list[str] = []
            wave_images: set[str] = set()
            for item_id, item in candidates:
                if self._is_too_old_for_publishing(item):
                    self.db.mark_item_status(item_id, ItemStatus.IRRELEVANT)
                    stats.note(f"expired_before_publish:{item.source_name}:{item.url}")
                    continue
                if not self._passes_open_scope_recheck(item):
                    self.db.mark_item_status(item_id, ItemStatus.IRRELEVANT)
                    stats.note(f"open_scope_rejected_before_publish:{item.source_name}:{item.url}")
                    continue
                is_breaking = self._is_breaking_item(item)
                is_live_today = self._is_same_day_live_appearance(item)
                # Respect paid advertiser top-hold window and Kyiv quiet hours (except emergency alerts).
                if (top_hold_active or quiet_now) and not is_breaking:
                    continue
                # Respect pro-channel pacing cooldown between posts (breaking news and today's live/radio appearances use fast-track cooldown).
                cooldown_minutes = (
                    self.settings.urgent_post_interval_minutes
                    if (is_breaking or is_live_today)
                    else self.settings.min_post_interval_minutes
                )
                if cooldown_minutes > 0 and last_channel_post_at is not None:
                    elapsed_sec = (datetime.now(UTC) - last_channel_post_at.astimezone(UTC)).total_seconds()
                    required_sec = cooldown_minutes * 60
                    if elapsed_sec < required_sec:
                        stats.note(f"cooldown_active:{int(required_sec - elapsed_sec)}s")
                        continue
                img_url = self._extract_item_image_url(item.raw_body, item.raw_snippet)
                main_ent = item.matched_entities[0] if item.matched_entities else (item.primary_entity or "")
                same_entity_story_dup = (
                    self.settings.content_scope == "stars"
                    and bool(main_ent)
                    and bool(item.similarity_key)
                    and any(
                        prev_ent == main_ent and fuzz.token_set_ratio(item.similarity_key, prev_sim) >= 50
                        for prev_ent, prev_sim in recent_entity_stories
                    )
                )
                is_dup = (
                    (item.canonical_url and (item.canonical_url in published_urls or item.canonical_url in wave_urls))
                    or (img_url and (img_url in published_images or img_url in wave_images))
                    or same_entity_story_dup
                    or any(
                        fuzz.token_set_ratio(item.similarity_key, prev_key) >= fuzzy_limit
                        for prev_key in (*published_sim_keys, *wave_sim_keys)
                        if item.similarity_key and prev_key
                    )
                )
                if is_dup:
                    self.db.mark_item_status(item_id, ItemStatus.DUPLICATE)
                    stats.note(f"dedup_before_publish:{item.source_name}:{item.url}")
                    continue
                if (
                    self.settings.content_scope == "stars"
                    and self.settings.stars_entity_cooldown_minutes > 0
                    and main_ent
                    and not is_breaking
                    and main_ent in recent_entity_times
                ):
                    ent_elapsed = (datetime.now(UTC) - recent_entity_times[main_ent]).total_seconds()
                    if ent_elapsed < self.settings.stars_entity_cooldown_minutes * 60:
                        stats.note(f"entity_cooldown:{main_ent}")
                        continue
                fresh_candidates.append((item_id, item))
                if item.canonical_url:
                    wave_urls.add(item.canonical_url)
                if item.similarity_key:
                    wave_sim_keys.append(item.similarity_key)
                if img_url:
                    wave_images.add(img_url)
                if len(fresh_candidates) >= wave_size:
                    break
            if not fresh_candidates:
                break
            for item_id, item in fresh_candidates:
                stats.note(f"publishing_queued:{item.source_name}:{item.url}")
                await self._rewrite_and_publish(item_id, item, stats)
                if self._last_published_at is not None:
                    last_channel_post_at = self._last_published_at
                if item.canonical_url:
                    published_urls.add(item.canonical_url)
                if item.similarity_key:
                    published_sim_keys.append(item.similarity_key)
                img_url = self._extract_item_image_url(item.raw_body, item.raw_snippet)
                if img_url:
                    published_images.add(img_url)
                attempted += 1
            if single_pass:
                break

    async def _instagram_quiet_hours_post(
        self, stats: RunStats, published_urls: set[str], published_sim_keys: list[str], fuzzy_limit: int
    ) -> None:
        """Quiet hours: Telegram stays silent, Instagram still gets one fresh post per its own interval.

        The item stays READY, so Telegram may still publish it in the morning; Instagram never repeats it.
        """
        mirror = self.publisher.instagram
        if not mirror.enabled or mirror.blocked_reason():
            return
        recent_ig = self.db.recent_instagram_items(limit=100)
        ig_ids = {row["id"] for row in recent_ig}
        ig_urls = {row["canonical_url"] for row in recent_ig if row.get("canonical_url")}
        ig_sim_keys = [row["similarity_key"] for row in recent_ig if row.get("similarity_key")]
        candidates = self.db.ready_items_for_publish(limit=100)
        from app.services.instagram import instagram_virality_score

        candidates.sort(
            key=lambda pair: (
                instagram_virality_score(pair[1]),
                (pair[1].published_at or datetime.min.replace(tzinfo=UTC)).astimezone(UTC)
                if pair[1].published_at
                else datetime.min.replace(tzinfo=UTC),
                pair[0],
            ),
            reverse=True,
        )
        for item_id, item in candidates:
            if item_id in ig_ids or self._is_too_old_for_publishing(item) or not self._passes_open_scope_recheck(item):
                continue
            if item.canonical_url and (item.canonical_url in ig_urls or item.canonical_url in published_urls):
                continue
            if item.similarity_key and any(
                fuzz.token_set_ratio(item.similarity_key, prev) >= fuzzy_limit
                for prev in (*ig_sim_keys, *published_sim_keys)
                if prev
            ):
                continue
            image_url = self.publisher._image_url(item)
            if not image_url:
                continue
            self._refresh_recent_texts()
            rewrite = self.rewriter.rewrite(item)
            text = self.publisher.formatter.format_post(item, rewrite)
            media_id = await asyncio.to_thread(mirror.mirror, item_id, item, text, image_url)
            stats.note(f"instagram_quiet_hours:{'published' if media_id else 'failed'}:{item.source_name}:{item.url}")
            return  # one attempt per run, success or not

    def _passes_open_scope_recheck(self, item) -> bool:
        """Re-apply the current showbiz filter to queued stars items without a tracked artist."""
        if self.settings.content_scope in {"stars", "ukraine_news"} and is_russian_article(item.title, item.raw_snippet):
            return False
        if self.settings.content_scope != "stars":
            return True
        if "source_kind=ticket" in (item.raw_body or ""):
            return ticket_has_event_date(item.raw_snippet)
        if item.matched_entities:
            return True
        if self.settings.stars_require_tracked_entity:
            return False  # whitelist mode: queued items about nobody on the list are dropped
        raw = RawItem(
            source_name=item.source_name,
            source_url=item.url,
            title=item.title,
            url=item.url,
            published_at=item.published_at,
            snippet=item.raw_snippet or "",
        )
        return RelevanceEngine([], content_scope="stars", require_tracked_entity=False)._looks_like_showbiz_item(
            raw, item.category
        )

    def _write_source_monitoring(self, stats: RunStats) -> None:
        if not stats.source_breakdown:
            return

        now = datetime.now(UTC).isoformat()
        db_stem = self.settings.db_path.stem or "app"
        monitor_dir = self.settings.db_path.parent / "monitoring"
        monitor_dir.mkdir(parents=True, exist_ok=True)

        latest_path = monitor_dir / f"{db_stem}_source_health_latest.json"
        history_path = monitor_dir / f"{db_stem}_source_health_history.jsonl"

        platforms = []
        for name, data in sorted(stats.source_breakdown.items()):
            total_rejections = data.irrelevant + data.too_old + data.duplicate
            rejected_reasons: dict[str, int] = {}
            if data.irrelevant:
                rejected_reasons["irrelevant"] = data.irrelevant
            if data.too_old:
                rejected_reasons["too_old"] = data.too_old
            if data.duplicate:
                rejected_reasons["duplicate"] = data.duplicate
            if data.fetch_error:
                rejected_reasons["fetch_error"] = 1
            if data.metadata_fetch_failures:
                rejected_reasons["metadata_fetch_failed"] = data.metadata_fetch_failures

            status = "ok"
            if data.fetch_error:
                status = "failed_fetch"
            elif data.metadata_fetch_failures:
                status = "partial_failure"
            elif data.fetched == 0:
                status = "no_items"

            primary_failure_reason = ""
            if data.fetch_error:
                primary_failure_reason = data.fetch_error
            elif data.metadata_fetch_failures:
                primary_failure_reason = "article_metadata_fetch_failed"
            elif total_rejections > 0 and data.relevant == 0:
                if data.too_old:
                    primary_failure_reason = "all_items_too_old"
                elif data.duplicate:
                    primary_failure_reason = "all_items_duplicate"
                elif data.irrelevant:
                    primary_failure_reason = "all_items_irrelevant"

            platforms.append(
                {
                    "source": name,
                    "status": status,
                    "primary_failure_reason": primary_failure_reason,
                    "fetched": data.fetched,
                    "relevant": data.relevant,
                    "published": data.published,
                    "queued": data.queued,
                    "retry": data.retry,
                    "duration_ms": data.duration_ms,
                    "rejected_reasons": rejected_reasons,
                }
            )

        payload = {
            "generated_at": now,
            "profile": self.settings.app_profile,
            "content_scope": self.settings.content_scope,
            "db_path": str(self.settings.db_path),
            "totals": {
                "sources": len(platforms),
                "fetched": sum(item["fetched"] for item in platforms),
                "relevant": sum(item["relevant"] for item in platforms),
                "published": sum(item["published"] for item in platforms),
                "queued": sum(item["queued"] for item in platforms),
                "fetch_failures": sum(item["status"] == "failed_fetch" for item in platforms),
                "metadata_fetch_failures": sum(item["rejected_reasons"].get("metadata_fetch_failed", 0) for item in platforms),
            },
            "platforms": platforms,
        }

        latest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        with history_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def _refresh_recent_texts(self) -> None:
        try:
            self.rewriter.recent_texts = self.db.recent_published_texts(limit=6)
        except Exception as exc:  # never block publishing on this
            log.warning("recent_texts_failed", error=str(exc)[:200])

    async def _rewrite_and_publish(self, item_id: int, normalized, stats: RunStats) -> None:
        self._refresh_recent_texts()
        rewrite = self.rewriter.rewrite(normalized)

        if self.settings.preview_mode or not (self.settings.auto_publish or self.settings.telegram_admin_chat_id):
            log.info("preview_post", title=normalized.title, text=rewrite.text)
            return

        delay_seconds = self._effective_publish_delay_seconds()
        if delay_seconds and self._last_published_at is not None:
            elapsed_seconds = (datetime.now(UTC) - self._last_published_at).total_seconds()
            if elapsed_seconds < delay_seconds:
                await asyncio.sleep(delay_seconds - elapsed_seconds)
        publish_result = await self.publisher.publish(item_id, normalized, rewrite)
        if publish_result.sent or publish_result.dry_run:
            stats.published_count += 1
            stats.source(normalized.source_name).published += 1
            self._last_published_at = datetime.now(UTC)

    def _build_sources(self):
        configured = {row["name"]: dict(row) for row in self.db.get_enabled_sources()}
        self._source_catalog = configured
        named_factories = {
            "TSN Glamur": tsn.make_source,
            "UNIAN Lite Stars": unian.make_source,
            "Oboz Show": oboz.make_source,
            "Lux FM Stars": luxfm.make_source,
            "Viva Stars": viva.make_source,
            "Concert.ua Concerts": concert_ua.make_source,
            "Karabas Concerts": karabas.make_source,
            "Kontramarka Concerts": kontramarka.make_source,
            "TicketsBox Events": ticketsbox.make_source,
            "ICTV Fakty Entertainment": ictv_fakty.make_source,
            "Novyny LIVE Showbiz": novyny_live.make_source,
            "RBC Ukraine Lite": rbc_lite.make_source,
            "Clutch Showbiz": clutch.make_source,
            "Glavred Stars": glavred.make_source,
            "1plus1 Star Life": one_plus_one.make_star_life_source,
            "1plus1 Show": one_plus_one.make_show_source,
            "Tabloid Pravda": tabloid_pravda.make_source,
            "NV Life Celebrities": nv_life.make_source,
            "Insider UA": insider_ua.make_source,
            "UKR.NET Show Business": ukrnet_showbiz.make_source,
            "Novyny LIVE Stars": novyny_live_stars.make_source,
            "Zirky Showbiz": zirki.make_source,
            "Odna Hvylyna Showbiz": odna_hvylyna.make_source,
        }
        sources = []
        for name, row in configured.items():
            factory = named_factories.get(name)
            if factory:
                sources.append(factory(self.settings.http_timeout_seconds, self.settings.user_agent))
            else:
                sources.append(
                    build_generic_source(
                        SourceConfig(name=row["name"], base_url=row["base_url"], type=row["type"]),
                        timeout=self.settings.http_timeout_seconds,
                        user_agent=self.settings.user_agent,
                        openai_api_key=self.settings.openai_api_key,
                        openai_base_url=self.settings.openai_base_url,
                        max_age_hours=self.settings.max_item_age_hours or 8,
                    )
                )
        if self.settings.enable_instagram_discovery and self.settings.content_scope == "stars":
            sources.append(
                InstagramBusinessDiscoverySource(
                    SourceConfig(
                        name="Instagram Stars Discovery",
                        base_url="https://www.instagram.com/",
                        type="instagram_business_discovery",
                    ),
                    ig_user_id=self.settings.instagram_user_id,
                    access_token=self.settings.instagram_discovery_token or self.settings.instagram_access_token,
                    batch_size=self.settings.instagram_discovery_batch_size,
                    max_age_hours=self.settings.max_item_age_hours or 8,
                    openai_api_key=self.settings.openai_api_key,
                    openai_base_url=self.settings.openai_base_url,
                    timeout=self.settings.http_timeout_seconds,
                    user_agent=self.settings.user_agent,
                )
            )
        if self.settings.enable_instagram:
            sources.append(
                InstagramSource(
                    SourceConfig(
                        name="Instagram Social",
                        base_url="https://www.instagram.com/",
                        type="social_instagram",
                    ),
                    timeout=self.settings.http_timeout_seconds,
                    user_agent=self.settings.user_agent,
                    export_dir=self.settings.instagram_export_dir,
                    feed_url=self.settings.instagram_feed_url,
                    handles=self._instagram_handles(),
                )
            )
        return sources

    def _is_too_old_for_publishing(self, item) -> bool:
        if self.settings.max_item_age_hours <= 0:
            return False
        # Only actual upcoming ticket-marketplace listings bypass article freshness;
        # regular news/showbiz articles mentioning a concert must still be fresh.
        if "source_kind=ticket" in (item.raw_body or ""):
            return False
        if item.published_at is None:
            return self.settings.require_published_at_for_freshness
        published_at = item.published_at
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=UTC)
        age_seconds = (datetime.now(UTC) - published_at.astimezone(UTC)).total_seconds()
        return age_seconds > self.settings.max_item_age_hours * 3600

    def _instagram_handles(self) -> dict[str, str]:
        try:
            payload = json.loads(self.settings.instagram_handles_json)
        except json.JSONDecodeError:
            return {}
        return {str(key): str(value) for key, value in payload.items()} if isinstance(payload, dict) else {}


async def run_forever(settings: Settings, db: Database) -> None:
    runner = SourceRunner(settings, db)
    digest_service = DigestService(settings, db, client=runner.publisher.client)

    async def scan_loop() -> None:
        while True:
            stats = await runner.run_once(publish_queue=False)
            log.info(
                "scan_completed",
                scanned_sources=stats.scanned_sources,
                discovered=stats.discovered_count,
                relevant=stats.relevant_count,
                published=stats.published_count,
                errors=stats.error_count,
            )
            await asyncio.sleep(settings.scan_interval_minutes * 60)

    async def publish_loop() -> None:
        while True:
            now_kyiv = datetime.now(UTC).astimezone(KYIV_TZ)
            if now_kyiv.hour == 8 and now_kyiv.minute >= 30:
                await digest_service.publish_digest("morning")
            elif now_kyiv.hour == 21 and now_kyiv.minute >= 30:
                await digest_service.publish_digest("evening")
            published = await runner.publish_ready_once()
            if published == 0:
                await asyncio.sleep(15)

    await asyncio.gather(scan_loop(), publish_loop())
