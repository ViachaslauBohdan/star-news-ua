from __future__ import annotations

from app.models import NormalizedItem, RawItem, RelevanceResult
from app.utils.hashing import stable_fingerprint
from app.utils.text import normalize_for_match
from app.utils.urls import canonicalize_url


class Extractor:
    def normalize(self, raw: RawItem, source_id: int | None, relevance: RelevanceResult) -> NormalizedItem:
        canonical_url = canonicalize_url(raw.url)
        similarity_key = normalize_for_match(raw.title)
        return NormalizedItem(
            source_id=source_id,
            source_name=raw.source_name,
            title=raw.title,
            url=raw.url,
            canonical_url=canonical_url,
            published_at=raw.published_at,
            raw_snippet=raw.snippet,
            raw_body=self._raw_body_with_metadata(raw),
            matched_entities=relevance.matched_entities,
            category=relevance.category,
            fingerprint=stable_fingerprint(raw.source_name, raw.title, canonical_url),
            similarity_key=similarity_key,
            primary_entity=relevance.main_entity,
            relevance_score=relevance.relevance_score,
            relevance_explanation="; ".join(relevance.reasons),
            is_primary_story=bool(relevance.main_entity),
        )

    def _raw_body_with_metadata(self, raw: RawItem) -> str:
        parts = [raw.raw_body.strip()]
        if raw.metadata.get("source_kind") == "ticket" and "source_kind=ticket" not in raw.raw_body:
            parts.append("source_kind=ticket")
        image_url = raw.metadata.get("image_url") or raw.metadata.get("imageUrl")
        if image_url:
            parts.append(f"image_url={image_url}")
        video_url = raw.metadata.get("video_url") or raw.metadata.get("videoUrl")
        if video_url:
            parts.append(f"video_url={video_url}")
        for extra_img in (raw.metadata.get("extra_image_urls") or [])[:2]:
            if extra_img:
                parts.append(f"extra_image_url={extra_img}")
        return "\n".join(part for part in parts if part)
