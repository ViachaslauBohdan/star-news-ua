from __future__ import annotations

import re

from app.models import RawItem
from app.sources.base import BaseSource
from app.utils.dates import parse_date
from app.utils.text import compact_whitespace
from app.utils.urls import absolute_url, is_probable_image_url

_BG_URL_RE = re.compile(r"background-image\s*:\s*url\(['\"]?([^'\")]+)['\"]?\)", re.IGNORECASE)
_TG_PROMO_LINE_RE = re.compile(
    r"(?i)(?:підписуй(?:ся|тесь)|підписатися|надіслати\s+новину|запропонувати\s+новину|читайте\s+також|"
    r"подписаться|прислать\s+новость|t\.me/|@\w{4,}\s*$)"
)


class TelegramPublicSource(BaseSource):
    """Scrape public Telegram channels via https://t.me/s/<username> with exact timestamps and photos."""

    def fetch_items(self) -> list[RawItem]:
        soup = self.soup()
        items: list[RawItem] = []
        limit = int(self.config.extra.get("limit", 25))
        nodes = soup.select(".tgme_widget_message_wrap")
        # Iterate newest-first (Telegram web preview lists oldest -> newest).
        for wrap in reversed(nodes):
            text_node = wrap.select_one(".tgme_widget_message_text")
            if not text_node:
                continue
            raw_text = text_node.get_text("\n", strip=True)
            lines = self._clean_message_lines(raw_text)
            if not lines:
                continue
            title = self._extract_title(lines)
            if len(title) < 20:
                continue
            snippet = " ".join(lines[1:4]).strip() if len(lines) > 1 else ""
            if not snippet and len(lines[0]) > len(title) + 25:
                snippet = lines[0][len(title) :].lstrip(" .—-:\n")

            link_node = wrap.select_one("a.tgme_widget_message_date")
            url = absolute_url(self.config.base_url, link_node.get("href") if link_node else "")
            if not url:
                continue
            time_node = wrap.select_one("time[datetime]")
            published_at = parse_date(time_node.get("datetime")) if time_node else None
            image_url = self._extract_tg_photo(wrap)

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
        for photo in wrap.select(".tgme_widget_message_photo_wrap, .tgme_widget_message_video_thumb"):
            style = photo.get("style") or ""
            match = _BG_URL_RE.search(style)
            if not match:
                continue
            candidate = absolute_url(self.config.base_url, match.group(1).strip())
            if is_probable_image_url(candidate):
                return candidate
        return ""
