"""Official Instagram Graph API `business_discovery` source for monitoring Ukrainian stars' posts & Reels."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from app.models import RawItem
from app.services.instagram import ENTITY_UK_LABELS, STAR_INSTAGRAM_HANDLES
from app.services.video_clipper import transcribe_short_video_url
from app.sources.base import BaseSource, SourceConfig
from app.utils.dates import parse_date
from app.utils.text import compact_whitespace, truncate

log = structlog.get_logger()

GRAPH_FB_BASE = "https://graph.facebook.com/v21.0"


def select_round_robin_handles(
    handles_by_entity: dict[str, str],
    *,
    batch_size: int = 8,
    slot_seconds: int = 300,
    now_ts: float | None = None,
) -> list[tuple[str, str]]:
    """Deterministically pick `batch_size` (entity, handle) pairs per 5-minute window to stay under rate limits."""
    ordered = sorted((entity, handle) for entity, handle in handles_by_entity.items() if handle)
    if not ordered or batch_size <= 0:
        return []
    if batch_size >= len(ordered):
        return ordered
    ts = time.time() if now_ts is None else now_ts
    slot = int(ts // max(slot_seconds, 1))
    start = (slot * batch_size) % len(ordered)
    doubled = ordered + ordered
    return doubled[start : start + batch_size]


class InstagramBusinessDiscoverySource(BaseSource):
    """Poll public Business/Creator accounts of Ukrainian stars via official Meta `business_discovery`."""

    def __init__(
        self,
        config: SourceConfig,
        *,
        ig_user_id: str,
        access_token: str,
        handles_by_entity: dict[str, str] | None = None,
        batch_size: int = 8,
        max_age_hours: int = 8,
        openai_api_key: str = "",
        openai_base_url: str = "",
        timeout: int = 15,
        user_agent: str = "UAStarsMoneyBot/1.0",
        now_ts: float | None = None,
    ):
        super().__init__(config, timeout=timeout, user_agent=user_agent)
        self.ig_user_id = (ig_user_id or "").strip()
        self.access_token = (access_token or "").strip()
        self.handles_by_entity = handles_by_entity if handles_by_entity is not None else STAR_INSTAGRAM_HANDLES
        self.batch_size = batch_size
        self.max_age_hours = max_age_hours
        self.openai_api_key = (openai_api_key or "").strip()
        self.openai_base_url = (openai_base_url or "").strip()
        self._now_ts = now_ts

    def fetch_items(self) -> list[RawItem]:
        if not self.ig_user_id or not self.access_token:
            return []
        if self.access_token.startswith("IG"):
            # `business_discovery` is only exposed on graph.facebook.com tokens (EAA...), not IG-login tokens.
            log.info("instagram_business_discovery_skipped", reason="ig_login_token_unsupported")
            return []

        batch = select_round_robin_handles(
            self.handles_by_entity,
            batch_size=self.batch_size,
            now_ts=self._now_ts,
        )
        items: list[RawItem] = []
        transcriptions_used = 0

        for entity_name, handle in batch:
            fields = (
                f"business_discovery.username({handle})"
                "{username,name,media.limit(2){id,caption,media_type,media_product_type,"
                "media_url,thumbnail_url,timestamp,permalink,children{media_type,media_url,thumbnail_url}}}"
            )
            try:
                resp = self.session.get(
                    f"{GRAPH_FB_BASE}/{self.ig_user_id}",
                    params={"fields": fields, "access_token": self.access_token},
                    timeout=self.timeout,
                )
                payload = resp.json() if resp.content else {}
                if resp.status_code >= 400 or "error" in payload:
                    err = (payload.get("error") or {})
                    code = err.get("code")
                    # Rate limit -> stop polling remaining handles in this run cleanly.
                    if code in (4, 17, 32, 613):
                        log.warning("instagram_business_discovery_rate_limited", handle=handle, code=code)
                        break
                    log.info("instagram_business_discovery_handle_skipped", handle=handle, error=str(err.get("message", ""))[:160])
                    continue
            except Exception as exc:
                log.warning("instagram_business_discovery_error", handle=handle, error=str(exc)[:180])
                continue

            bd = payload.get("business_discovery") or {}
            media_list = ((bd.get("media") or {}).get("data")) or []
            for media in media_list:
                raw_item, did_transcribe = self._media_to_raw_item(
                    entity_name,
                    handle,
                    media,
                    allow_transcribe=(transcriptions_used < 2),
                )
                if did_transcribe:
                    transcriptions_used += 1
                if raw_item is not None:
                    items.append(raw_item)
        return items

    def _media_to_raw_item(
        self,
        entity_name: str,
        handle: str,
        media: dict[str, Any],
        *,
        allow_transcribe: bool = True,
    ) -> tuple[RawItem | None, bool]:
        permalink = compact_whitespace(str(media.get("permalink") or ""))
        if not permalink:
            return None, False

        published_at = parse_date(str(media.get("timestamp") or ""))
        if self.max_age_hours > 0 and published_at is not None:
            if datetime.now(UTC) - published_at.astimezone(UTC) > timedelta(hours=self.max_age_hours):
                return None, False

        image_url, video_url, extra_images = self._extract_media_urls(media)
        caption = compact_whitespace(str(media.get("caption") or ""))
        did_transcribe = False

        if len(caption) < 30 and video_url and allow_transcribe and self.openai_api_key:
            clip = transcribe_short_video_url(
                video_url,
                api_key=self.openai_api_key,
                base_url=self.openai_base_url,
                session=self.session,
            )
            if clip and clip.full_text:
                did_transcribe = True
                caption = f"{caption} «{clip.full_text}»".strip() if caption else f"«{clip.full_text}»"

        if len(caption) < 12:
            return None, did_transcribe

        uk_label = ENTITY_UK_LABELS.get(entity_name, entity_name)
        first_sentence = caption.split(". ", 1)[0].strip()
        head_body = truncate(first_sentence, 130)
        if uk_label.casefold() not in head_body.casefold() and entity_name.casefold() not in head_body.casefold():
            title = f"{uk_label} в Instagram: {head_body}"
        else:
            title = head_body

        return (
            RawItem(
                source_name=self.config.name,
                source_url=f"https://www.instagram.com/{handle}/",
                title=truncate(title, 180),
                url=permalink,
                published_at=published_at,
                snippet=truncate(caption, 700),
                metadata={
                    "source_kind": "social_instagram",
                    "platform": "instagram",
                    "username": handle,
                    "entity_hint": entity_name,
                    **({"image_url": image_url} if image_url else {}),
                    **({"video_url": video_url} if video_url else {}),
                    **({"extra_image_urls": extra_images} if extra_images else {}),
                },
            ),
            did_transcribe,
        )

    @staticmethod
    def _extract_media_urls(media: dict[str, Any]) -> tuple[str, str, list[str]]:
        mtype = str(media.get("media_type") or "").upper()
        media_url = str(media.get("media_url") or "").strip()
        thumb_url = str(media.get("thumbnail_url") or "").strip()

        if mtype == "VIDEO":
            return thumb_url, media_url, []
        if mtype == "CAROUSEL_ALBUM":
            children = ((media.get("children") or {}).get("data")) or []
            imgs: list[str] = []
            first_vid = ""
            for child in children:
                ctype = str(child.get("media_type") or "").upper()
                curl = str(child.get("media_url") or "").strip()
                cthumb = str(child.get("thumbnail_url") or "").strip()
                if ctype == "VIDEO" and curl and not first_vid:
                    first_vid = curl
                    if cthumb and cthumb not in imgs:
                        imgs.append(cthumb)
                elif curl and curl not in imgs:
                    imgs.append(curl)
            primary_img = imgs[0] if imgs else (thumb_url or media_url)
            return primary_img, first_vid, imgs[1:3]
        return media_url or thumb_url, "", []
