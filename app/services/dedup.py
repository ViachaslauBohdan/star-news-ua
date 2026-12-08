from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from app.db import Database
from app.models import ItemStatus, NormalizedItem


@dataclass(slots=True)
class DuplicateCheck:
    is_duplicate: bool
    reason: str | None = None
    duplicate_group_id: int | None = None
    score: float | None = None


class DedupService:
    def __init__(self, db: Database, fuzzy_threshold: int = 88, *, use_similarity_cache: bool = False):
        self.db = db
        self.fuzzy_threshold = fuzzy_threshold
        self.use_similarity_cache = use_similarity_cache
        self._similarity_cache: list[tuple[int, str, str]] | None = None
        self._by_fingerprint: dict[str, dict] | None = None
        self._by_canonical_url: dict[str, dict] | None = None

    def reset_cache(self) -> None:
        self._similarity_cache = None
        self._by_fingerprint = None
        self._by_canonical_url = None

    def preload(self, limit: int = 5000) -> None:
        index = self.db.preload_dedup_index(limit=limit)
        self._by_fingerprint = index["by_fingerprint"]
        self._by_canonical_url = index["by_canonical_url"]
        self._similarity_cache = list(index["similarity_keys"])

    def record_seen(
        self,
        item_id: int,
        title: str,
        similarity_key: str,
        *,
        fingerprint: str | None = None,
        canonical_url: str | None = None,
        status: str = ItemStatus.READY.value,
    ) -> None:
        if self._similarity_cache is not None and similarity_key:
            self._similarity_cache.append((item_id, title, similarity_key))
        entry = {"id": item_id, "status": status, "already_published": False}
        if self._by_fingerprint is not None and fingerprint:
            self._by_fingerprint[fingerprint] = entry
        if self._by_canonical_url is not None and canonical_url:
            self._by_canonical_url[canonical_url] = entry

    def _recent_similarity_keys(self) -> list[tuple[int, str, str]]:
        if not self.use_similarity_cache:
            return self.db.recent_similarity_keys()
        if self._similarity_cache is None:
            self._similarity_cache = list(self.db.recent_similarity_keys())
        return self._similarity_cache

    def _lookup_fp(self, fingerprint: str) -> dict | None:
        if self._by_fingerprint is not None:
            return self._by_fingerprint.get(fingerprint)
        return self.db.lookup_item_by_fingerprint(fingerprint)

    def _lookup_url(self, canonical_url: str) -> dict | None:
        if self._by_canonical_url is not None:
            return self._by_canonical_url.get(canonical_url)
        return self.db.lookup_item_by_canonical_url(canonical_url)

    def is_duplicate(self, item: NormalizedItem) -> tuple[bool, str | None]:
        result = self.check_duplicate(item)
        return result.is_duplicate, result.reason

    def check_duplicate(self, item: NormalizedItem) -> DuplicateCheck:
        fp_hit = self._lookup_fp(item.fingerprint)
        if fp_hit:
            item_id = fp_hit["id"]
            status = fp_hit["status"]
            if status == ItemStatus.IRRELEVANT.value:
                return DuplicateCheck(False, "reactivate:fingerprint", item_id, 100)
            if status in {ItemStatus.READY.value, ItemStatus.FAILED.value} and not fp_hit["already_published"]:
                return DuplicateCheck(False, "retry:fingerprint", item_id, 100)
            return DuplicateCheck(True, "fingerprint", item_id, 100)
        url_hit = self._lookup_url(item.canonical_url)
        if url_hit:
            item_id = url_hit["id"]
            status = url_hit["status"]
            if status == ItemStatus.IRRELEVANT.value:
                return DuplicateCheck(False, "reactivate:canonical_url", item_id, 100)
            if status in {ItemStatus.READY.value, ItemStatus.FAILED.value} and not url_hit["already_published"]:
                return DuplicateCheck(False, "retry:canonical_url", item_id, 100)
            return DuplicateCheck(True, "canonical_url", item_id, 100)
        for existing_id, _title, similarity_key in self._recent_similarity_keys():
            score = fuzz.token_set_ratio(item.similarity_key, similarity_key)
            if score >= self.fuzzy_threshold:
                return DuplicateCheck(True, f"fuzzy:{existing_id}:{score}", existing_id, score)
        return DuplicateCheck(False)
