"""Ukrainian news Telegram posts: суть + реакція + наслідки (без пересказу й заглушок)."""

from __future__ import annotations

import hashlib
import html
import re

from app.models import NormalizedItem
from app.utils.text import truncate

# Single hashtag per post (Ukrainian)
NEWS_HASHTAG_BY_POOL: dict[str, str] = {
    "war": "#війна",
    "politics": "#політика",
    "world": "#світ",
    "economy": "#економіка",
    "security": "#безпека",
    "infrastructure": "#новини",
    "general": "#новини",
}

_CATEGORY_EMOJI_KEY: dict[str, str] = {
    "war": "war",
    "politics": "politics",
    "world": "world",
    "economy": "economy",
    "emergency": "security",
    "tech": "infrastructure",
}

_BANNED_SUBSTRINGS: tuple[str, ...] = (
    "повідомляється",
    "основні деталі",
    "подаємо тільки перевірену рамку",
    "подаємо без висновків",
    "подаємо рамку",
    "джерело для перевірки",
    "важливо для політичного контексту україни",
    "тема набирає увагу",
    "як повідомляє джерело",
    "за даними джерела",
    "без зайвих висновків",
    "подаємо без висновків",
    "є короткий опис",
    "деталі уточнюються",
    "очікуємо більше інформації",
    "деталі поки короткі",
    "це може вплинути",
    "ситуація може змінитися",
    "ситуація може оновлюватися",
    "інфопривід у заголовку",
    "йдеться про",
)

_NUMBER_RE = re.compile(r"\d[\d\s.,]*[%€$₴]?|\d+\s*(?:млн|млрд|тис|км|км²)")
_NUMBER_WITH_UNIT_RE = re.compile(
    r"\d[\d\s.,]*(?:\s*(?:млрд|млн|тис|мільярд(?:а|ів)?|мільйон(?:а|ів)?|євро|долар(?:а|ів)?|грн|₴|€|\$|мвт|гвт|км|%))*",
    re.IGNORECASE,
)

_METADATA_IN_SNIPPET_RE = re.compile(
    r"(?:^|\s)(?:image_url|imageUrl|source_image_url)\s*=\s*\S+",
    re.IGNORECASE,
)

_READ_SITE_CTA_RES: tuple[re.Pattern[str], ...] = (
    # Use word boundaries so we do not match inside normal words (e.g. "ринку" contains "на").
    re.compile(
        r"(?i)(?:^|[\s.:;—\-|])(?:"
        r"подроб(?:иц|ност)і\s+читайте\s+на\s+сайті"
        r"|читайте\s+на\s+сайті"
        r"|детальніше\s+на\s+сайті"
        r"|деталі\s+на\s+сайті"
        r"|деталі\s+—\s*у\s+матеріалі"
        r"|деталі\s+у\s+матеріалі"
        r"|детальніше\s+—\s*за\s+посиланням"
        r"|детальніше\s+за\s+посиланням"
        r"|більше\s+за\s+посиланням"
        r"|читайте\s+повністю"
        r")(?=[\s.:;—\-|]*$)",
    ),
)


def _strip_read_site_cta_suffix(text: str) -> str:
    """Remove trailing 'read on site' boilerplate often copied from RSS snippets."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    for pattern in _READ_SITE_CTA_RES:
        # Do not strip sentence-ending '.' here — it's not CTA punctuation.
        cleaned = pattern.sub("", cleaned).strip(" \n\t:;—-|")
    return cleaned.strip()


def _drop_trailing_period(text: str) -> str:
    """Keep line natural but without a forced terminal dot."""
    out = (text or "").rstrip()
    if out.endswith("."):
        return out[:-1].rstrip()
    return out


def _looks_like_read_site_cta_only(text: str) -> bool:
    stripped = _strip_read_site_cta_suffix(text)
    if not stripped:
        return True
    return _norm_for_repeat_check(stripped) == _norm_for_repeat_check(text) and bool(
        re.search(
            r"(?i)(?:подроб|читайте\s+на\s+сайті|детальніше|деталі\s+на\s+сайті|більше\s+за\s+посиланням)",
            stripped,
        )
    )


def _pool_key_for_category(category: str) -> str:
    return _CATEGORY_EMOJI_KEY.get(category, "general")


def _rotation_seed(*parts: str) -> str:
    return "|".join(parts)


def _stable_index(seed: str, modulo: int) -> int:
    digest = hashlib.blake2b(seed.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % modulo if modulo else 0


TOPNEWS_FOOTER = '<b><a href="https://t.me/topnewsuaUKR">TOPNEWS UA</a></b>'


def news_hashtag_for_category(category: str) -> str:
    key = _pool_key_for_category(category)
    return NEWS_HASHTAG_BY_POOL[key]


def sanitize_news_copy(text: str) -> str:
    """Remove banned vague / meta-reporting phrases (defense in depth)."""
    out = text
    lowered = out.casefold()
    for phrase in _BANNED_SUBSTRINGS:
        if phrase in lowered:
            pattern = re.compile(re.escape(phrase), re.IGNORECASE)
            out = pattern.sub("", out)
            lowered = out.casefold()
    blocks = [b.strip() for b in out.split("\n\n")]
    blocks = [" ".join(b.split()) for b in blocks if b]
    return "\n\n".join(blocks)


def _strip_leading_title_repeat(text: str, title: str) -> str:
    cleaned = text
    t = title.strip()
    if not t:
        return cleaned
    for _ in range(24):
        if cleaned.casefold().startswith(t.casefold()):
            cleaned = cleaned[len(t) :].lstrip(" .—-:|\n\t")
            continue
        break
    return cleaned.strip()


def _strip_leading_prefixes(text: str, prefixes: list[str]) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    for _ in range(24):
        progressed = False
        for prefix in prefixes:
            p = (prefix or "").strip()
            if not p:
                continue
            if cleaned.casefold().startswith(p.casefold()):
                cleaned = cleaned[len(p) :].lstrip(" .—-:|\n\t")
                progressed = True
                break
        if not progressed:
            break
    return cleaned.strip()


_DANGLING_HEADLINE_TOKENS_UK: frozenset[str] = frozenset(
    {
        "проти",
        "для",
        "про",
        "на",
        "у",
        "в",
        "до",
        "від",
        "із",
        "з",
        "та",
        "і",
        "як",
        "що",
        "чи",
        "але",
        "через",
        "після",
        "перед",
        "при",
        "без",
        "над",
        "під",
        "між",
    }
)


def _extend_headline_past_dangling_token(head: str, source: str, *, soft_limit: int, hard_limit: int) -> str:
    """If headline was cut on a function word like 'проти', try to include the next token from the source."""
    head_norm = " ".join((head or "").split()).strip()
    src_norm = " ".join((source or "").split()).strip()
    if not head_norm or not src_norm:
        return head_norm
    if len(head_norm) >= len(src_norm):
        return head_norm

    idx = src_norm.casefold().find(head_norm.casefold())
    if idx != 0:
        return head_norm

    head_words = head_norm.split()
    src_words = src_norm.split()
    if len(src_words) < len(head_words) + 1:
        return head_norm

    if head_words[-1].casefold() not in _DANGLING_HEADLINE_TOKENS_UK:
        return head_norm

    if src_words[: len(head_words)] != head_words:
        return head_norm

    extended_words = list(head_words)
    pos = len(head_words)
    while pos < len(src_words):
        next_word = src_words[pos]
        candidate = " ".join([*extended_words, next_word]).strip()
        if len(candidate) > hard_limit:
            break
        extended_words.append(next_word)
        pos += 1
        if len(candidate) >= soft_limit:
            break

    return " ".join(extended_words).strip()


def _norm_for_repeat_check(text: str) -> str:
    cleaned = re.sub(r"[^\wа-яіїєґА-ЯІЇЄҐ]+", " ", text or "", flags=re.UNICODE)
    return " ".join(cleaned.casefold().split())


def _is_repeat_of_title(text: str, title: str) -> bool:
    body = _norm_for_repeat_check(text)
    head = _norm_for_repeat_check(title)
    if not body or not head:
        return False
    return body == head or body in head or head in body


def _norm_number(value: str) -> str:
    return re.sub(r"\s+", "", (value or "").casefold().replace(".", ","))


def _numbers_in(text: str) -> set[str]:
    return {
        _norm_number(match.group(0))
        for match in _NUMBER_WITH_UNIT_RE.finditer(text or "")
        if match.group(0).strip()
    }


def _remove_repeated_number_fragments(detail: str, title: str) -> str:
    title_numbers = _numbers_in(title)
    if not detail or not title_numbers:
        return detail

    parts = re.split(r"(\s*,\s+|\s+та\s+|\s+і\s+)", detail)
    cleaned: list[str] = []
    index = 0
    while index < len(parts):
        separator = parts[index - 1] if index > 0 else ""
        part = parts[index]
        if _numbers_in(part) & title_numbers:
            if cleaned and separator.strip() in {",", "та", "і"}:
                cleaned.pop()
            index += 2
            continue
        if separator and cleaned:
            cleaned.append(separator)
        cleaned.append(part)
        index += 2

    out = "".join(cleaned)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r",\s*,+", ",", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip(" ,;")


def _clean_snippet_for_pair(snippet: str) -> str:
    without_meta = _METADATA_IN_SNIPPET_RE.sub(" ", snippet or "")
    return " ".join(without_meta.split())


def _is_weak_detail_line(text: str) -> bool:
    if _looks_like_read_site_cta_only(text):
        return True
    normalized = _norm_for_repeat_check(text)
    if not normalized:
        return True
    weak = {
        "джерела",
        "джерело",
        "змі",
        "медіа",
        "за даними джерела",
        "як повідомляє джерело",
        "деталі у джерелі",
        "подія вже змінює порядок денний",
    }
    if normalized in {_norm_for_repeat_check(value) for value in weak}:
        return True
    return any(_norm_for_repeat_check(phrase) in normalized for phrase in _BANNED_SUBSTRINGS)


def _sentences_from_text(text: str) -> list[str]:
    normalized = _clean_snippet_for_pair(text)
    if not normalized:
        return []
    parts = re.split(r"(?<=[.!?…])\s+", normalized)
    return [part.strip(" \n\t-—|") for part in parts if part.strip(" \n\t-—|")]


def _supporting_detail_line(title: str, facts: list[str], headline: str | None = None, *raw_texts: str) -> str:
    """Second Telegram line: a real supporting detail/dek, not a generated filler."""
    prefixes = [p for p in (title, headline or "") if p]
    candidates: list[str] = []
    for raw in raw_texts:
        cleaned = _strip_leading_prefixes(_clean_snippet_for_pair(raw), prefixes)
        candidates.extend(_sentences_from_text(cleaned))
    candidates.extend(fact for fact in facts if not _looks_pretruncated(fact))

    for candidate in candidates:
        if _looks_pretruncated(candidate):
            continue
        body = _remove_repeated_number_fragments(candidate, title)
        body = _strip_read_site_cta_suffix(body)
        body = _short_line(body, 190).strip()
        if body and body[-1] not in ".!?…":
            body += "."
        body = _drop_trailing_period(body)
        if _is_weak_detail_line(body) or _is_repeat_of_title(body, title):
            continue
        return body
    return ""


def _fact_line_when_body_repeats_headline(title: str) -> str:
    """Один рядок «що сталося» без дослівного повтору заголовка."""
    t = " ".join(title.split()).strip(" .")
    lowered = t.casefold()
    if "зеленськ" in lowered and any(word in lowered for word in ("поговор", "обговор", "зустрів")):
        return "Президент веде координацію з партнерами."
    if any(word in lowered for word in ("скликає", "скликав", "рада", "нацбезпеки")):
        return "Уряд реагує на кризу через термінову нараду."
    if any(word in lowered for word in ("захопили", "перехопили")) and "судн" in lowered:
        return "Спробу проходу судна зупинили силою."
    if any(word in lowered for word in ("знешкодили", "ліквідували")):
        return "Сили оборони відзвітували про нові втрати ворога."
    if "мвф" in lowered or "пдв" in lowered or "фоп" in lowered:
        return "Фінансові умови для бізнесу знову переглядають."
    if any(word in lowered for word in ("ціни", "курс", "податк", "ринок")):
        return "Грошові правила для людей можуть змінитися."
    if any(word in lowered for word in ("вибор", "парламент")):
        return "Політичний баланс може змінитися після голосування."
    if any(word in lowered for word in ("відмов", "переговор")):
        return "Сторона виходить із переговорного треку."
    for sep in (" — ", " – ", " - ", ": "):
        if sep in t:
            tail = t.split(sep, 1)[1].strip(" .")
            if tail and tail.casefold() != t.casefold():
                out = tail[0].upper() + tail[1:] if len(tail) > 1 else tail.upper()
                if out[-1] not in ".!?…":
                    out += "."
                return truncate(out, 115)
    return ""


def _pair_facts(facts: list[str], title: str, snippet: str) -> tuple[str, str]:
    if len(facts) >= 2:
        return facts[0], facts[1]
    f1 = facts[0] if facts else truncate(title, 115)
    raw = _clean_snippet_for_pair(snippet)
    raw = _strip_leading_title_repeat(raw, title)
    if raw and raw.casefold() not in f1.casefold() and f1.casefold() not in raw.casefold():
        return f1, truncate(raw, 115)
    tnorm = title.casefold().strip(" .")
    fnorm = f1.casefold().strip(" .")
    if fnorm == tnorm or f1.casefold().count(tnorm) >= 2:
        f1 = _fact_line_when_body_repeats_headline(title)
    return f1, f1


def _short_line(text: str, max_chars: int = 82) -> str:
    raw = _complete_short_sentence(" ".join((text or "").split()), max_chars)
    return _trim_dangling_tail(raw)


def _complete_short_sentence(text: str, max_chars: int) -> str:
    cleaned = " ".join((text or "").split()).strip(" ,…")
    if len(cleaned) <= max_chars:
        return cleaned
    limit = max(24, max_chars)
    head = cleaned[:limit].rstrip(" ,;:—-")
    cut_at = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
    if cut_at >= 36:
        return head[: cut_at + 1].strip(" .,…")
    for sep in (", ", " — ", " – ", ": "):
        cut_at = head.rfind(sep)
        if cut_at >= 42:
            return head[:cut_at].strip(" .,…")
    space_at = head.rfind(" ")
    if space_at >= 42:
        return head[:space_at].strip(" .,…")
    return ""


def _html(value: str) -> str:
    return html.escape(value or "", quote=False)


def _html_attr(value: str) -> str:
    return html.escape(value or "", quote=True)


def _headline_candidate(text: str, max_chars: int = 86) -> str:
    cleaned = " ".join((text or "").split()).strip(" .,…")
    if len(cleaned) <= max_chars:
        return cleaned
    for sep in (": ", " — ", " – ", " - "):
        if sep in cleaned:
            first, rest = cleaned.split(sep, 1)
            if 28 <= len(first) <= max_chars:
                return first.strip(" .,…")
            combined_words: list[str] = []
            for word in rest.split():
                probe = (first + sep + " ".join([*combined_words, word])).strip()
                if len(probe) > max_chars:
                    break
                combined_words.append(word)
            if combined_words:
                return _trim_dangling_tail(first + sep + " ".join(combined_words))
    head = _complete_short_sentence(cleaned, max_chars)
    head = _extend_headline_past_dangling_token(head, cleaned, soft_limit=max_chars, hard_limit=max_chars + 24)
    return _trim_dangling_tail(head)


def _looks_pretruncated(text: str) -> bool:
    stripped = (text or "").strip()
    if "..." in stripped or "…" in stripped:
        return True
    words = stripped.split()
    return bool(words and len(words[-1]) <= 3 and stripped[-1:] not in ".!?:;)")


_DANGLING_TAIL_RE = re.compile(
    r"\s+(?:щодо|стосовно|через|після|перед|для|про|при|без|за|на|у|в|до|від|із|з|та|і|що|проти|того|який|яка|яке|які)\s*$",
    re.IGNORECASE,
)


def _trim_dangling_tail(text: str) -> str:
    out = (text or "").strip(" .,…")
    for _ in range(3):
        trimmed = _DANGLING_TAIL_RE.sub("", out).strip(" .,…")
        if trimmed == out or len(trimmed) < 28:
            break
        out = trimmed
    return out


def _reaction_headline(title: str) -> str:
    cleaned = re.sub(r"^\s*(змі|джерела|медіа)\s*:\s*", "", title, flags=re.IGNORECASE)
    lowered = cleaned.casefold()
    if "зеленськ" in lowered and any(word in lowered for word in ("поговор", "обговор")):
        return "Зеленський посилює переговори через партнерів"
    if any(word in lowered for word in ("захопили", "перехопили")) and "судн" in lowered:
        return "Судно перехопили: напруга різко зростає"
    if "мвф" in lowered and ("пдв" in lowered or "фоп" in lowered):
        return "МВФ відступив у питанні ПДВ для ФОПів"
    if "долар" in lowered or "курс" in lowered:
        return "Курс знову тисне на ринок"
    if "знешкодили" in lowered and "окупант" in lowered:
        return "Втрати РФ знову пішли вгору"
    return _headline_candidate(cleaned.strip(" ."), 86)


def _headline_prefix(category: str, title: str) -> str:
    lowered = f"{category} {title}".casefold()
    urgent_tokens = (
        "терміново",
        "атака",
        "атакували",
        "вибух",
        "дтп",
        "загин",
        "мобілізац",
        "відмов",
        "захоп",
        "перехоп",
        "зупини",
    )
    if category in {"emergency", "war", "politics", "world"} or any(token in lowered for token in urgent_tokens):
        return "❗️"
    if category in {"economy", "tech"}:
        return ""
    return ""


def _why_line(category: str, fingerprint: str) -> str:
    """Рядок після 💬 — напруга / важливість, без абстрактного «це може вплинути»."""
    key = _pool_key_for_category(category)
    variants = {
        "war": [
            "Напрямок стає гарячим для обох сторін",
            "Удари змінюють хід операції на землі",
            "Лінія фронту відчуває тиск без паузи",
        ],
        "politics": [
            "Це сигнал активізації дипломатії",
            "Союзники дивляться на чіткість домовленостей",
            "Діалог підтягує безпекові теми",
        ],
        "world": [
            "Напруга між сторонами різко зросла",
            "Морська блокада тягне за собою ризики",
            "Ескалація торкається торгових маршрутів",
        ],
        "economy": [
            "Податки й ФОПи відчують зміну режиму",
            "МВФ тримає руку на важелі ПДВ",
            "Бюджетні правила зміщуються в бік жорсткіших умов",
        ],
        "security": [
            "Людям важливо знати периметр небезпеки",
            "Тривога прив’язана до конкретної зони",
            "Служби відкривають вікно для уточнень",
        ],
        "infrastructure": [
            "Міста живуть від стабільних мереж",
            "Комунальні служби тримають дефіцит часу",
            "Постачання комплектуючих стає вузьким місцем",
        ],
        "general": [
            "Подія одразу заходить у стрічку новин",
            "Суспільна увага зміщується на факт",
            "Тема потребує короткого пояснення «нащо це»",
        ],
    }[key]
    return variants[_stable_index(_rotation_seed("why", category, fingerprint), len(variants))]


def _consequence_line(category: str, fingerprint: str) -> str:
    """Рядок після 👉 — наслідок / що змінюється, конкретно."""
    key = _pool_key_for_category(category)
    variants = {
        "war": [
            "Далі у зведенні з’являться уточнення",
            "Військові мають підтвердити масштаб",
            "Район триматимуть під посиленим контролем",
        ],
        "politics": [
            "Можливі нові домовленості з партнерами",
            "Наступні заяви покажуть план кроків",
            "Уряд має оформити позицію публічно",
        ],
        "world": [
            "Можливий новий виток конфлікту",
            "Реакція інших флотів стане видно за дні",
            "Санкції й обмін ударами лишаються на столі",
        ],
        "economy": [
            "Курс і платежі стежитимуть за рішенням",
            "Бізнес перерахує касові витрати",
            "Ціни на послуги підуть у перевірку ринку",
        ],
        "security": [
            "Графіки оновлять після обходу місця",
            "Рух обмежать до завершення робіт",
            "Офіційний канал дасть наступні цифри",
        ],
        "infrastructure": [
            "Дати відновлення озвучать після обстеження",
            "Ліміти на енергію продовжать діяти добу",
            "Нові графіки винесуть у застосунок",
        ],
        "general": [
            "Наступний рух сторін стане видно публічно",
            "Рішення суду або влади закриє питання",
            "Обговорення тримається на одному доказі",
        ],
    }[key]
    return variants[_stable_index(_rotation_seed("after", category, fingerprint), len(variants))]


def _detail_body(fact: str, title: str) -> str:
    body = _strip_read_site_cta_suffix(_short_line(fact, 190).strip())
    if body and body[-1] not in ".!?…":
        body += "."
    if _is_weak_detail_line(body):
        body = ""
    if _is_repeat_of_title(body, title):
        body = ""
    if not body:
        body = _fact_line_when_body_repeats_headline(title)
    if _is_repeat_of_title(body, title):
        body = ""
    if body and body[-1] not in ".!?…":
        body += "."
    body = _drop_trailing_period(body)
    return body


def _source_link(item: NormalizedItem) -> str | None:
    if not item.url:
        return None
    source = " ".join((item.source_name or "").split()).strip() or "джерело"
    return f'Більше в джерелі: <a href="{_html_attr(item.url)}">{_html(source)}</a>'


def build_news_blocks(item: NormalizedItem, title: str, facts: list[str], hashtag: str) -> list[str]:
    """Telegram HTML news format for TOPNEWS UA."""
    headline = _reaction_headline(title)
    f1, f2 = _pair_facts(facts, title, item.raw_snippet or item.raw_body or "")
    prefix = _headline_prefix(item.category, title)
    lead = f"{prefix}<b>{_html(headline)}</b>" if prefix else f"<b>{_html(headline)}</b>"
    body = _supporting_detail_line(title, [f1, f2, *facts], headline, item.raw_snippet, item.raw_body)
    body = _strip_read_site_cta_suffix(body)
    lines = [lead]
    if body:
        lines.append(_html(body))
    source = _source_link(item)
    if source:
        lines.append(source)
    lines.append(TOPNEWS_FOOTER)
    return lines


def build_urgent_news_lines(item: NormalizedItem, title: str, facts: list[str], hashtag: str) -> list[str]:
    f1 = facts[0] if facts else title
    headline = _reaction_headline(title)
    prefix = _headline_prefix(item.category, title)
    lead = f"{prefix}<b>{_html(headline)}</b>" if prefix else f"<b>{_html(headline)}</b>"
    lines = [lead]
    body = _supporting_detail_line(title, [*facts, f1], headline, item.raw_snippet, item.raw_body)
    body = _strip_read_site_cta_suffix(body)
    if body:
        lines.append(_html(body))
    source = _source_link(item)
    if source:
        lines.append(source)
    lines.append(TOPNEWS_FOOTER)
    return lines
