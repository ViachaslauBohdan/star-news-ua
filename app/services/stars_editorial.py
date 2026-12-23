"""Editorial format of Зірки UA posts: five story formats, length limits, closing question, hashtags."""

from __future__ import annotations

import hashlib

from app.constants import DEFAULT_TRACKED_ENTITIES
from app.models import NormalizedItem
from app.utils.text import hashtagify, normalize_for_match

BREAKING = "BREAKING NEWS"
DRAMA = "CELEBRITY DRAMA"
PERSONAL = "PERSONAL LIFE"
VIRAL = "VIRAL MOMENT"
MUSIC = "MUSIC & CONCERTS"
CHARITY = "CHARITY & SUPPORT"

# (min, max) words of the post body, by format.
WORD_LIMITS = {
    BREAKING: (25, 50),
    DRAMA: (80, 150),
    PERSONAL: (40, 90),
    VIRAL: (40, 90),
    MUSIC: (40, 80),
    CHARITY: (35, 80),
}

_BREAKING_WORDS = ("терміново", "помер", "померла", "смерть", "госпіталіз", "дтп", "затрима", "мобілізу", "загину")
_CHARITY_WORDS = ("донат", "збір", "збори", "благодійн", "волонтер", "на зсу", "для зсу", "на армію", "допомог")
_MUSIC_WORDS = ("пісн", "трек", "кліп", "альбом", "концерт", "тур ", "гастрол", "квитк", "євробачен", "реліз", "сингл")
_DRAMA_WORDS = ("конфлікт", "посвар", "звинуват", "скандал", "суд", "розкритикув", "образил", "образила", "хейт", "відповів", "відповіла", "висміял")
_PERSONAL_WORDS = ("весілл", "розлуч", "вагітн", "дитин", "сина", "доньк", "чоловік", "дружин", "кохан", "роман", "освідч", "заручи", "стосунк", "пара ")
_VIRAL_WORDS = ("відео", "reels", "tiktok", "тікток", "вірусн", "з'явил", "зʼявил", "вбранн", "сукн", "образ", "фото", "мережу підірв")

QUESTIONS = {
    BREAKING: [
        "Очікували такого повороту, чи це повна несподіванка?",
        "Як думаєте, чим це обернеться далі — пишіть свою версію?",
        "Це справді важлива новина чи скоро про неї забудуть?",
        "На вашу думку, це правильне рішення зірки чи помилка?",
    ],
    DRAMA: [
        "На чиєму ви боці в цій історії — підтримуєте зірку чи це вже перебір?",
        "Це щирий конфлікт чи прогрів заради хайпу — як думаєте?",
        "Чи варто було виносити цю сварку на публіку, чи краще вирішувати тихо?",
        "Хто тут має рацію, а хто перегнув палицю — пишіть у коментарях?",
    ],
    PERSONAL: [
        "Вірите, що це щиро й надовго, чи черговий піар-хід?",
        "Підтримуєте такий вибір зірки чи новина вас здивувала?",
        "Чи варто ділитися таким особистим у мережі, чи краще тримати в таємниці?",
        "Як вам такі зміни в житті зірки — раді за неї чи скептично?",
    ],
    VIRAL: [
        "Образ на 10/10 чи вже занадто — оцініть у коментарях?",
        "Повторили б таке, чи це круто лише для сцени й камер?",
        "Це реально стильно чи просто спроба привернути увагу?",
        "Залетіло в рекомендації заслужено чи перебільшений хайп?",
    ],
    MUSIC: [
        "Підете на концерт, чи ціни на квитки зараз кусаються?",
        "Яку пісню найбільше хотіли б почути наживо на цьому концерті?",
        "Це новий хіт сезону чи попередні треки були сильніші?",
        "Додасте в плейлист чи пройшли повз цього релізу?",
    ],
    CHARITY: [
        "Підтримуєте такі благодійні збори від українських артистів?",
        "Хто з українських зірок, на вашу думку, найбільше допомагає зборами?",
        "Як вам така ініціатива — долучаєтесь до зборів улюблених артистів?",
        "Які благодійні проєкти українських зірок вас найбільше надихають?",
    ],
}


def _text(item: NormalizedItem) -> str:
    return " " + normalize_for_match(f"{item.title} {item.raw_snippet or ''}") + " "


def is_ticket_item(item: NormalizedItem) -> bool:
    return "source_kind=ticket" in (item.raw_body or "")


def detect_format(item: NormalizedItem) -> str:
    text = _text(item)
    title = " " + normalize_for_match(item.title) + " "
    if item.category == "emergency" or any(w in title for w in _BREAKING_WORDS):
        return BREAKING
    if item.category == "charity" or any(w in text for w in _CHARITY_WORDS):
        return CHARITY
    if is_ticket_item(item) or item.category in {"concerts", "releases"}:
        return MUSIC
    if item.category == "scandal" or any(w in title for w in _DRAMA_WORDS):
        return DRAMA
    if item.category == "relationships" or any(w in title for w in _PERSONAL_WORDS):
        return PERSONAL
    if item.category == "social" or any(w in title for w in _VIRAL_WORDS):
        return VIRAL
    if any(w in title for w in _MUSIC_WORDS):
        return MUSIC
    if any(w in text for w in _VIRAL_WORDS):
        return VIRAL
    return BREAKING


def pick_question(item: NormalizedItem, fmt: str, recent_texts: list[str] | None = None) -> str:
    """A question that fits the format and was not used in the last posts."""
    bank = QUESTIONS[fmt]
    if fmt == MUSIC:
        # concert / tickets: the first two questions; a release: the last two
        bank = bank[:2] if (is_ticket_item(item) or item.category == "concerts") else bank[2:]
    recent = " ".join(recent_texts or [])
    start = int(hashlib.sha1((item.url or item.title).encode()).hexdigest(), 16) % len(bank)
    rotated = bank[start:] + bank[:start]
    for question in rotated:
        if question not in recent:
            return question
    return rotated[0]


def _ukrainian_name(name: str) -> str:
    for entity in DEFAULT_TRACKED_ENTITIES:
        if entity["name"] == name:
            for alias in [entity["name"], *entity["aliases"]]:
                if not alias.endswith("*") and any("а" <= ch.lower() <= "я" or ch.lower() in "іїєґ" for ch in alias) and " " in alias:
                    return alias
            break
    return name


def entity_hashtag(name: str) -> str:
    entity = next((e for e in DEFAULT_TRACKED_ENTITIES if e["name"] == name), None)
    if entity and entity.get("category") in {"organizer", "festival", "venue"}:
        # Brands keep their own spelling: #AtlasWeekend, #ПалацСпорту.
        return "#" + "".join(ch for ch in name if ch.isalnum() or ch == "_")
    # Stage names stay as they are (#MONATIK, #YAKTAK); full names use the Ukrainian spelling (#ТінаКароль).
    if " " not in name and len(name) > 3:
        return "#" + "".join(ch for ch in name if ch.isalnum() or ch == "_")
    return hashtagify(_ukrainian_name(name))


def stars_hashtags(item: NormalizedItem, base: str) -> str:
    """2–3 relevant hashtags: the category tag(s) plus the main person on the whitelist."""
    tags = base.split()
    if item.matched_entities:
        tag = entity_hashtag(item.matched_entities[0])
        if tag not in tags and len(tag) > 2:
            tags.append(tag)
    if len(tags) < 2:
        tags.append("#шоубіз" if "#шоубіз" not in tags else "#зірки")
    return " ".join(tags[:3])
