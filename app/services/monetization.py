from __future__ import annotations

import html
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import structlog

from app.config import Settings
from app.db import Database
from app.telegram.bot_client import TelegramBotClient
from app.utils.dates import KYIV_TZ

log = structlog.get_logger()

CPA_OFFERS_KEY = "cpa_offers"

TICKET_DOMAINS = (
    "concert.ua",
    "karabas.com",
    "kontramarka.ua",
    "ticketsbox.com",
    "mticket.ua",
    "mticket.eu",
    "mticket.pl",
)


def parse_affiliate_rules(raw_json: str) -> dict[str, dict[str, str]]:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for domain, params in parsed.items():
        if isinstance(domain, str) and isinstance(params, dict):
            clean_domain = domain.strip().casefold().lstrip(".")
            clean_params = {str(k).strip(): str(v).strip() for k, v in params.items() if str(k).strip() and str(v).strip()}
            if clean_domain and clean_params:
                out[clean_domain] = clean_params
    return out


def apply_affiliate_url(url: str, affiliate_rules: dict[str, dict[str, str]]) -> tuple[str, bool]:
    """Attach partner/affiliate/UTM query parameters to matching monetizable domains."""
    if not url or not affiliate_rules:
        return url, False
    parsed = urlparse(url)
    host = (parsed.netloc or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return url, False

    matched_params: dict[str, str] | None = None
    for domain, params in affiliate_rules.items():
        if host == domain or host.endswith(f".{domain}"):
            matched_params = params
            break
    if not matched_params:
        return url, False

    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    changed = False
    for key, value in matched_params.items():
        if existing.get(key) != value:
            existing[key] = value
            changed = True
    if not changed:
        return url, True
    updated = urlunparse(parsed._replace(query=urlencode(existing)))
    return updated, True


def is_ticket_url(url: str) -> bool:
    host = (urlparse(url or "").netloc or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    return any(host == domain or host.endswith(f".{domain}") for domain in TICKET_DOMAINS)


class MonetizationService:
    def __init__(self, settings: Settings, db: Database, client: TelegramBotClient | None = None):
        self.settings = settings
        self.db = db
        self.client = client or TelegramBotClient(settings.telegram_bot_token, dry_run=settings.dry_run)

    def _target_chat(self) -> str:
        if self.settings.auto_publish:
            return self.settings.telegram_channel_id
        return self.settings.telegram_admin_chat_id or self.settings.telegram_channel_id

    def is_top_hold_active(self, now: datetime | None = None) -> bool:
        return self.db.active_top_hold_campaign(self.settings.app_profile, now=now) is not None

    async def process_ad_lifecycle(self, now: datetime | None = None) -> dict[str, Any]:
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        deleted_count = 0
        published_count = 0

        # 1. Auto-delete expired 1/24 and 2/48 sponsored posts.
        for campaign in self.db.expired_ad_campaigns_to_delete(self.settings.app_profile, now=ref):
            chat_id = campaign.get("telegram_chat_id") or self._target_chat()
            msg_id = campaign.get("telegram_message_id")
            if chat_id and msg_id:
                ok = await self.client.delete_message(str(chat_id), int(msg_id))
                if ok:
                    self.db.mark_ad_campaign_deleted(int(campaign["id"]))
                    deleted_count += 1
                    log.info("ad_campaign_deleted", campaign_id=campaign["id"], advertiser=campaign["advertiser"])

        # 2. Publish due scheduled ad campaigns (if no other paid ad currently holds top).
        if not self.is_top_hold_active(now=ref):
            due = self.db.due_ad_campaigns(self.settings.app_profile, now=ref)
            if due:
                campaign = due[0]
                target_chat = self._target_chat()
                if target_chat:
                    cta_url = campaign.get("cta_url") or None
                    cta_label = campaign.get("cta_label") or ("Детальніше ↗️" if cta_url else None)
                    result = await self.client.send_message(
                        target_chat,
                        campaign["text_html"],
                        source_url=cta_url,
                        image_url=campaign.get("image_url") or None,
                        button_label=cta_label,
                        show_button=bool(cta_url),
                    )
                    if not (result.sent or result.dry_run):
                        log.warning("ad_campaign_send_failed", campaign_id=campaign["id"], advertiser=campaign["advertiser"])
                        return {
                            "published_ads": published_count,
                            "deleted_ads": deleted_count,
                            "top_hold_active": self.is_top_hold_active(now=ref),
                        }
                    delete_hours = campaign.get("delete_after_hours")
                    delete_at = (
                        (ref + timedelta(hours=int(delete_hours))).isoformat()
                        if delete_hours is not None and int(delete_hours) > 0
                        else None
                    )
                    self.db.mark_ad_campaign_published(
                        int(campaign["id"]),
                        telegram_message_id=result.message_id,
                        telegram_chat_id=result.chat_id or target_chat,
                        published_at=ref.isoformat(),
                        delete_at=delete_at,
                    )
                    self.db.record_special_post(
                        telegram_message_id=result.message_id,
                        telegram_chat_id=result.chat_id or target_chat,
                        published_text=campaign["text_html"],
                        post_type="sponsored_ad",
                        category="money",
                        source_name=f"Ad: {campaign['advertiser']}",
                    )
                    published_count += 1
                    ig_ad_id = None
                    if campaign.get("mirror_to_instagram") and campaign.get("image_url") and self.settings.instagram_enabled and not self.settings.dry_run:
                        try:
                            from app.services.instagram import InstagramMirror, to_instagram_jpeg
                            from app.telegram.bot_client import _plain_text_fallback

                            ig = InstagramMirror(self.settings, self.db)
                            if ig.enabled:
                                ig._load_token()
                                raw_img = ig._download(str(campaign["image_url"]))
                                jpeg = to_instagram_jpeg(raw_img)
                                pub_url = ig._host_media(900000 + int(campaign["id"]), jpeg, suffix="ad.jpg")
                                ig_caption = _plain_text_fallback(str(campaign["text_html"]))
                                if cta_url:
                                    ig_caption = f"{ig_caption}\n\n🔗 {cta_url}"
                                ig_ad_id = ig._publish_single(pub_url, ig_caption[:2100])
                        except Exception as ig_exc:
                            log.warning("ad_campaign_instagram_mirror_failed", campaign_id=campaign["id"], error=str(ig_exc)[:250])
                    log.info(
                        "ad_campaign_published",
                        campaign_id=campaign["id"],
                        advertiser=campaign["advertiser"],
                        format_type=campaign["format_type"],
                        price_uah=campaign["price_uah"],
                        ig_media_id=ig_ad_id,
                    )

        return {
            "published_ads": published_count,
            "deleted_ads": deleted_count,
            "top_hold_active": self.is_top_hold_active(now=ref),
        }

    async def maybe_publish_cross_promo(self) -> bool:
        cadence = self.settings.cross_promo_every_n_posts
        sister = (self.settings.sister_channel_handle or "").strip()
        if cadence <= 0 or not sister:
            return False
        organic_count = self.db.published_post_count("organic")
        if organic_count == 0 or organic_count % cadence != 0:
            return False

        # Prevent repeating cross-promo on every 5-min cron tick while organic_count stays on the same milestone.
        last_cp = self.db.last_special_post_at("cross_promo")
        if last_cp is not None:
            last_org = self.db.last_published_post_at()
            if (last_org is not None and last_cp >= last_org) or (
                datetime.now(UTC) - last_cp.astimezone(UTC) < timedelta(hours=6)
            ):
                return False

        target_chat = self._target_chat()
        if not target_chat:
            return False
        handle_clean = sister if sister.startswith("@") else f"@{sister}"
        sister_url = f"https://t.me/{handle_clean.lstrip('@')}"

        if self.settings.content_scope == "ukraine_news":
            pitch = (
                self.settings.sister_channel_pitch
                or "Головні інсайди українського шоубізнесу, зіркові історії та афіша топових концертів без зайвого шуму."
            )
            title = "Хочете перепочити від новин?"
            cta_label = f"Підписатися на {handle_clean} ↗️"
            brand = '<b><a href="https://t.me/topnewsuaUKR">TOPNEWS UA</a></b>'
        else:
            pitch = (
                self.settings.sister_channel_pitch
                or "Головні новини України та світу за 30 секунд — тільки факти, блискавки й жодної води."
            )
            title = "Головні новини України — першими"
            cta_label = f"Читати {handle_clean} ↗️"
            brand = '<b><a href="https://t.me/uastarsnews">UA Stars News</a></b>'

        text = (
            f"✨ <b>{html.escape(title)}</b>\n\n"
            f"{html.escape(pitch)}\n\n"
            f'👉 <a href="{html.escape(sister_url, quote=True)}">{html.escape(handle_clean)}</a> · {brand}'
        )
        if not self.settings.post_emojis:
            from app.utils.text import strip_emojis

            text = strip_emojis(text)
            cta_label = strip_emojis(cta_label)
        result = await self.client.send_message(
            target_chat,
            text,
            source_url=sister_url,
            button_label=cta_label,
            show_button=True,
        )
        if not (result.sent or result.dry_run):
            return False
        self.db.record_special_post(
            telegram_message_id=result.message_id,
            telegram_chat_id=result.chat_id or target_chat,
            published_text=text,
            post_type="cross_promo",
            category="social",
            source_name=f"CrossPromo:{handle_clean}",
        )
        return True

    async def maybe_publish_cpa_offer(self, now: datetime | None = None) -> dict[str, Any]:
        """Auto-monetize unsold ad inventory with rotating CPA/referral offers (e.g. Revolut, tickets, courses)."""
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        cfg = self.db.get_channel_settings(CPA_OFFERS_KEY) or {}
        if not cfg.get("enabled"):
            return {"published": False, "reason": "disabled"}

        offers = [
            o
            for o in (cfg.get("offers") or [])
            if isinstance(o, dict) and o.get("active", True) and str(o.get("text_html") or "").strip()
        ]
        if not offers:
            return {"published": False, "reason": "no_active_offers"}

        if self.is_top_hold_active(now=ref):
            return {"published": False, "reason": "paid_ad_top_hold_active"}

        kyiv_now = ref.astimezone(KYIV_TZ)
        if kyiv_now.hour >= 23 or kyiv_now.hour < 8:
            return {"published": False, "reason": "quiet_hours"}

        daily_cap = max(1, min(int(cfg.get("daily_cap") or 1), 3))
        today_kyiv = kyiv_now.strftime("%Y-%m-%d")
        if self.db.special_post_count_today("cpa_offer", today_kyiv) >= daily_cap:
            return {"published": False, "reason": "daily_cap_reached"}

        min_gap_h = max(4, int(cfg.get("min_interval_hours") or 10))
        last_at = self.db.last_special_post_at("cpa_offer")
        if last_at is not None and (ref - last_at.astimezone(UTC)) < timedelta(hours=min_gap_h):
            return {"published": False, "reason": "cooldown_active"}

        target_chat = self._target_chat()
        if not target_chat:
            return {"published": False, "reason": "missing_target_chat"}

        last_idx = int(cfg.get("last_index") if cfg.get("last_index") is not None else -1)
        next_idx = (last_idx + 1) % len(offers)
        offer = offers[next_idx]
        text = str(offer.get("text_html") or "").strip()
        cta_url = str(offer.get("cta_url") or "").strip() or None
        cta_label = str(offer.get("cta_label") or "").strip() or ("Детальніше ↗️" if cta_url else None)
        image_url = str(offer.get("image_url") or "").strip() or None
        if not self.settings.post_emojis:
            from app.utils.text import strip_emojis

            text = strip_emojis(text)
            if cta_label:
                cta_label = strip_emojis(cta_label)

        result = await self.client.send_message(
            target_chat,
            text,
            source_url=cta_url,
            image_url=image_url,
            button_label=cta_label,
            show_button=bool(cta_url),
        )
        if not (result.sent or result.dry_run):
            return {"published": False, "reason": "send_failed"}

        self.db.record_special_post(
            telegram_message_id=result.message_id,
            telegram_chat_id=result.chat_id or target_chat,
            published_text=text,
            post_type="cpa_offer",
            category="money",
            source_name=f"CPA:{str(offer.get('title') or offer.get('id') or 'offer')[:40]}",
        )
        cfg["last_index"] = next_idx
        self.db.save_channel_settings(cfg, key=CPA_OFFERS_KEY)
        log.info("cpa_offer_published", title=offer.get("title"), idx=next_idx, message_id=result.message_id)
        return {"published": True, "title": offer.get("title"), "message_id": result.message_id}

    def format_ad_slot_pitch(self) -> str:
        contact = (self.settings.ad_contact_handle or "").strip()
        contact_line = (
            f"📩 Написати щодо розміщення: {html.escape(contact)}"
            if contact
            else "📩 Написати щодо розміщення: адміністратору каналу"
        )
        if self.settings.content_scope == "ukraine_news":
            return (
                "📢 <b>Відкрито рекламні слоти в TOPNEWS UA</b>\n\n"
                "▪️ Формати: <b>1/24</b> (1 год у топі / 24 год у стрічці), <b>2/48</b>, або без видалення\n"
                "▪️ Доступне пакетне розміщення одразу в 2 каналах (TOPNEWS UA + UA Stars News) зі знижкою 20%\n\n"
                f"{contact_line}"
            )
        return (
            "📢 <b>Відкрито рекламні та афішні слоти в UA Stars News</b>\n\n"
            "▪️ Афіші концертів, прем’єри треків, інтеграції брендів та нативні спецпроєкти\n"
            "▪️ Формати: <b>1/24</b>, <b>2/48</b>, або пакет на 2 канали (UA Stars + TOPNEWS UA) -20%\n\n"
            f"{contact_line}"
        )

    def format_media_kit(self) -> dict[str, Any]:
        contact = (self.settings.ad_contact_handle or "@admin").strip()
        revenue = self.db.ad_revenue_summary(self.settings.app_profile)
        organic_total = self.db.published_post_count("organic")
        is_news = self.settings.content_scope == "ukraine_news"

        if is_news:
            bio = (
                "⚡️ Головні новини України та світу — першими. Лише факти без води.\n"
                "☀️ Дайджести щодня о 08:30 та 21:30.\n"
                f"📩 Реклама / співпраця: {contact}"
            )
            channel_name = "TOPNEWS UA (@topnewsuaUKR)"
        else:
            bio = (
                "🔥 Український шоубізнес, зіркові інсайди, прем’єри та афіша концертів.\n"
                "🎟 Свіжі події й квитки щодня.\n"
                f"📩 Реклама / афіші / релізи: {contact}"
            )
            channel_name = "UA Stars News (@uastarsnews)"

        rate_card = (
            f"📊 Медіакіт: {channel_name}\n"
            f"• Опубліковано органічних постів: {organic_total}\n"
            f"• Формати реклами:\n"
            f"  — 1/24 (1 год у топі, 24 год у стрічці)\n"
            f"  — 2/48 (2 год у топі, 48 год у стрічці)\n"
            f"  — Без видалення + закріп\n"
            f"  — Пакет TOPNEWS UA + UA Stars News (-20%)\n"
            f"• Контакт для бронювання: {contact}"
        )
        return {
            "channel": channel_name,
            "recommended_bio": bio,
            "rate_card": rate_card,
            "revenue": revenue,
            "monetization_checklist": [
                "Додати канал у TGStat.com та Telemetr.io для відкритої статистики",
                "Додати канал на біржі Telega.in / Collaborator / Adsell",
                "Заповнити AD_CONTACT_HANDLE і AFFILIATE_PARAMS_JSON у GitHub Secrets / .env",
                "Бронювати рекламу командою: python -m app.main ad-add --advertiser ... --format 1/24 --price ...",
            ],
        }
