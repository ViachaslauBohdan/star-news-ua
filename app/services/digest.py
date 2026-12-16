from __future__ import annotations

import html
from datetime import UTC, datetime

from app.config import Settings
from app.db import Database
from app.services.monetization import apply_affiliate_url, parse_affiliate_rules
from app.services.news_format import _clean_source_headline
from app.telegram.bot_client import TelegramBotClient
from app.utils.dates import KYIV_TZ
from app.utils.text import strip_emojis
from app.utils.text import truncate


class DigestService:
    """Build and publish save-worthy morning & evening Telegram digests."""

    def __init__(self, settings: Settings, db: Database, client: TelegramBotClient | None = None):
        self.settings = settings
        self.db = db
        self.client = client or TelegramBotClient(settings.telegram_bot_token, dry_run=settings.dry_run)

    def _target_chat(self) -> str:
        if self.settings.auto_publish:
            return self.settings.telegram_channel_id
        return self.settings.telegram_admin_chat_id or self.settings.telegram_channel_id

    def build_digest_html(self, slot: str, items: list[dict]) -> str:
        is_news = self.settings.content_scope == "ukraine_news"
        if is_news:
            if slot == "morning":
                header = "☀️ <b>Головне на ранок — за 60 секунд</b>"
            else:
                header = "🌙 <b>Підсумки дня — головне за 60 секунд</b>"
            brand = '<b><a href="https://t.me/topnewsuaUKR">TOPNEWS UA</a></b>'
        else:
            if slot == "morning":
                header = "☀️ <b>Ранковий дайджест зіркових історій</b>"
            else:
                header = "✨ <b>Топ зіркових історій дня</b>"
            brand = '<b><a href="https://t.me/uastarsnews">UA Stars News</a></b>'

        bullets: list[str] = []
        for row in items[:6]:
            title = truncate(_clean_source_headline(str(row.get("title") or "")), 105)
            url = str(row.get("url") or "").strip()
            if not title:
                continue
            if url:
                bullets.append(f'▪️ <a href="{html.escape(url, quote=True)}">{html.escape(title)}</a>')
            else:
                bullets.append(f"▪️ {html.escape(title)}")

        if not bullets:
            return ""

        footer_parts = [brand]
        sister = (self.settings.sister_channel_handle or "").strip()
        if sister:
            handle = sister if sister.startswith("@") else f"@{sister}"
            sister_url = f"https://t.me/{handle.lstrip('@')}"
            label = "Зірки UA" if is_news else "Головні новини"
            footer_parts.append(f'{label}: <a href="{html.escape(sister_url, quote=True)}">{html.escape(handle)}</a>')
        contact = (self.settings.ad_contact_handle or "").strip()
        if contact:
            footer_parts.append(f"Реклама: {html.escape(contact)}")

        return f"{header}\n\n" + "\n".join(bullets) + "\n\n" + " · ".join(footer_parts)

    async def publish_digest(self, slot: str = "evening", *, force: bool = False, hours: int = 14) -> dict:
        clean_slot = "morning" if slot == "morning" else "evening"
        post_type = f"digest_{clean_slot}"
        today_kyiv = datetime.now(UTC).astimezone(KYIV_TZ).strftime("%Y-%m-%d")

        if not force and self.db.digest_already_published_today(post_type, today_kyiv):
            return {"published": False, "reason": "already_published_today", "slot": clean_slot}

        items = self.db.recent_published_for_digest(hours=hours, limit=6)
        if len(items) < 2:
            return {"published": False, "reason": "not_enough_items", "count": len(items), "slot": clean_slot}

        text = self.build_digest_html(clean_slot, items)
        if text and not self.settings.post_emojis:
            text = strip_emojis(text)
        target_chat = self._target_chat()
        if not text or not target_chat:
            return {"published": False, "reason": "missing_target_or_text", "slot": clean_slot}

        result = await self.client.send_message(target_chat, text, show_button=False)
        self.db.record_special_post(
            telegram_message_id=result.message_id,
            telegram_chat_id=result.chat_id or target_chat,
            published_text=text,
            post_type=post_type,
            category="digest",
            source_name="Daily Digest",
        )
        return {"published": True, "slot": clean_slot, "items_count": len(items), "message_id": result.message_id}

    def build_concert_afisha_html(self, items: list[dict]) -> str:
        """Build a save-worthy weekly concert afisha (Ukraine + Europe) with affiliate ticket links."""
        rules = parse_affiliate_rules(self.settings.affiliate_params_json)
        lines: list[str] = []
        seen_titles: set[str] = set()
        for row in items:
            raw_title = _clean_source_headline(str(row.get("title") or ""))
            title = truncate(raw_title, 95)
            if not title:
                continue
            key = title.casefold()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            url = str(row.get("url") or "").strip()
            if url:
                outbound, _ = apply_affiliate_url(url, rules)
                lines.append(
                    f'🎤 <b>{html.escape(title)}</b> — <a href="{html.escape(outbound, quote=True)}">Квитки ↗️</a>'
                )
            else:
                lines.append(f"🎤 <b>{html.escape(title)}</b>")
            if len(lines) >= 7:
                break

        if len(lines) < 2:
            return ""

        header = "🎟 <b>Афіша тижня: концерти українських зірок (Україна + Європа)</b>"
        question = "<i>На чий концерт пішли б першим? Пишіть у коментарях</i>"
        brand = '<b><a href="https://t.me/uastarsnews">UA Stars News</a></b>'
        footer_parts = [brand]
        contact = (self.settings.ad_contact_handle or "").strip()
        if contact:
            footer_parts.append(f"Афіші та реклама: {html.escape(contact)}")
        return (
            f"{header}\n\n"
            + "\n".join(lines)
            + f"\n\n{question}\n\n"
            + " · ".join(footer_parts)
            + "\n\n#афіша #концерти #квитки"
        )

    async def publish_concert_afisha(self, *, force: bool = False, days: int = 14) -> dict:
        post_type = "digest_afisha"
        today_kyiv = datetime.now(UTC).astimezone(KYIV_TZ).strftime("%Y-%m-%d")
        if not force and self.db.digest_already_published_today(post_type, today_kyiv):
            return {"published": False, "reason": "already_published_today"}

        items = self.db.recent_concert_items_for_afisha(days=days, limit=12)
        if len(items) < 2:
            return {"published": False, "reason": "not_enough_concerts", "count": len(items)}

        text = self.build_concert_afisha_html(items)
        target_chat = self._target_chat()
        if not text or not target_chat:
            return {"published": False, "reason": "missing_target_or_text"}

        result = await self.client.send_message(target_chat, text, show_button=False)
        self.db.record_special_post(
            telegram_message_id=result.message_id,
            telegram_chat_id=result.chat_id or target_chat,
            published_text=text,
            post_type=post_type,
            category="concerts",
            source_name="Weekly Concert Afisha",
        )
        return {"published": True, "concerts_count": min(len(items), 7), "message_id": result.message_id}
