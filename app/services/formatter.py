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
        show_engagement_question: bool = True,
        show_fomo_footer: bool = True,
    ):
        self.content_scope = content_scope
        self.post_emojis = post_emojis
        self.post_format = post_format if post_format in {"detailed", "standard", "short"} else "detailed"
        # None keeps the template's own hashtag lines untouched (legacy behaviour for tests/tools).
        self.category_hashtags = category_hashtags
        self.show_external_source_link = show_external_source_link
        self.show_engagement_question = show_engagement_question
        self.show_fomo_footer = show_fomo_footer

    def format_post(self, item: NormalizedItem, rewrite: RewriteResult) -> str:
        text = rewrite.text if self.post_emojis else strip_emojis(rewrite.text)
        text = self._apply_layout(item, text)
        if self.content_scope in {"ukraine_news", "stars"}:
            text = sanitize_news_copy(text)
            if len(text) <= 3900:
                return text
            # Drop trailing middle blocks before ever slicing HTML so tags stay valid.
            blocks = [b for b in text.split("\n\n") if b.strip()]
            while len(blocks) > 2 and len("\n\n".join(blocks)) > 3900:
                blocks.pop(-2)
            joined = "\n\n".join(blocks)
            if len(joined) <= 3900:
                return joined
            plain = html.unescape(re.sub(r"<[^>]+>", "", joined))
            return html.escape(plain[:3897].rstrip()) + "..."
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
            footer = [_strip_external_source_anchor(b, show_fomo=self.show_fomo_footer) for b in footer]
        body = [
            b
            for b in blocks[1:]
            if not _is_footer_block(b)
            and not _is_read_more_boilerplate(b)
            and (self.show_engagement_question or not _is_question_block(b))
            and len(re.sub(r"<[^>]+>", "", b).strip(" %.,;:!-–—«»\"'")) >= 3
        ]
        if self.post_format == "standard":
            if body:
                first_block = body[0]
                m = re.match(r"^<(b|i|blockquote)>(.*)</\1>$", first_block.strip(), flags=re.DOTALL)
                if m:
                    tag, inner = m.group(1), m.group(2)
                    first_line = inner.splitlines()[0].strip()
                    body = [f"<{tag}>{first_line}</{tag}>"]
                else:
                    body = [first_block.splitlines()[0]]
            else:
                body = []
        elif self.post_format == "short":
            body = []
        headline = _capitalize_block_start(blocks[0])
        body = [_capitalize_block_start(b) for b in body]
        out = [headline, *body, *footer]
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
    r"(?:^(подробиці|деталі|детальніше|більше|про\s+це|читайте|дивіться)\s+.*(на\s+сайті|у\s+матеріалі|у\s+нашому\s+матеріалі|за\s+посиланням|тут)\.?$|"
    r"(?:—|-|–)\s*(дивіться|читайте)\s+тут\.?$)",
    re.IGNORECASE,
)

_SOURCE_PREFIX_RE = re.compile(
    r'Більше\s+в\s+джерелі:\s*<a\s+href="[^"]+">[^<]+</a>(?:\s*·\s*)?',
    re.IGNORECASE,
)


def _is_question_block(block: str) -> bool:
    plain = html.unescape(re.sub(r"<[^>]+>", "", block or "")).strip()
    return block.strip().startswith("<i>") and plain.endswith("?") and len(plain) <= 180


def _strip_external_source_anchor(block: str, *, show_fomo: bool = True) -> str:
    """Remove external source credit completely and optionally append subtle FOMO brand sign-off."""
    cleaned = _SOURCE_PREFIX_RE.sub("", block).strip()
    if show_fomo and cleaned and "t.me/uastarsnews" in cleaned.casefold() and "підпишись" not in cleaned.casefold():
        return f"{cleaned} · підпишись, щоб дізнаватися першим"
    return cleaned


_LEADING_NON_TEXT_RE = re.compile(
    r"^(?P<prefix>(?:<[^>]+>|[\s▪️•—–\-«\"„'()]+|[\U0001F300-\U0001FAFF\U00002600-\U000027BF\uFE0F\u200D])+)?(?P<first>[a-zа-яіїєґ])",
    re.UNICODE,
)


def _capitalize_block_start(block: str) -> str:
    """Ensure every line in a post block begins with a capital letter (skipping tags, handles, URLs)."""
    if not block:
        return block
    out_lines: list[str] = []
    for line in block.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith(("#", "@", "http://", "https://")):
            out_lines.append(line)
            continue
        m = _LEADING_NON_TEXT_RE.match(line)
        if m:
            prefix = m.group("prefix") or ""
            first = m.group("first")
            rest = line[m.end() :]
            # Do not alter brand tokens like iPhone / eBilet / iOS or URLs
            if not (first == "i" and rest[:1].isupper()) and not rest.startswith(("ttp://", "ttps://")):
                line = f"{prefix}{first.upper()}{rest}"
        out_lines.append(line)
    return "\n".join(out_lines)


def _is_read_more_boilerplate(block: str) -> bool:
    plain = html.unescape(re.sub(r"<[^>]+>", "", block or "")).strip()
    return bool(_READ_MORE_RE.search(plain))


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
