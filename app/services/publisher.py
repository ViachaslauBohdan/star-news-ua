from __future__ import annotations

import asyncio

from app.config import Settings
from app.db import Database
from app.models import ItemStatus, NormalizedItem, RewriteResult, TelegramPublishResult
from app.services.formatter import TelegramFormatter
from app.services.instagram import InstagramMirror
from app.services.monetization import (
    MonetizationService,
    apply_affiliate_url,
    is_ticket_url,
    parse_affiliate_rules,
)
from app.services.polls import PollService
from app.telegram.bot_client import TelegramBotClient


class Publisher:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.formatter = TelegramFormatter(
            settings.content_scope,
            post_emojis=settings.post_emojis,
            post_format=settings.post_format,
            category_hashtags=settings.category_hashtags,
            show_external_source_link=settings.show_external_source_link,
        )
        self.client = TelegramBotClient(settings.telegram_bot_token, dry_run=settings.dry_run)
        self.monetization = MonetizationService(settings, db, client=self.client)
        self._affiliate_rules = parse_affiliate_rules(settings.affiliate_params_json)
        self.instagram = InstagramMirror(settings, db)
        self.polls = PollService(settings, db, client=self.client)

    async def publish(self, item_id: int, item: NormalizedItem, rewrite: RewriteResult) -> TelegramPublishResult:
        if self.db.item_already_published(item_id):
            return TelegramPublishResult(sent=False, dry_run=self.settings.dry_run, text="", chat_id=None)

        outbound_url, is_affiliate = apply_affiliate_url(item.url, self._affiliate_rules)
        is_ticket = item.category == "concerts" or is_ticket_url(item.url) or "source_kind=ticket" in (item.raw_body or "")
        text = self.formatter.format_post(item, rewrite)
        if outbound_url != item.url and item.url in text:
            text = text.replace(item.url, outbound_url)

        show_button = is_ticket or is_affiliate or self.settings.show_source_inline_button
        button_label = "🎟 Купити квитки ↗️" if is_ticket else ("Детальніше ↗️" if is_affiliate else "Більше в джерелі ↗️")

        target_chat = self._target_chat()
        try:
            result = await self.client.send_message(
                target_chat,
                text,
                source_url=outbound_url,
                image_url=self._image_url(item, rewrite),
                button_label=button_label,
                show_button=show_button,
            )
        except Exception:
            self.db.mark_item_status(item_id, ItemStatus.FAILED)
            raise
        channel = (self.settings.share_button_channel or "").strip().lstrip("@")
        if channel and result.sent and result.message_id:
            await self.client.add_share_button(
                result.chat_id or target_chat,
                result.message_id,
                f"https://t.me/{channel}/{result.message_id}",
                item.title or "",
                source_url=outbound_url if show_button else None,
                source_label=button_label if show_button else None,
            )
        self.db.insert_published_post(
            discovered_item_id=item_id,
            telegram_message_id=result.message_id,
            telegram_chat_id=result.chat_id or target_chat,
            published_text=text,
            category=item.category,
            artist_main=item.matched_entities[0] if item.matched_entities else None,
            source_name=item.source_name,
        )
        self.db.mark_item_status(item_id, ItemStatus.PUBLISHED if self.settings.auto_publish else ItemStatus.NEEDS_REVIEW)
        if self.settings.auto_publish and result.sent:
            # Same post, same moment: mirror to Instagram (paced and capped inside; never breaks Telegram).
            await asyncio.to_thread(self.instagram.mirror, item_id, item, text, self._image_url(item, rewrite))
            await self.polls.maybe_publish_poll(item, result.chat_id or target_chat)
        await self._maybe_publish_ad_slot(target_chat)
        await self._maybe_publish_cross_promo()
        return result

    async def _maybe_publish_cross_promo(self) -> None:
        cadence = self.settings.cross_promo_every_n_posts
        if cadence <= 0 or not self.settings.sister_channel_handle:
            return
        organic_count = self.db.published_post_count("organic")
        if organic_count == 0 or organic_count % cadence != 0:
            return
        # Never fire a cross-promo in the exact same second as the organic post above it.
        if not self.settings.dry_run:
            await asyncio.sleep(30)
        await self.monetization.maybe_publish_cross_promo()

    def _image_url(self, item: NormalizedItem, rewrite: RewriteResult | None = None) -> str | None:
        _ = rewrite  # image_query may be used when a resolver maps query → URL
        raw_value = f"{item.raw_body or ''}\n{item.raw_snippet or ''}"
        # NormalizedItem does not persist metadata yet, so the runner copies image_url into raw_body marker when present.
        marker = "image_url="
        if marker in raw_value:
            return raw_value.split(marker, 1)[1].split("\n", 1)[0].strip() or None
        return None

    def _target_chat(self) -> str:
        if self.settings.auto_publish:
            return self.settings.telegram_channel_id
        return self.settings.telegram_admin_chat_id or self.settings.telegram_channel_id

    async def _maybe_publish_ad_slot(self, target_chat: str) -> None:
        cadence = self.settings.ad_slot_every_n_posts
        if cadence <= 0:
            return
        organic_count = self.db.published_post_count("organic")
        if organic_count == 0 or organic_count % cadence != 0:
            return
        text = self.monetization.format_ad_slot_pitch()
        result = await self.client.send_message(target_chat, text, show_button=False)
        self.db.insert_ad_slot_post(result.message_id, result.chat_id or target_chat, text)
