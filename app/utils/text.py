from __future__ import annotations

import re
import unicodedata


SPACE_RE = re.compile(r"\s+")
PUNCT_RE = re.compile(r"[^\w\sа-яА-ЯіїєґІЇЄҐёЁ-]", re.UNICODE)


def compact_whitespace(value: str | None) -> str:
    return SPACE_RE.sub(" ", value or "").strip()


def normalize_for_match(value: str | None) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = PUNCT_RE.sub(" ", text)
    return compact_whitespace(text)


def truncate(value: str, max_chars: int, suffix: str = "...") -> str:
    value = compact_whitespace(value)
    if len(value) <= max_chars:
        return value
    return value[: max_chars - len(suffix)].rstrip() + suffix


def hashtagify(value: str) -> str:
    text = normalize_for_match(value)
    parts = [part for part in re.split(r"[\s-]+", text) if part]
    return "#" + "".join(part.capitalize() for part in parts[:3])



_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"  # pictographs, emoticons, transport, symbols & pictographs ext.
    "\u2600-\u27BF"          # misc symbols, dingbats (☀ ⚡ ❗ ✨ ...)
    "\u2B00-\u2BFF"          # arrows/stars (⭐ ⬆)
    "\u2190-\u21FF"          # arrows (↗)
    "\u25A0-\u25FF"          # geometric shapes (▪ ◾)
    "\u2300-\u23FF"          # technical (⌛ ⏰)
    "\u203C\u2049\u2122\u2139"
    "\uFE0F\u200D\u20E3"    # variation selector, ZWJ, keycap
    "]+"
)


def strip_emojis(text: str) -> str:
    """Remove emoji/pictograph icons and tidy the whitespace they leave behind."""
    if not text:
        return text
    lines = []
    for line in text.split("\n"):
        cleaned = _EMOJI_RE.sub("", line)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
        # "<b> Title</b>" -> "<b>Title</b>" after a leading icon was removed inside a tag
        cleaned = re.sub(r"^(<[^>]+>)\s+", r"\1", cleaned)
        lines.append(cleaned)
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()
