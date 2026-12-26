from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import structlog

from app.config import Settings
from app.constants import DEFAULT_TRACKED_ENTITIES
from app.db import Database
from app.models import NormalizedItem
from app.telegram.bot_client import TelegramBotClient
from app.utils.dates import KYIV_TZ

log = structlog.get_logger()

POLL_ELIGIBLE_CATEGORIES = {"scandal", "relationships", "concerts", "social", "releases"}


def _display_star_name(item: NormalizedItem) -> str:
    raw = item.matched_entities[0] if item.matched_entities else (item.primary_entity or "")
    if not raw:
        return "зірки"
    for entry in DEFAULT_TRACKED_ENTITIES:
        if entry["name"] == raw:
            for alias in [entry["name"], *entry.get("aliases", [])]:
                if not alias.endswith("*") and any(
                    "а" <= ch.lower() <= "я" or ch.lower() in "іїєґ" for ch in alias
                ):
                    return alias
            break
    return raw


def build_poll_for_item(item: NormalizedItem) -> tuple[str, list[str]] | None:
    """Build a crisp native Telegram poll tailored to the published story."""
    category = item.category or "other"
    is_ticket = "source_kind=ticket" in (item.raw_body or "")
    if category not in POLL_ELIGIBLE_CATEGORIES and not is_ticket:
        return None
    star = _display_star_name(item)
    if is_ticket or category == "concerts":
        return (
            f"🎟 {star} — підете на концерт?",
            [
                "Так, уже беру квитки! 🔥",
                "Хочу, але залежить від ціни 👀",
                "Цього разу пропущу ❌",
            ],
        )
    if category == "scandal":
        return (
            f"🔥 Конфлікт навколо {star}: на чиєму ви боці?",
            [
                "Підтримую зірку 👍",
                "Перебір / хайп 👎",
                "Обидві сторони неправі 🤷‍♂️",
            ],
        )
    if category == "relationships":
        return (
            f"💔 Особисте життя {star}: як вам новина?",
            [
                "Радію за зірку ❤️",
                "Здивувало / не очікував(ла) 😮",
                "Байдуже, краще про творчість 🎵",
            ],
        )
    if category == "social":
        return (
            f"✨ Новий образ / відео {star}: як оцінюєте?",
            [
                "Вогонь, 10/10 🔥",
                "Стильно, але на любителя 👀",
                "Уже занадто 👎",
            ],
        )
    if category == "releases":
        return (
            f"🎵 Новий реліз {star}: уже послухали?",
            [
                "Хіт, у плейлист! 🔥",
                "Непогано, але бувало краще 🎧",
                "Ще не слухав(ла) 👀",
            ],
        )
    return None


class PollService:
    """Publishes 1–2 native Telegram polls per Kyiv day on top showbiz stories to boost ERR."""

    def __init__(self, settings: Settings, db: Database, client: TelegramBotClient | None = None):
        self.settings = settings
        self.db = db
        self.client = client or TelegramBotClient(settings.telegram_bot_token, dry_run=settings.dry_run)

    async def maybe_publish_poll(
        self,
        item: NormalizedItem,
        target_chat: str,
        *,
        now: datetime | None = None,
    ) -> dict:
        cap = self.settings.daily_polls_cap
        if cap <= 0 or not target_chat:
            return {"published": False, "reason": "disabled"}
        if item.relevance_score < 60 and "source_kind=ticket" not in (item.raw_body or ""):
            return {"published": False, "reason": "low_score"}

        poll = build_poll_for_item(item)
        if not poll:
            return {"published": False, "reason": "category_not_eligible"}

        ref_now = now or datetime.now(UTC)
        today_kyiv = ref_now.astimezone(KYIV_TZ).strftime("%Y-%m-%d")
        today_count = self.db.special_post_count_today("poll", today_kyiv)
        if today_count >= cap:
            return {"published": False, "reason": "daily_cap_reached", "count": today_count}

        last_poll_at = self.db.last_special_post_at("poll")
        if last_poll_at is not None:
            min_gap = timedelta(hours=self.settings.poll_min_interval_hours)
            if ref_now - last_poll_at.astimezone(UTC) < min_gap:
                return {"published": False, "reason": "poll_cooldown_active"}

        question, options = poll
        if not self.settings.dry_run:
            # Short natural pause so the poll follows the post cleanly instead of colliding in the same second.
            await asyncio.sleep(8)
        try:
            res = await self.client.send_poll(target_chat, question, options, is_anonymous=True)
        except Exception as exc:
            log.warning("telegram_poll_publish_failed", error=str(exc)[:300])
            return {"published": False, "reason": "send_error", "error": str(exc)[:200]}

        published_ok = bool(res.sent or res.dry_run)
        if published_ok:
            self.db.record_special_post(
                telegram_message_id=res.message_id,
                telegram_chat_id=res.chat_id or target_chat,
                published_text=f"POLL: {question} | {' / '.join(options)}",
                post_type="poll",
                category=item.category or "other",
                source_name="Native Poll",
            )
        return {"published": published_ok, "question": question, "message_id": res.message_id}
