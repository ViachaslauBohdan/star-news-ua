from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from app.config import Settings
from app.db import Database
from app.models import ItemStatus, NormalizedItem
from app.services.digest import DigestService
from app.services.polls import PollService, build_poll_for_item


class _FakeTelegramClient:
    def __init__(self) -> None:
        self.polls: list[dict] = []
        self.messages: list[dict] = []

    async def send_poll(self, chat_id: str, question: str, options: list[str], *, is_anonymous: bool = True):
        self.polls.append({"chat_id": chat_id, "question": question, "options": options, "is_anonymous": is_anonymous})
        return SimpleNamespace(sent=True, message_id=700 + len(self.polls), chat_id=chat_id, dry_run=False, text=question)

    async def send_message(self, chat_id: str, text: str, **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(sent=True, message_id=800 + len(self.messages), chat_id=chat_id, dry_run=False, text=text)


def test_native_polls_respect_daily_cap_and_cooldown(tmp_path: Path) -> None:
    db = Database(tmp_path / "polls.db")
    db.migrate()
    settings = Settings(
        app_profile="stars",
        content_scope="stars",
        telegram_channel_id="@uastarsnews",
        dry_run=True,
        auto_publish=True,
        daily_polls_cap=2,
        poll_min_interval_hours=5,
        db_path=tmp_path / "polls.db",
    )
    fake = _FakeTelegramClient()
    svc = PollService(settings, db, client=fake)

    scandal = NormalizedItem(
        source_name="TSN Glamur",
        title="Тіна Кароль відповіла на критику",
        url="https://tsn.ua/1",
        canonical_url="https://tsn.ua/1",
        matched_entities=["Tina Karol"],
        category="scandal",
        relevance_score=85,
        fingerprint="p1",
        similarity_key="tina 1",
    )
    concert = NormalizedItem(
        source_name="Concert.ua",
        title="Анна Трінчер — концерт у Варшаві",
        url="https://concert.ua/2",
        canonical_url="https://concert.ua/2",
        raw_body="source_kind=ticket",
        matched_entities=["Anna Trincher"],
        category="concerts",
        relevance_score=88,
        fingerprint="p2",
        similarity_key="trincher 2",
    )

    q_scandal, opts_scandal = build_poll_for_item(scandal)
    assert "Тіна Кароль" in q_scandal and len(opts_scandal) == 3

    now = datetime.now(UTC)
    r1 = asyncio.run(svc.maybe_publish_poll(scandal, "@uastarsnews", now=now))
    assert r1["published"] is True

    # Within 5h cooldown -> blocked
    r2 = asyncio.run(svc.maybe_publish_poll(concert, "@uastarsnews", now=now + timedelta(hours=2)))
    assert r2["published"] is False and r2["reason"] == "poll_cooldown_active"

    # After 6h cooldown -> second poll allowed (cap=2)
    r3 = asyncio.run(svc.maybe_publish_poll(concert, "@uastarsnews", now=now + timedelta(hours=6)))
    assert r3["published"] is True
    assert len(fake.polls) == 2

    # Third poll on the same Kyiv day -> blocked by daily cap
    r4 = asyncio.run(svc.maybe_publish_poll(scandal, "@uastarsnews", now=now))
    assert r4["published"] is False and r4["reason"] == "daily_cap_reached"


def test_weekly_concert_afisha_builds_affiliate_links_and_dedups_today(tmp_path: Path) -> None:
    db = Database(tmp_path / "afisha.db")
    db.migrate()
    db.seed_defaults("stars")
    for idx, (title, url) in enumerate(
        [
            ("Анна Трінчер — концерт у Варшаві (28.03)", "https://mticket.pl/en/warszawa/anna-trincher-4786.html"),
            ("MONATIK — великий тур у Празі", "https://concert.ua/uk/event/monatik-prague"),
            ("DOROFEEVA — сольний концерт у Києві", "https://concert.ua/uk/event/dorofeeva-kyiv"),
        ],
        start=1,
    ):
        db.insert_discovered_item(
            NormalizedItem(
                source_name="Concert.ua",
                title=title,
                url=url,
                canonical_url=url,
                raw_body="source_kind=ticket",
                category="concerts",
                relevance_score=90,
                fingerprint=f"af-{idx}",
                similarity_key=f"afisha {idx}",
            ),
            status=ItemStatus.PUBLISHED,
        )

    settings = Settings(
        app_profile="stars",
        content_scope="stars",
        telegram_channel_id="@uastarsnews",
        ad_contact_handle="@stars_ads",
        affiliate_params_json='{"concert.ua":{"utm_source":"uastarsnews"},"mticket.pl":{"utm_source":"uastarsnews"}}',
        dry_run=False,
        auto_publish=True,
        db_path=tmp_path / "afisha.db",
    )
    fake = _FakeTelegramClient()
    digest = DigestService(settings, db, client=fake)

    res1 = asyncio.run(digest.publish_concert_afisha())
    res2 = asyncio.run(digest.publish_concert_afisha())

    assert res1["published"] is True
    assert res1["concerts_count"] == 3
    assert res2["published"] is False and res2["reason"] == "already_published_today"
    sent_text = fake.messages[0]["text"]
    assert "Афіша тижня" in sent_text
    assert "utm_source=uastarsnews" in sent_text
    assert "@stars_ads" in sent_text
    assert "#афіша #концерти #квитки" in sent_text


def test_radio_live_performance_boost_and_same_day_fast_track(tmp_path: Path) -> None:
    from app.models import RawItem, TrackedEntity
    from app.services.relevance import RelevanceEngine
    from app.services.source_runner import SourceRunner

    entities = [TrackedEntity(name="Anna Trincher", aliases=["Анна Трінчер", "Трінчер"], category="singer", priority="P1")]
    engine = RelevanceEngine(entities, threshold=60, content_scope="stars")

    raw = RawItem(
        source_name="Hit FM YouTube Live",
        source_url="https://www.youtube.com/feeds/videos.xml?channel_id=UCqsoivTCmYi5oei-E2JVonw",
        title="Анна Трінчер наживо в студії Хіт FM — Хеппі Ранок",
        url="https://www.youtube.com/watch?v=demo123",
        snippet="Акустичний виступ співачки у ранковому ефірі Хіт FM.",
        published_at=datetime.now(UTC),
    )
    res = engine.analyze(raw)
    assert res.is_relevant is True
    assert res.category == "concerts"
    assert "boost:radio_live_performance" in res.reasons
    assert res.relevance_score >= 80

    db = Database(tmp_path / "radio.db")
    db.migrate()
    runner = SourceRunner(Settings(app_profile="stars", content_scope="stars", db_path=tmp_path / "radio.db"), db)
    today_item = NormalizedItem(
        source_name="Hit FM YouTube Live",
        title=raw.title,
        url=raw.url,
        canonical_url=raw.url,
        published_at=datetime.now(UTC),
        matched_entities=["Anna Trincher"],
        category="concerts",
        relevance_score=res.relevance_score,
        fingerprint="radio-1",
        similarity_key="anna trincher hit fm",
    )
    yesterday_item = NormalizedItem(
        source_name="Hit FM YouTube Live",
        title=raw.title,
        url="https://www.youtube.com/watch?v=old123",
        canonical_url="https://www.youtube.com/watch?v=old123",
        published_at=datetime.now(UTC) - timedelta(days=2),
        matched_entities=["Anna Trincher"],
        category="concerts",
        relevance_score=res.relevance_score,
        fingerprint="radio-2",
        similarity_key="anna trincher old",
    )
    assert runner._is_same_day_live_appearance(today_item) is True
    assert runner._is_same_day_live_appearance(yesterday_item) is False


def test_telegram_branded_cover_renders_single_1080x1350_jpeg(tmp_path: Path, monkeypatch) -> None:
    import io
    from PIL import Image
    from app.models import RewriteResult
    from app.services.publisher import Publisher

    buf = io.BytesIO()
    Image.new("RGB", (1200, 800), (40, 80, 140)).save(buf, format="JPEG")
    sample_jpg = buf.getvalue()

    class _Resp:
        content = sample_jpg
        def raise_for_status(self):
            return None

    monkeypatch.setattr("app.services.publisher.requests.get", lambda *a, **kw: _Resp())
    db = Database(tmp_path / "cover.db")
    db.migrate()
    pub = Publisher(Settings(telegram_branded_cover=True, db_path=tmp_path / "cover.db"), db)
    item = NormalizedItem(
        source_name="Hit FM YouTube Live",
        title="Анна Трінчер заспівала наживо в студії Хіт FM",
        url="https://youtube.com/watch?v=1",
        canonical_url="https://youtube.com/watch?v=1",
        matched_entities=["Anna Trincher"],
        category="concerts",
        fingerprint="cov-1",
        similarity_key="trincher",
    )
    rewrite = RewriteResult(hook="Анна Трінчер заспівала наживо в студії Хіт FM", text="test", short_title="test", hashtags=[])
    out = pub._render_branded_cover_sync(item, rewrite, "https://example.com/photo.jpg")
    assert out is not None
    img = Image.open(io.BytesIO(out))
    assert img.format == "JPEG"
    assert img.size == (1080, 1350)


def test_ig_analytics_ranks_posts_and_builds_feedback_context(tmp_path: Path) -> None:
    from app.services.ig_analytics import PERFORMANCE_CONTEXT_KEY, analyze_posts_payload, load_performance_context

    account = {"username": "zirkiua", "followers_count": 420, "follows_count": 12, "media_count": 30}
    raw_posts = [
        {
            "id": "m1",
            "caption": "Анна Трінчер їде у тур Варшава\n\n#концерти #АннаТрінчер",
            "media_type": "IMAGE",
            "timestamp": "2026-12-19T18:00:00+0000",
            "permalink": "https://instagram.com/p/1/",
            "like_count": 85,
            "comments_count": 12,
            "shares": 24,
            "saved": 19,
            "reach": 2400,
        },
        {
            "id": "m2",
            "caption": "Олександр Педан показав ялинку\n\n#лайфстайл",
            "media_type": "IMAGE",
            "timestamp": "2026-12-19T08:00:00+0000",
            "permalink": "https://instagram.com/p/2/",
            "like_count": 4,
            "comments_count": 0,
            "shares": 0,
            "saved": 0,
            "reach": 90,
        },
    ]
    report = analyze_posts_payload(account, raw_posts)
    assert report["totals"]["likes"] == 89
    assert report["totals"]["shares"] == 24
    assert report["top_posts"][0]["id"] == "m1"
    assert "Anna Trincher" in report["boost_entities"]
    assert "Анна Трінчер" in report["prompt_context"]

    db = Database(tmp_path / "analytics.db")
    db.migrate()
    db.save_channel_settings(report, key=PERFORMANCE_CONTEXT_KEY)
    loaded = load_performance_context(db)
    assert loaded["account"]["followers"] == 420
    assert "Anna Trincher" in loaded["boost_entities"]


def test_melovin_charity_post_avoids_relationships_cringe_and_truncation() -> None:
    from app.models import RawItem, TrackedEntity
    from app.services.instagram_cards import clean_card_headline
    from app.services.relevance import RelevanceEngine
    from app.services.rewrite import RewriteService

    entities = [TrackedEntity(name="MÉLOVIN", aliases=["MELOVIN", "Меловін"], category="singer", priority="P1")]
    engine = RelevanceEngine(entities, threshold=60, content_scope="stars")
    raw = RawItem(
        source_name="MELOVIN Telegram",
        source_url="https://t.me/s/bighousemelovinators",
        title="MÉLOVIN у Telegram: Величезне ДЯКУЮ кожній людині що надсилає свої донати. Кожна гривня це любов! Я",
        url="https://t.me/bighousemelovinators/5842",
        snippet="Величезне ДЯКУЮ кожній людині що надсилає свої донати. Кожна гривня це любов! Збір триває для підтримки підрозділу.",
        published_at=datetime.now(UTC),
    )
    rel = engine.analyze(raw)
    assert rel.category == "charity"

    cover = clean_card_headline(raw.title)
    assert "у Telegram:" not in cover
    assert not cover.endswith(" це") and not cover.endswith(" Я")

    item = NormalizedItem(
        source_name=raw.source_name,
        title=raw.title,
        url=raw.url,
        canonical_url=raw.url,
        raw_snippet=raw.snippet,
        matched_entities=["MÉLOVIN"],
        category=rel.category,
        fingerprint="mel-1",
        similarity_key="melovin donate",
    )
    post = RewriteService(language="uk", content_scope="stars").rewrite(item).text
    assert "#благодійність" in post
    assert "#стосунки" not in post
    assert "піар-хід" not in post
    assert "любов! Я</b>" not in post


def test_panel_settings_media_modes_and_quality_gate(tmp_path: Path) -> None:
    from app.models import RawItem, TrackedEntity
    from app.panel_settings import apply_panel_settings
    from app.services.formatter import TelegramFormatter
    from app.services.publisher import Publisher
    from app.services.relevance import RelevanceEngine

    base = Settings(db_path=tmp_path / "panel.db")
    updated = apply_panel_settings(
        base,
        {
            "telegram_media_mode": "album",
            "telegram_album_max_photos": 3,
            "cover_brand_label": "@zirki_ua",
            "cover_show_badges": True,
            "show_engagement_question": False,
            "show_fomo_footer": False,
            "show_external_source_link": False,
            "require_proof_photo_for_visual_posts": True,
            "min_body_chars": 60,
            "instagram_format": "carousel",
            "instagram_daily_cap": 3,
            "daily_polls_cap": 2,
        },
    )
    assert updated.telegram_media_mode == "album"
    assert updated.telegram_branded_cover is True
    assert updated.cover_brand_label == "@zirki_ua"
    assert updated.cover_show_badges is True
    assert updated.show_engagement_question is False
    assert updated.show_fomo_footer is False
    assert updated.require_proof_photo_for_visual_posts is True
    assert updated.min_body_chars == 60
    assert updated.instagram_format == "carousel"
    assert updated.instagram_daily_cap == 3
    assert updated.daily_polls_cap == 2

    # Ensure 'пісна страва' (Lenten dish) is NOT misclassified as a music release
    engine = RelevanceEngine(
        [TrackedEntity(name="Kateryna Osadcha", aliases=["Катерина Осадча"], category="host", priority="P2")],
        threshold=60,
        content_scope="stars",
    )
    recipe_raw = RawItem(
        source_name="UKR.NET",
        source_url="https://ukr.net",
        title='Катерина Осадча: "Чудова пісна страва до Святвечора"',
        url="https://example.com/golubci",
        snippet="Телеведуча поділилася рецептом пісних голубців.",
    )
    assert engine.analyze(recipe_raw).category != "releases"

    # Body quality gate blocks empty/too-short posts
    db = Database(tmp_path / "panel.db")
    db.migrate()
    pub = Publisher(updated, db)
    assert pub._fails_body_quality_gate("<b>Заголовок без тіла</b>\n\n<i>Питання?</i>\n\n<b>UA Stars News</b>\n\n#шоубіз") is True
    assert pub._fails_body_quality_gate(
        "<b>Заголовок</b>\n\nДостатньо розгорнутий абзац із конкретними фактами, деталями та прямою цитатою зірки.\n\n<b>UA Stars News</b>"
    ) is False

    # Formatter respects show_engagement_question=False and strips 'дивіться тут'
    from app.models import RewriteResult
    item = NormalizedItem(
        source_name="Oboz", title="t", url="https://oboz.ua/1", canonical_url="https://oboz.ua/1",
        category="social", fingerprint="q1", similarity_key="q1",
    )
    rw = RewriteResult(
        hook="Дантес показав фото",
        text="<b>Дантес показав фото</b>\n\nВова і Настя зробили селфі в ліфті.\n\nЯк вони на ньому виглядають - дивіться тут.\n\n<i>Як вам?</i>\n\nБільше в джерелі: <a href=\"https://oboz.ua/1\">Oboz</a> · <b><a href=\"https://t.me/uastarsnews\">UA Stars News</a></b>",
        short_title="t",
        hashtags=[],
    )
    out = TelegramFormatter(
        "stars",
        show_external_source_link=False,
        show_engagement_question=False,
        show_fomo_footer=False,
    ).format_post(item, rw)
    assert "дивіться тут" not in out
    assert "Як вам?" not in out
    assert "підпишись" not in out


def test_telegram_album_cover_and_portrait_extra_photo_prevent_head_cropping() -> None:
    import io
    from PIL import Image
    from app.services.instagram_cards import (
        ViralCardSpec,
        prepare_telegram_album_extra_photo,
        render_telegram_album_cover,
    )

    wide_buf = io.BytesIO()
    Image.new("RGB", (1400, 800), (30, 60, 120)).save(wide_buf, format="JPEG")
    spec = ViralCardSpec(headline="Могилевська та alyona alyona виступили на Зірці мрій", body="", question="")
    album_cover = Image.open(io.BytesIO(render_telegram_album_cover(wide_buf.getvalue(), spec)))
    assert album_cover.size == (1200, 800)

    tall_buf = io.BytesIO()
    Image.new("RGB", (600, 1200), (180, 40, 60)).save(tall_buf, format="JPEG")
    framed_extra = Image.open(io.BytesIO(prepare_telegram_album_extra_photo(tall_buf.getvalue())))
    assert framed_extra.size == (1080, 810)


def test_digest_uses_internal_telegram_links_and_dedups_duplicate_stories(tmp_path: Path) -> None:
    db = Database(tmp_path / "dg2.db")
    db.migrate()
    settings = Settings(
        app_profile="stars",
        content_scope="stars",
        telegram_channel_id="@uastarsnews",
        show_external_source_link=False,
        db_path=tmp_path / "dg2.db",
    )
    digest = DigestService(settings, db)
    html_out = digest.build_digest_html(
        "evening",
        [
            {
                "title": "alyona alyona серйозно занедужала просто перед Різдвом",
                "url": "https://obozrevatel.com/1",
                "telegram_message_id": 709,
            },
            {
                "title": "Співачка alyona alyona злягла перед Різдвом із високою температурою",
                "url": "https://blik.ua/2",
                "telegram_message_id": 710,
            },
            {
                "title": "Jerry Heil у Telegram: випустила новий твір для хору та оркестру",
                "url": "https://t.me/jerryheil/1",
                "telegram_message_id": 694,
            },
        ],
    )
    assert "https://t.me/uastarsnews/709" in html_out
    assert "https://t.me/uastarsnews/694" in html_out
    assert "obozrevatel.com" not in html_out
    assert "blik.ua" not in html_out
    assert "у Telegram:" not in html_out
    assert html_out.lower().count("alyona alyona") == 1


def test_visual_post_without_any_photo_is_blocked_by_quality_gate(tmp_path: Path) -> None:
    from app.models import RewriteResult
    from app.services.publisher import Publisher

    db = Database(tmp_path / "vis.db")
    db.migrate()
    item_id = db.insert_discovered_item(
        NormalizedItem(
            source_name="Oboz Show",
            title="Злата Огнєвіч у чорному міні та білій шубі показала образ",
            url="https://oboz.ua/zlata",
            canonical_url="https://oboz.ua/zlata",
            category="social",
            fingerprint="vis-1",
            similarity_key="zlata mini",
        ),
        status=ItemStatus.READY,
    )
    pub = Publisher(
        Settings(
            telegram_channel_id="@uastarsnews",
            dry_run=True,
            auto_publish=True,
            require_proof_photo_for_visual_posts=True,
            db_path=tmp_path / "vis.db",
        ),
        db,
    )
    item = NormalizedItem(
        source_name="Oboz Show",
        title="Злата Огнєвіч у чорному міні та білій шубі показала образ",
        url="https://oboz.ua/zlata",
        canonical_url="https://oboz.ua/zlata",
        category="social",
        fingerprint="vis-1",
        similarity_key="zlata mini",
    )
    rw = RewriteResult(
        hook=item.title,
        text="<b>Злата Огнєвіч у чорному міні та білій шубі показала образ</b>\n\nСпівачка поєднала чорну мінісукню з білою шубою для зимових вечірок.",
        short_title=item.title,
        hashtags=[],
    )
    res = asyncio.run(pub.publish(item_id, item, rw))
    assert res.sent is False and res.text == ""







