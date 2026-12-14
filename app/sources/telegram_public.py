from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from app.constants import STAR_TELEGRAM_CHANNEL_OWNERS
from app.models import RawItem
from app.services.video_clipper import transcribe_short_video_url
from app.sources.base import BaseSource, SourceConfig
from app.utils.dates import parse_date
from app.utils.text import compact_whitespace
from app.utils.urls import absolute_url, is_probable_image_url

_BG_URL_RE = re.compile(r"background-image\s*:\s*url\(['\"]?([^'\")]+)['\"]?\)", re.IGNORECASE)
_TG_PROMO_LINE_RE = re.compile(
    r"(?i)(?:підписуй(?:ся|тесь)|підписатися|надіслати\s+новину|запропонувати\s+новину|читайте\s+також|"
    r"подписаться|прислать\s+новость|t\.me/|@\w{4,}\s*$)"
)
_CHANNEL_HANDLE_RE = re.compile(r"t\.me/(?:s/)?([A-Za-z0-9_]+)", re.IGNORECASE)


class TelegramPublicSource(BaseSource):
    """Scrape public Telegram channels via https://t.me/s/<username>, including video/video-note speech via Whisper."""

    def __init__(
        self,
        config: SourceConfig,
        timeout: int = 15,
        user_agent: str = "UAStarsMoneyBot/1.0",
        *,
        openai_api_key: str = "",
        openai_base_url: str = "",
        max_age_hours: int = 8,
    ):
        super().__init__(config, timeout=timeout, user_agent=user_agent)
        self.openai_api_key = (openai_api_key or "").strip()
        self.openai_base_url = (openai_base_url or "").strip()
        self.max_age_hours = max_age_hours

    def _channel_owner(self) -> tuple[str, str] | None:
        match = _CHANNEL_HANDLE_RE.search(self.config.base_url or "")
        if not match:
            return None
        return STAR_TELEGRAM_CHANNEL_OWNERS.get(match.group(1).casefold())

    def fetch_items(self) -> list[RawItem]:
        soup = self.soup()
        items: list[RawItem] = []
        limit = int(self.config.extra.get("limit", 25))
        owner = self._channel_owner()
        transcriptions_used = 0
        nodes = soup.select(".tgme_widget_message_wrap")

        # Iterate newest-first (Telegram web preview lists oldest -> newest).
        for wrap in reversed(nodes):
            link_node = wrap.select_one("a.tgme_widget_message_date")
            url = absolute_url(self.config.base_url, link_node.get("href") if link_node else "")
            if not url:
                continue
            time_node = wrap.select_one("time[datetime]")
            published_at = parse_date(time_node.get("datetime")) if time_node else None
            image_url = self._extract_tg_photo(wrap)
            video_url = self._extract_tg_video(wrap)

            text_node = wrap.select_one(".tgme_widget_message_text")
            raw_text = text_node.get_text("\n", strip=True) if text_node else ""
            lines = self._clean_message_lines(raw_text)

            # Celebrity round video notes (кружочки) or short video stories often have no caption text:
            # transcribe recent videos with Whisper so spoken revelations become publishable stories + Reels.
            is_fresh_for_whisper = (
                published_at is None
                or self.max_age_hours <= 0
                or (datetime.now(UTC) - published_at.astimezone(UTC)) <= timedelta(hours=self.max_age_hours)
            )
            if (
                video_url
                and len(" ".join(lines)) < 35
                and self.openai_api_key
                and transcriptions_used < 2
                and is_fresh_for_whisper
            ):
                clip = transcribe_short_video_url(
                    video_url,
                    api_key=self.openai_api_key,
                    base_url=self.openai_base_url,
                    session=self.session,
                )
                if clip and clip.full_text:
                    transcriptions_used += 1
                    transcript_line = compact_whitespace(clip.full_text)
                    if transcript_line:
                        lines = [*lines, f"«{transcript_line}»"] if lines else [f"«{transcript_line}»"]

            if not lines:
                continue

            title = self._extract_title(lines)
            min_title_len = 12 if owner else 20
            if len(title) < min_title_len:
                continue

            snippet = " ".join(lines[1:4]).strip() if len(lines) > 1 else ""
            if not snippet and len(lines[0]) > len(title) + 20:
                snippet = lines[0][len(title) :].lstrip(" .—-:\n")
            if not snippet and video_url and not text_node:
                snippet = lines[0]

            if owner:
                entity_name, uk_label = owner
                if uk_label.casefold() not in title.casefold() and entity_name.casefold() not in title.casefold():
                    prefix = f"{uk_label} у відеозверненні" if (video_url and not text_node) else f"{uk_label} у Telegram"
                    title = f"{prefix}: {title}"

            items.append(
                RawItem(
                    source_name=self.config.name,
                    source_url=self.config.base_url,
                    title=compact_whitespace(title),
                    url=url,
                    published_at=published_at,
                    snippet=compact_whitespace(snippet),
                    metadata={
                        **({"image_url": image_url} if image_url else {}),
                        **({"video_url": video_url} if video_url else {}),
                        **({"entity_hint": owner[0]} if owner else {}),
                        "source_kind": "telegram_public",
                        **(
                            {"category_hint": self.config.extra["category_hint"]}
                            if self.config.extra.get("category_hint")
                            else {}
                        ),
                    },
                )
            )
            if len(items) >= limit:
                break
        return items

    def _clean_message_lines(self, raw_text: str) -> list[str]:
        cleaned: list[str] = []
        for raw_line in (raw_text or "").splitlines():
            line = compact_whitespace(raw_line)
            if not line or len(line) < 4:
                continue
            if _TG_PROMO_LINE_RE.search(line) and len(line) < 120:
                continue
            cleaned.append(line)
        return cleaned

    def _extract_title(self, lines: list[str]) -> str:
        first = lines[0]
        if len(first) <= 125:
            return first
        sentence_end = re.search(r"[.!?…]\s+", first)
        if sentence_end and 24 <= sentence_end.start() <= 135:
            return first[: sentence_end.start() + 1].strip()
        return first[:125].rsplit(" ", 1)[0].strip(" ,;:—-")

    def _extract_tg_photo(self, wrap) -> str:
        selectors = (
            ".tgme_widget_message_photo_wrap, "
            ".tgme_widget_message_video_thumb, "
            ".tgme_widget_message_roundvideo_thumb"
        )
        for photo in wrap.select(selectors):
            style = photo.get("style") or ""
            match = _BG_URL_RE.search(style)
            if not match:
                continue
            candidate = absolute_url(self.config.base_url, match.group(1).strip())
            if is_probable_image_url(candidate):
                return candidate
        return ""

    def _extract_tg_video(self, wrap) -> str:
        for video in wrap.select(
            ".tgme_widget_message_video_player video, "
            ".tgme_widget_message_roundvideo_player video, "
            "video[src]"
        ):
            src = (video.get("src") or "").strip()
            if not src:
                continue
            candidate = absolute_url(self.config.base_url, src)
            if candidate.startswith("http"):
                return candidate
        return ""
