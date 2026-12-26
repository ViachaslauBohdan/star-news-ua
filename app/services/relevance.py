from __future__ import annotations

import re

from app.constants import (
    CHARITY_KEYWORDS,
    CONCERT_KEYWORDS,
    ECONOMY_KEYWORDS,
    EMERGENCY_KEYWORDS,
    HEALTH_KEYWORDS,
    INTERVIEW_KEYWORDS,
    LIFESTYLE_KEYWORDS,
    MONEY_KEYWORDS,
    POLITICS_KEYWORDS,
    RELEASE_KEYWORDS,
    RELATIONSHIP_KEYWORDS,
    SCANDAL_KEYWORDS,
    SOCIAL_KEYWORDS,
    SPORTS_KEYWORDS,
    TECH_KEYWORDS,
    TV_KEYWORDS,
    WAR_KEYWORDS,
    WORLD_KEYWORDS,
)
from app.models import RawItem, RelevanceResult, TrackedEntity
from app.utils.text import normalize_for_match


OFF_TOPIC_TITLE_TOKENS = (
    "погода",
    "гороскоп",
    "знаки зодіаку",
    "знак зодіаку",
    "група крові",
    "ангел землі",
    "астролог",
    "таро",
    "нумеролог",
    "рецепт",
    "голубц",
    "пісна страва",
    "страв",
    "інгредієнт",
    "дієт",
    "схудн",
    "реклама",
    "кросворд",
    "привітання",
    "іменини",
    "з різдвом",
    "з новим роком",
    "хакер",
    "притулок у росії",
    "шахрайств",
    "яке сьогодні свято",
    "церковне свято",
    "народні прикмети",
    "тест:",
)


# Event-industry entities on the Stars list (not people).
INDUSTRY_CATEGORIES = {"organizer", "festival", "venue"}
EVENT_CATEGORIES = {"concerts", "releases", "charity"}

OPEN_SCOPE_BLOCKED_CATEGORIES = {
    "war",
    "politics",
    "world",
    "emergency",
    "economy",
    "health",
    "tech",
    "sports",
}

OPEN_SCOPE_BLOCKED_URL_SECTIONS = (
    "/other/",
    "/tsikavinki/",
    "/ukrayina/",
    "/ukraine/",
    "/politika/",
    "/politics/",
    "/svit/",
    "/world/",
    "/groshi/",
    "/economics/",
    "/finance/",
    "/nauka",
    "/tech",
    "/auto",
    "/sport",
    "/zdorov",
    "/health",
    "/horoskop",
    "/astrolog",
    "/recipes",
    "/kuhnya",
    "/video-recipe",
    "/pogoda",
    "/weather",
    "/lifehack",
    "/layfhak",
)

# Word stems that mark a story about showbiz people or their work.
SHOWBIZ_MARKERS = (
    "зірк",
    "зірок",
    "співа",
    "актор",
    "актрис",
    "ведуч",
    "блогер",
    "тіктокер",
    "інфлюенсер",
    "модел",
    "балерин",
    "музикант",
    "гурт",
    "репер",
    "продюсер",
    "режисер",
    "шоумен",
    "комік",
    "кліп",
    "пісн",
    "альбом",
    "трек",
    "концерт",
    "серіал",
    "фільм",
    "шоу",
    "холостяк",
    "євробачен",
    "нацвідбір",
    "весілл",
    "розлуч",
    "вагітн",
    "наречен",
    "коханий",
    "коханого",
    "коханою",
    "коханим",
    "роман з",
    "заручин",
    "шоубіз",
)


_TICKET_DATE_RE = re.compile(
    r"(дата:|\b\d{1,2}[./]\d{1,2}\b|\b\d{1,2}\s+(січ|лют|бер|квіт|трав|черв|лип|серп|верес|жовт|листоп|груд))",
    re.IGNORECASE,
)

RADIO_SOURCE_TOKENS = (
    "hit fm",
    "хіт fm",
    "lux fm",
    "люкс фм",
    "radio promin",
    "радіо промінь",
    "kiss fm",
    "radio roks",
    "наше радіо",
    "nrj",
)

LIVE_PERFORMANCE_TOKENS = (
    "наживо",
    "акустичн",
    "у студії",
    "в студії",
    "хеппі ранок",
    "ранкове шоу",
    "міні-концерт",
    "мініконцерт",
    "хітове відео",
    "хіт fm",
    "hit fm",
    "люкс фм",
    "lux fm",
    "радіо промінь",
)


def is_radio_or_live_performance(source_name: str | None, title: str | None, snippet: str | None = None) -> bool:
    """Detect radio studio appearances, morning shows, and live/acoustic star performances."""
    src = (source_name or "").casefold()
    text = f"{title or ''} {snippet or ''}".casefold()
    from_radio_live = any(tok in src for tok in RADIO_SOURCE_TOKENS) and (
        "youtube live" in src or "telegram" in src or any(tok in text for tok in LIVE_PERFORMANCE_TOKENS)
    )
    if from_radio_live:
        return True
    return any(tok in text for tok in LIVE_PERFORMANCE_TOKENS)

_RU_EXCLUSIVE_RE = re.compile(r"[ыэъёЫЭЪЁ]")
_UK_EXCLUSIVE_RE = re.compile(r"[іїєґІЇЄҐ]")
_CYRILLIC_WORD_RE = re.compile(r"[А-Яа-яІіЇїЄєҐґЫыЭэЪъЁё]{2,}")
_RU_MARKER_WORDS_RE = re.compile(
    r"\b(после|сколько|рассказал|рассказала|поделилась|поделился|показала\s+новую|"
    r"разошелся|разошлась|изменения|похудения|зрителями|певец|певица|ведущая|"
    r"вступил|перепалку|отношениях|почему|только\s+что|ответил\s+на|ответила\s+на)\b",
    re.IGNORECASE,
)


def is_russian_article(title: str, snippet: str | None = None) -> bool:
    """Detect Russian-language articles so they do not leak into Ukrainian channels."""
    sample = f"{title or ''} {snippet or ''}".strip()
    if not sample:
        return False
    ru_chars = len(_RU_EXCLUSIVE_RE.findall(sample))
    uk_chars = len(_UK_EXCLUSIVE_RE.findall(sample))
    if ru_chars >= 1 and uk_chars == 0:
        return True
    if ru_chars >= 3 and ru_chars > uk_chars:
        return True
    if uk_chars == 0 and len(_CYRILLIC_WORD_RE.findall(sample)) >= 6 and _RU_MARKER_WORDS_RE.search(sample):
        return True
    return False


def ticket_has_event_date(snippet: str | None) -> bool:
    return bool(_TICKET_DATE_RE.search(snippet or ""))


class RelevanceEngine:
    def __init__(
        self,
        tracked_entities: list[TrackedEntity],
        threshold: int = 60,
        content_scope: str = "stars",
        require_tracked_entity: bool = True,
    ):
        self.tracked_entities = tracked_entities
        self.threshold = threshold
        self.content_scope = content_scope
        # When False, the stars profile also accepts showbiz articles that mention no tracked entity
        # (editorial sources only; ticket listings still need a tracked artist).
        self.require_tracked_entity = require_tracked_entity

    def analyze(self, item: RawItem) -> RelevanceResult:
        url_lower = (item.url or "").casefold()
        if "://promo." in url_lower or "/promo/" in url_lower:
            return RelevanceResult(
                is_relevant=False,
                matched_entities=[],
                main_entity=None,
                category="other",
                relevance_score=0,
                reasons=["blocked:promo_url"],
            )
        if self.content_scope in {"stars", "ukraine_news"} and is_russian_article(item.title, item.snippet):
            return RelevanceResult(
                is_relevant=False,
                matched_entities=[],
                main_entity=None,
                category="other",
                relevance_score=0,
                reasons=["blocked:russian_language"],
            )
        if item.metadata.get("source_kind") == "ticket" and not ticket_has_event_date(item.snippet):
            # Artist/venue pages without a concrete date are not news: skip them.
            return RelevanceResult(
                is_relevant=False,
                matched_entities=[],
                main_entity=None,
                category="concerts",
                relevance_score=0,
                reasons=["blocked:ticket_without_date"],
            )
        haystack = normalize_for_match(" ".join([item.title, item.snippet, item.raw_body]))
        matched: list[str] = []
        reasons: list[str] = []
        for entity in self.tracked_entities:
            aliases = [entity.name, *entity.aliases]
            if any(self._contains_alias(haystack, alias) for alias in aliases):
                matched.append(entity.name)
                reasons.append(f"matched:{entity.name}")

        category = item.metadata.get("category_hint") or self.assign_category(haystack)
        if matched and self.content_scope == "stars" and item.metadata.get("source_kind") != "ticket":
            # Whitelist rule: a name on the list is not news by itself. P1 needs a real topic or the name
            # in the headline; P2 only with the name in the headline (a significant story about them).
            title_norm = normalize_for_match(item.title)
            by_name = {e.name: e for e in self.tracked_entities}

            def _in_title(name: str) -> bool:
                entity = by_name[name]
                return any(self._contains_alias(title_norm, a) for a in [entity.name, *entity.aliases])

            def _keep(name: str) -> bool:
                entity = by_name[name]
                if entity.category in INDUSTRY_CATEGORIES:
                    # Organizers, festivals and venues: news only when the story is about an event.
                    # A venue name alone (a shelter, a football match at a stadium) is not showbiz.
                    if category in EVENT_CATEGORIES:
                        return True
                    return entity.category != "venue" and _in_title(name) and category not in OPEN_SCOPE_BLOCKED_CATEGORIES
                if _in_title(name):
                    return True
                # Passing body mention of a P1 star in war/politics/tech/health/sports is off-topic for stars.
                if category in OPEN_SCOPE_BLOCKED_CATEGORIES:
                    return False
                return entity.priority == "P1" and category != "other"

            kept = [name for name in matched if _keep(name)]
            if kept != matched:
                reasons.append("whitelist:passing_mention_dropped")
            matched = kept
        elif matched and self.content_scope == "stars":
            # Ticket listings: every one names a venue and a seller, so neither alone makes it news.
            by_name = {e.name: e for e in self.tracked_entities}
            kept = [name for name in matched if by_name[name].category not in {"venue", "organizer"}]
            if kept != matched:
                reasons.append("whitelist:venue_only_ticket_dropped")
            matched = kept
        if matched:
            # People first: the main entity (headline, hashtag) is a star whenever one is named.
            cats = {e.name: e.category for e in self.tracked_entities}
            matched.sort(key=lambda name: cats.get(name) in INDUSTRY_CATEGORIES)
        score = self._score(item, matched, category)
        if matched and any(e.priority == "P1" for e in self.tracked_entities if e.name in matched):
            score = min(score + 5, 100)
            reasons.append("whitelist:p1")
        if (
            self.content_scope == "stars"
            and matched
            and item.metadata.get("source_kind") != "ticket"
            and is_radio_or_live_performance(item.source_name, item.title, item.snippet)
        ):
            if category == "other":
                category = "concerts"
            score = min(score + 18, 100)
            reasons.append("boost:radio_live_performance")
        is_aggregator_item = self.content_scope == "ukraine_news" and self._looks_like_news_item(item)
        if is_aggregator_item and not matched:
            score = max(score, self._aggregator_score(item, category))
            reasons.append("scope:ukraine_news")
        elif self.content_scope == "ukraine_news" and not self._looks_like_news_item(item):
            # Reject lifestyle/horoscope/clickbait sections even if an entity name appears in them.
            return RelevanceResult(
                is_relevant=False,
                matched_entities=[],
                main_entity=None,
                category=category,
                relevance_score=0,
                reasons=["blocked:news_editorial_filter"],
            )
        is_open_showbiz_item = (
            self.content_scope == "stars"
            and not self.require_tracked_entity
            and not matched
            and item.metadata.get("source_kind") != "ticket"
            and self._looks_like_showbiz_item(item, category)
        )
        if is_open_showbiz_item:
            score = max(score, self._showbiz_score(item, category))
            reasons.append("scope:stars_open")
        return RelevanceResult(
            is_relevant=(bool(matched) or is_aggregator_item or is_open_showbiz_item) and score >= self.threshold,
            matched_entities=matched,
            main_entity=matched[0] if matched else None,
            category=category,
            relevance_score=score,
            reasons=reasons,
        )

    def assign_category(self, normalized_text: str) -> str:
        checks = [
            ("war", WAR_KEYWORDS),
            ("politics", POLITICS_KEYWORDS),
            ("world", WORLD_KEYWORDS),
            ("emergency", EMERGENCY_KEYWORDS),
            ("charity", CHARITY_KEYWORDS),
            ("scandal", SCANDAL_KEYWORDS),
            ("relationships", RELATIONSHIP_KEYWORDS),
            ("money", MONEY_KEYWORDS),
            ("concerts", CONCERT_KEYWORDS),
            ("social", SOCIAL_KEYWORDS),
            ("releases", RELEASE_KEYWORDS),
            ("tv", TV_KEYWORDS),
            ("economy", ECONOMY_KEYWORDS),
            ("health", HEALTH_KEYWORDS),
            ("tech", TECH_KEYWORDS),
            ("sports", SPORTS_KEYWORDS),
            ("interviews", INTERVIEW_KEYWORDS),
            ("lifestyle", LIFESTYLE_KEYWORDS),
        ]
        for category, keywords in checks:
            if any(keyword in normalized_text for keyword in keywords):
                return category
        return "other"

    def _score(self, item: RawItem, matched: list[str], category: str) -> int:
        if not matched:
            return 0
        score = 55
        title_norm = normalize_for_match(item.title)
        by_name = {e.name: e for e in self.tracked_entities}
        in_title = False
        for name in matched:
            entity = by_name.get(name)
            aliases = [entity.name, *entity.aliases] if entity else [name]
            if any(self._contains_alias(title_norm, alias) for alias in aliases):
                in_title = True
                break
        if in_title:
            score += 25
        if category != "other":
            score += 10
        if item.metadata.get("source_kind") == "ticket":
            score += 15
        if len(matched) > 1:
            score += 5
        if item.snippet or item.raw_body:
            score += 5
        return min(score, 100)

    def _aggregator_score(self, item: RawItem, category: str) -> int:
        priority = int(item.metadata.get("source_priority") or 50)
        credibility = int(item.metadata.get("source_credibility") or 70)
        score = 35 + int(priority * 0.25) + int(credibility * 0.25)
        if category != "other":
            score += 10
        if item.snippet:
            score += 5
        return min(score, 100)

    def _showbiz_score(self, item: RawItem, category: str) -> int:
        score = 60
        if category != "other":
            score += 10
        if item.snippet or item.raw_body:
            score += 5
        return min(score, 90)

    def _looks_like_showbiz_item(self, item: RawItem, category: str) -> bool:
        title = normalize_for_match(item.title)
        if len(title) < 18:
            return False
        # Showbiz feeds also link to lifehacks, war, politics and incident news: never let those in.
        if category in OPEN_SCOPE_BLOCKED_CATEGORIES:
            return False
        url_lower = (item.url or "").casefold()
        if any(section in url_lower for section in OPEN_SCOPE_BLOCKED_URL_SECTIONS):
            return False
        if any(token in title for token in OFF_TOPIC_TITLE_TOKENS):
            return False
        if " тест " in f" {title} ":
            return False
        # Require an explicit showbiz/people signal in the headline or lead.
        lead = normalize_for_match(f"{item.title} {item.snippet}")
        return any(marker in lead for marker in SHOWBIZ_MARKERS)

    def _looks_like_news_item(self, item: RawItem) -> bool:
        title = normalize_for_match(item.title)
        if len(title) < 18:
            return False
        url_lower = (item.url or "").casefold()
        blocked_url_sections = (
            "/tsikavinki/",
            "/lady/",
            "/glamur/",
            "/horoskop",
            "/astrolog",
            "/shou-biznes",
            "/zvezdy/",
            "/recipes",
            "/kuhnya",
            "/moda/",
            "/krasa/",
            "/lifestyle/",
            "/currency",
            "/weather",
            "/pogoda",
            "/video-recipe",
        )
        if any(section in url_lower for section in blocked_url_sections):
            return False
        blocked_tokens = OFF_TOPIC_TITLE_TOKENS
        if any(token in title for token in blocked_tokens):
            return False
        return " тест " not in f" {title} "

    def _contains_alias(self, haystack: str, alias: str) -> bool:
        if alias.endswith("*"):
            # Stem alias: "Дурнєв*" also matches Дурнєва / Дурнєву / Дурнєвим (Ukrainian cases).
            stem = normalize_for_match(alias[:-1])
            return bool(stem) and re.search(rf"(?<!\w){re.escape(stem)}\w{{0,3}}(?!\w)", haystack, re.UNICODE) is not None
        normalized_alias = normalize_for_match(alias)
        if not normalized_alias:
            return False
        if len(normalized_alias) <= 4 or " " not in normalized_alias:
            return re.search(rf"(?<!\w){re.escape(normalized_alias)}(?!\w)", haystack, re.UNICODE) is not None
        return normalized_alias in haystack
