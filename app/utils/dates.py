from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

KYIV_TZ = ZoneInfo("Europe/Kyiv")

_MONTHS_UK_RU: dict[str, int] = {
    "січня": 1, "січень": 1, "января": 1, "январь": 1, "jan": 1, "january": 1,
    "лютого": 2, "лютий": 2, "февраля": 2, "февраль": 2, "feb": 2, "february": 2,
    "березня": 3, "березень": 3, "марта": 3, "март": 3, "mar": 3, "march": 3,
    "квітня": 4, "квітень": 4, "апреля": 4, "апрель": 4, "apr": 4, "april": 4,
    "травня": 5, "травень": 5, "мая": 5, "май": 5, "may": 5,
    "червня": 6, "червень": 6, "июня": 6, "июнь": 6, "jun": 6, "june": 6,
    "липня": 7, "липень": 7, "июля": 7, "июль": 7, "jul": 7, "july": 7,
    "серпня": 8, "серпень": 8, "августа": 8, "август": 8, "aug": 8, "august": 8,
    "вересня": 9, "вересень": 9, "сентября": 9, "сентябрь": 9, "sep": 9, "september": 9,
    "жовтня": 10, "жовтень": 10, "октября": 10, "октябрь": 10, "oct": 10, "october": 10,
    "листопада": 11, "листопад": 11, "ноября": 11, "ноябрь": 11, "nov": 11, "november": 11,
    "грудня": 12, "грудень": 12, "декабря": 12, "декабрь": 12, "dec": 12, "december": 12,
}

_DMY_TIME_RE = re.compile(
    r"(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>20\d{2})(?:[\s,T—–-]+(?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
)
_TIME_DMY_RE = re.compile(
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})[\s,—–-]+(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>20\d{2})"
)
_NAMED_MONTH_RE = re.compile(
    r"(?P<day>\d{1,2})\s+(?P<month>[а-яіїєґa-z]+)(?:\s+(?P<year>20\d{2}))?(?:[\s,—–-]+(?P<hour>\d{1,2}):(?P<minute>\d{2}))?",
    re.IGNORECASE,
)
_RELATIVE_DAY_RE = re.compile(
    r"(?P<word>сьогодні|сегодня|вчора|вчера)(?:[\s,—–-]+(?P<hour>\d{1,2}):(?P<minute>\d{2}))?",
    re.IGNORECASE,
)
_URL_DATE_RE = re.compile(
    r"/(?P<year>20\d{2})[-/](?P<month>0[1-9]|1[0-2])[-/](?P<day>0[1-9]|[12]\d|3[01])(?:/|$|\D)"
)


def parse_date(value: str | None, *, now: datetime | None = None) -> datetime | None:
    if not value:
        return None
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        return None
    for parser in (_from_iso, _from_rfc2822):
        parsed = parser(cleaned)
        if parsed:
            return parsed
    return _from_local_text(cleaned, now=now)


def extract_date_from_url(url: str | None) -> datetime | None:
    """Extract YYYY/MM/DD date embedded in article URLs (e.g. /2024/05/12/slug)."""
    if not url:
        return None
    match = _URL_DATE_RE.search(url)
    if not match:
        return None
    try:
        # Use end-of-day Kyiv time for date-only URLs so same-day articles are not falsely rejected,
        # while articles from previous days/months/years are cleanly caught as old.
        year = int(match.group("year"))
        month = int(match.group("month"))
        day = int(match.group("day"))
        return datetime(year, month, day, 23, 59, tzinfo=KYIV_TZ)
    except ValueError:
        return None


def _from_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _from_rfc2822(value: str) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (TypeError, ValueError, IndexError):
        return None


def _from_local_text(value: str, *, now: datetime | None = None) -> datetime | None:
    ref = (now or datetime.now(UTC)).astimezone(KYIV_TZ)

    rel = _RELATIVE_DAY_RE.search(value)
    if rel:
        word = rel.group("word").casefold()
        base = ref if word in {"сьогодні", "сегодня"} else ref - timedelta(days=1)
        hour = int(rel.group("hour")) if rel.group("hour") is not None else 12
        minute = int(rel.group("minute")) if rel.group("minute") is not None else 0
        try:
            return datetime(base.year, base.month, base.day, hour, minute, tzinfo=KYIV_TZ)
        except ValueError:
            return None

    for pattern in (_TIME_DMY_RE, _DMY_TIME_RE):
        match = pattern.search(value)
        if match:
            try:
                year = int(match.group("year"))
                month = int(match.group("month"))
                day = int(match.group("day"))
                hour = int(match.group("hour")) if match.group("hour") is not None else 12
                minute = int(match.group("minute")) if match.group("minute") is not None else 0
                return datetime(year, month, day, hour, minute, tzinfo=KYIV_TZ)
            except ValueError:
                return None

    named = _NAMED_MONTH_RE.search(value)
    if named:
        month = _MONTHS_UK_RU.get(named.group("month").casefold())
        if month:
            try:
                day = int(named.group("day"))
                year = int(named.group("year")) if named.group("year") else ref.year
                hour = int(named.group("hour")) if named.group("hour") is not None else 12
                minute = int(named.group("minute")) if named.group("minute") is not None else 0
                candidate = datetime(year, month, day, hour, minute, tzinfo=KYIV_TZ)
                if not named.group("year") and candidate > ref + timedelta(days=2):
                    candidate = datetime(year - 1, month, day, hour, minute, tzinfo=KYIV_TZ)
                return candidate
            except ValueError:
                return None

    return None

