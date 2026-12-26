from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.db import Database
from app.models import ItemStatus, NormalizedItem, RawItem
from app.services.digest import DigestService
from app.services.monetization import MonetizationService, apply_affiliate_url, parse_affiliate_rules
from app.services.relevance import RelevanceEngine
from app.services.rewrite import RewriteService
from app.services.source_runner import RunStats, SourceRunner
from app.sources.base import SourceConfig
from app.sources.telegram_public import TelegramPublicSource


def test_telegram_public_source_parses_newest_messages_photos_and_strips_promo() -> None:
    source = TelegramPublicSource(
        SourceConfig(name="Suspilne News Telegram", base_url="https://t.me/s/suspilnenews", type="telegram_public")
    )
    html = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message_text">Старіше повідомлення про події в Україні у вівторок.</div>
      <a class="tgme_widget_message_date" href="https://t.me/suspilnenews/100">
        <time datetime="2026-12-08T10:00:00+00:00"></time>
      </a>
    </div>
    <div class="tgme_widget_message_wrap">
      <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn4.telesco.pe/file/fresh.jpg')"></a>
      <div class="tgme_widget_message_text">
        У Києві оголосили про новий енергетичний пакет допомоги.<br/>
        Обладнання надійде до кінця місяця.<br/>
        Підписуйтесь на @suspilnenews
      </div>
      <a class="tgme_widget_message_date" href="https://t.me/suspilnenews/101">
        <time datetime="2026-12-08T12:15:00+00:00"></time>
      </a>
    </div>
    """
    source.soup = lambda: source.soup_from_html(html)

    items = source.fetch_items()

    assert len(items) == 2
    assert items[0].url == "https://t.me/suspilnenews/101"
    assert items[0].published_at is not None
    assert items[0].published_at.hour == 12
    assert items[0].metadata["image_url"] == "https://cdn4.telesco.pe/file/fresh.jpg"
    assert "Підписуйтесь" not in items[0].snippet
    assert "Обладнання надійде" in items[0].snippet


def test_news_editorial_filter_blocks_tsikavinki_lady_and_horoscopes() -> None:
    engine = RelevanceEngine([], threshold=60, content_scope="ukraine_news")
    trash_url = RawItem(
        source_name="TSN Ukraine News",
        source_url="https://tsn.ua/ukrayina",
        title="Що група крові може розповісти про ваш характер: ознаки ангела землі",
        url="https://tsn.ua/tsikavinki/shcho-hrupa-krovi-3231467.html",
        snippet="Цікавий тест про характер",
        metadata={"source_priority": 90, "source_credibility": 80},
    )
    lady_url = RawItem(
        source_name="TSN Ukraine News",
        source_url="https://tsn.ua/ukrayina",
        title="Актор Гаррісон Форд відверто розповів про секрет свого шлюбу",
        url="https://tsn.ua/lady/zvezdy/harrison-ford-3238167.html",
        snippet="Подробиці інтерв'ю",
        metadata={"source_priority": 90, "source_credibility": 80},
    )
    real_news = RawItem(
        source_name="Ukrainska Pravda Telegram",
        source_url="https://t.me/s/ukrpravda_news",
        title="ЄС погодив новий пакет оборонної допомоги Україні на 2 млрд євро",
        url="https://t.me/ukrpravda_news/5001",
        snippet="Рішення ухвалили міністри оборони у Брюсселі.",
        metadata={"source_priority": 97, "source_credibility": 94},
    )

    assert engine.analyze(trash_url).is_relevant is False
    assert engine.analyze(lady_url).is_relevant is False
    assert engine.analyze(real_news).is_relevant is True


def test_affiliate_url_rewriting_appends_partner_params_cleanly() -> None:
    rules = parse_affiliate_rules(
        '{"concert.ua":{"utm_source":"uastarsnews","partner":"p42"},"mticket.ua":{"ref":"stars"}}'
    )
    tagged, matched = apply_affiliate_url("https://concert.ua/uk/event/okean-elzy?city=kyiv", rules)
    untouched, matched_other = apply_affiliate_url("https://pravda.com.ua/news/123", rules)

    assert matched is True
    assert "city=kyiv" in tagged
    assert "utm_source=uastarsnews" in tagged
    assert "partner=p42" in tagged
    assert matched_other is False
    assert untouched == "https://pravda.com.ua/news/123"


def test_ad_campaign_lifecycle_publish_top_hold_autodelete_and_revenue(tmp_path: Path) -> None:
    db = Database(tmp_path / "ads.db")
    db.migrate()
    settings = Settings(
        app_profile="stars",
        content_scope="stars",
        telegram_channel_id="@uastarsnews",
        dry_run=False,
        auto_publish=True,
        ad_contact_handle="@slavaro_ads",
        db_path=tmp_path / "ads.db",
    )

    class FakeClient:
        def __init__(self) -> None:
            self.sent: list[dict] = []
            self.deleted: list[tuple[str, int]] = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append({"chat_id": chat_id, "text": text, **kwargs})
            return SimpleNamespace(sent=True, message_id=777, chat_id=chat_id, dry_run=False, text=text)

        async def delete_message(self, chat_id: str, message_id: int) -> bool:
            self.deleted.append((chat_id, message_id))
            return True

    fake_client = FakeClient()
    svc = MonetizationService(settings, db, client=fake_client)
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    cid = db.create_ad_campaign(
        channel_profile="stars",
        advertiser="Concert Promo",
        format_type="1/24",
        text_html="🔥 <b>Великий концерт у Києві</b>",
        price_uah=2500,
        scheduled_at=(now - timedelta(minutes=1)).isoformat(),
        cta_label="🎟 Купити квитки ↗️",
        cta_url="https://concert.ua/event/1",
    )
    assert cid > 0

    state_pub = asyncio.run(svc.process_ad_lifecycle(now=now))
    assert state_pub["published_ads"] == 1
    assert state_pub["top_hold_active"] is True
    assert len(fake_client.sent) == 1
    assert fake_client.sent[0]["button_label"] == "🎟 Купити квитки ↗️"

    # 30 minutes later: still in 1h top hold, not deleted yet.
    assert svc.is_top_hold_active(now=now + timedelta(minutes=30)) is True
    # 90 minutes later: top hold ended, organic can resume.
    assert svc.is_top_hold_active(now=now + timedelta(minutes=90)) is False

    # 25 hours later: 1/24 ad auto-deletes!
    state_del = asyncio.run(svc.process_ad_lifecycle(now=now + timedelta(hours=25)))
    assert state_del["deleted_ads"] == 1
    assert fake_client.deleted == [("@uastarsnews", 777)]

    rev = db.ad_revenue_summary("stars")
    assert rev["completed_campaigns"] == 1
    assert rev["earned_uah"] == 2500
    assert rev["avg_check_uah"] == 2500

    kit = svc.format_media_kit()
    assert "@slavaro_ads" in kit["recommended_bio"]
    assert "1/24" in kit["rate_card"]


def test_digest_service_builds_and_deduplicates_per_day(tmp_path: Path) -> None:
    db = Database(tmp_path / "digest.db")
    db.migrate()
    now = datetime.now(UTC)
    sample_titles = [
        "12:10 Кабмін затвердив новий бюджет підтримки енергетики",
        "12:11 Україна та Польща відкрили додатковий пункт пропуску на кордоні",
        "12:12 Нацбанк оновив прогноз інфляції та облікової ставки на рік",
    ]
    for idx, raw_title in enumerate(sample_titles):
        item = NormalizedItem(
            source_name="UP",
            title=raw_title,
            url=f"https://example.com/n/{idx}",
            canonical_url=f"https://example.com/n/{idx}",
            published_at=now,
            category="politics",
            fingerprint=f"fp-{idx}",
            similarity_key=f"podia {idx}",
            relevance_score=80 + idx,
        )
        item_id = db.insert_discovered_item(item, status=ItemStatus.PUBLISHED)
        db.insert_published_post(item_id, 100 + idx, "@topnewsuaUKR", "text", "politics", None, "UP")

    settings = Settings(
        app_profile="news",
        content_scope="ukraine_news",
        telegram_channel_id="@topnewsuaUKR",
        sister_channel_handle="@uastarsnews",
        ad_contact_handle="@ads_manager",
        dry_run=True,
        auto_publish=True,
        db_path=tmp_path / "digest.db",
    )
    svc = DigestService(settings, db)
    first = asyncio.run(svc.publish_digest("evening"))
    second = asyncio.run(svc.publish_digest("evening"))

    assert first["published"] is True
    assert first["items_count"] == 3
    assert second["published"] is False
    assert second["reason"] == "already_published_today"


def test_quiet_hours_and_breaking_override(tmp_path: Path) -> None:
    db = Database(tmp_path / "quiet.db")
    db.migrate()
    settings = Settings(
        app_profile="news",
        content_scope="ukraine_news",
        quiet_hours_enabled=True,
        quiet_hours_start=23,
        quiet_hours_end=7,
        db_path=tmp_path / "quiet.db",
    )
    runner = SourceRunner(settings, db)

    # 02:30 Kyiv = 00:30 UTC (winter) -> quiet hours!
    assert runner._is_quiet_hours(datetime(2026, 12, 8, 0, 30, tzinfo=UTC)) is True
    # 13:00 Kyiv = 11:00 UTC -> active hours!
    assert runner._is_quiet_hours(datetime(2026, 12, 8, 11, 0, tzinfo=UTC)) is False

    emergency_item = NormalizedItem(
        source_name="Air Force UA Telegram",
        title="Ракетна небезпека для Київської області",
        url="https://t.me/kpszsu/999",
        canonical_url="https://t.me/kpszsu/999",
        category="war",
        fingerprint="af-1",
        similarity_key="missile alert",
    )
    assert runner._is_breaking_item(emergency_item) is True


def test_llm_news_json_renders_clean_telegram_html() -> None:
    svc = RewriteService(language="uk", content_scope="ukraine_news")
    item = NormalizedItem(
        source_name="Ukrainska Pravda",
        title="Оригінальний заголовок",
        url="https://pravda.com.ua/news/999",
        canonical_url="https://pravda.com.ua/news/999",
        category="economy",
        fingerprint="llm-1",
        similarity_key="llm test",
    )
    result = svc._rewrite_result_from_news_json(
        {
            "hook": "14:20 НБУ оновив прогноз інфляції та ставки на 2027 рік",
            "text": "Облікова ставка залишиться стабільною до весни.\nБізнес отримає прогнозованіші умови кредитування.",
        },
        item,
    )
    assert result is not None
    assert result.text.startswith("💰 <b>НБУ оновив прогноз інфляції та ставки на 2027 рік</b>")
    assert "▪️ Облікова ставка залишиться стабільною до весни." in result.text
    assert "▪️ Бізнес отримає прогнозованіші умови кредитування." in result.text
    assert "TOPNEWS UA" in result.text
