from __future__ import annotations

import html
import re

from app.models import NormalizedItem, RewriteResult
from app.services.news_format import sanitize_news_copy
from app.utils.text import strip_emojis


class TelegramFormatter:
    def __init__(
        self,
        content_scope: str = "stars",
        post_emojis: bool = False,
        post_format: str = "detailed",
        category_hashtags: bool | None = None,
        show_external_source_link: bool = True,
    ):
        self.content_scope = content_scope
        self.post_emojis = post_emojis
        self.post_format = post_format if post_format in {"detailed", "standard", "short"} else "detailed"
        # None keeps the template's own hashtag lines untouched (legacy behaviour for tests/tools).
        self.category_hashtags = category_hashtags
        self.show_external_source_link = show_external_source_link

    def format_post(self, item: NormalizedItem, rewrite: RewriteResult) -> str:
        text = rewrite.text if self.post_emojis else strip_emojis(rewrite.text)
        text = self._apply_layout(item, text)
        if self.content_scope in {"ukraine_news", "stars"}:
            text = sanitize_news_copy(text)
            if len(text) <= 3900:
                return text
            return text[:3897].rstrip() + "..."
        escaped = html.escape(text)
        if len(escaped) <= 3900:
            return escaped
        return escaped[:3897].rstrip() + "..."

    def _apply_layout(self, item: NormalizedItem, text: str) -> str:
        blocks = [block for block in text.split("\n\n") if block.strip()]
        if not blocks:
            return text
        hashtag_blocks = [b for b in blocks if _is_hashtag_block(b)]
        blocks = [b for b in blocks if not _is_hashtag_block(b)]
        footer = [b for b in blocks[1:] if _is_footer_block(b)]
        if not self.show_external_source_link and "source_kind=ticket" not in (item.raw_body or ""):
            footer = [_strip_external_source_anchor(b) for b in footer]
        body = [
            b
            for b in blocks[1:]
            if not _is_footer_block(b)
            and not _is_read_more_boilerplate(b)
            and len(re.sub(r"<[^>]+>", "", b).strip(" %.,;:!-–—«»\"'")) >= 3
        ]
        if self.post_format == "standard":
            body = [body[0].splitlines()[0]] if body else []
        elif self.post_format == "short":
            body = []
        out = [blocks[0], *body, *footer]
        if self.category_hashtags is None:
            out.extend(hashtag_blocks)
        elif self.category_hashtags:
            out.append(category_hashtag_line(item, self.content_scope))
        return "\n\n".join(out)

    def format_ad_slot(self) -> str:
        return (
            "Рекламний слот відкритий.\n\n"
            "Інтеграції, афіші, релізи та партнерські розміщення: напишіть адміністратору каналу."
        )

    def _safe_hashtags(self, hashtags: list[str]) -> list[str]:
        safe = []
        for tag in hashtags[:3]:
            clean = tag.strip()
            if not clean:
                continue
            safe.append(clean if clean.startswith("#") else f"#{clean}")
        return safe

    def _cta(self) -> str:
        if self.content_scope == "ukraine_news":
            return "Більше коротких оновлень — @topnewsuaUKR"
        return "Більше зіркових історій — @uastarsnews"


def _is_hashtag_block(block: str) -> bool:
    lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
    return bool(lines) and all(line.startswith("#") for line in lines)


_READ_MORE_RE = re.compile(
    r"^(подробиці|деталі|детальніше|більше|про\s+це|читайте|дивіться)\s+.*(на\s+сайті|у\s+матеріалі|у\s+нашому\s+матеріалі|за\s+посиланням|тут)\.?$",
    re.IGNORECASE,
)

_SOURCE_ANCHOR_RE = re.compile(
    r'Більше\s+в\s+джерелі:\s*<a\s+href="[^"]+">([^<]+)</a>',
    re.IGNORECASE,
)


_DOMAIN_DOT_RE = re.compile(r"\b([A-Za-z0-9-]+)\.(net|ua|com|org|pl|eu|info|tv|fm)\b", re.IGNORECASE)


def _strip_external_source_anchor(block: str) -> str:
    """Replace outbound news link with plain-text credit (and neutralize domain dots so Telegram won't auto-link)."""
    def _repl(match: re.Match[str]) -> str:
        name = _DOMAIN_DOT_RE.sub(r"\1·\2", match.group(1))
        return f"Джерело: {name}"

    return _SOURCE_ANCHOR_RE.sub(_repl, block)


def _is_read_more_boilerplate(block: str) -> bool:
    plain = html.unescape(re.sub(r"<[^>]+>", "", block or "")).strip()
    return bool(_READ_MORE_RE.match(plain))


def _is_footer_block(block: str) -> bool:
    lowered = block.casefold()
    return "більше в джерелі" in lowered or "t.me/uastarsnews" in lowered or "t.me/topnewsuaukr" in lowered


def category_hashtag_line(item: NormalizedItem, content_scope: str) -> str:
    from app.services.news_format import news_hashtag_for_category
    from app.services.rewrite import STARS_CATEGORY_HASHTAGS

    if content_scope == "ukraine_news":
        return news_hashtag_for_category(item.category)
    from app.services.stars_editorial import stars_hashtags

    if "source_kind=ticket" in (item.raw_body or ""):
        return stars_hashtags(item, "#квитки #концерти")
    return stars_hashtags(item, STARS_CATEGORY_HASHTAGS.get(item.category, "#шоубіз"))
