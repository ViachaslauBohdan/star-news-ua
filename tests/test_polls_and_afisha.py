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


def test_concert_sources_replace_dead_403_urls(tmp_path: Path) -> None:
    db = Database(tmp_path / "concert_sources.db")
    db.migrate()
    db.seed_defaults(app_profile="stars", enable_telegram_public_sources=True)

    enabled = {row["name"]: row["base_url"] for row in db.get_enabled_sources()}
    assert enabled.get("TicketsBox Events") == "https://ticketsbox.com/"
    assert enabled.get("mticket Ukraine Events") == "https://mticket.ua/uk"
    assert enabled.get("Concert.ua Telegram") == "https://t.me/s/concertua"
    assert enabled.get("Atlas Festival Telegram") == "https://t.me/s/atlasweekend"
    # Dead 403 sources (including Azure-blocked mticket.pl and kontramarka.ua) must be disabled by default
    for dead in (
        "Concert.ua Concerts",
        "Karabas Concerts",
        "Kontramarka Concerts",
        "mticket Europe Events",
        "mticket Poland Events",
        "Kiss FM News",
    ):
        assert dead not in enabled


def test_smart_gold_highlighting_numbers_quotes_and_fallback() -> None:
    import io
    from PIL import Image
    from app.services.instagram_cards import (
        ViralCardSpec,
        _tokenize_headline_highlights,
        render_cover_card,
        render_telegram_album_cover,
    )

    # Numbers + currency unit highlighted in gold, surrounding words stay white
    spans = _tokenize_headline_highlights(["Дорофєєва зібрала 2 млн грн на ЗСУ"])
    assert any("2 млн грн" in seg and gold for seg, gold in spans[0])
    assert any("Дорофєєва" in seg and not gold for seg, gold in spans[0])

    # Quoted phrase with trailing punctuation closes cleanly so following words stay white
    q_spans = _tokenize_headline_highlights(["Тіна Кароль: «Це фінал», зізналась вона"])
    assert any("«Це фінал»," in seg and gold for seg, gold in q_spans[0])
    assert any("зізналась вона" in seg and not gold for seg, gold in q_spans[0])

    # Fallback: no numbers/quotes -> last line highlighted in gold
    fb = _tokenize_headline_highlights(["Леся Нікітюк показала", "новий образ у Києві"])
    assert fb[0] == [("Леся Нікітюк показала", False)]
    assert fb[1] == [("новий образ у Києві", True)]

    # End-to-end render of both cover card formats with numbers + quotes
    buf = io.BytesIO()
    Image.new("RGB", (1200, 900), (25, 45, 95)).save(buf, format="JPEG")
    spec = ViralCardSpec(headline="Трінчер у Варшаві: квитки від 199 zł — «аншлаг»", body="", question="")
    c1 = Image.open(io.BytesIO(render_cover_card(buf.getvalue(), spec, total_slides=1)))
    c2 = Image.open(io.BytesIO(render_telegram_album_cover(buf.getvalue(), spec)))
    assert c1.size == (1080, 1350)
    assert c2.size == (1200, 800)


def test_short_video_mirror_youtube_tiktok_and_daily_cap(tmp_path: Path) -> None:
    from app.panel_settings import apply_panel_settings
    from app.services.short_video_mirror import ShortVideoMirror, build_shorts_title

    assert build_shorts_title("Анна Трінчер у Варшаві").endswith("#Shorts")
    assert len(build_shorts_title("А" * 120)) <= 100

    db = Database(tmp_path / "short_video.db")
    db.migrate()
    settings = apply_panel_settings(
        Settings(
            db_path=tmp_path / "short_video.db",
            dry_run=False,
            youtube_client_id="cid",
            youtube_client_secret="csec",
            youtube_refresh_token="rtok",
            tiktok_webhook_url="https://hook.example.com/tiktok",
            tiktok_webhook_token="secret-tt",
        ),
        {
            "youtube_shorts_enabled": True,
            "tiktok_mirror_enabled": True,
            "short_video_daily_cap": 1,
        },
    )
    assert settings.youtube_shorts_enabled is True
    assert settings.tiktok_mirror_enabled is True
    assert settings.short_video_daily_cap == 1

    calls: list[tuple[str, dict]] = []

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict:
            return self._payload

    class FakeSession:
        def post(self, url: str, **kwargs):
            calls.append((url, kwargs))
            if "oauth2.googleapis.com" in url:
                return FakeResp(200, {"access_token": "yt-access-123"})
            if "googleapis.com/upload/youtube" in url:
                return FakeResp(200, {"id": "ytVid999"})
            if "hook.example.com" in url:
                return FakeResp(200, {"ok": True})
            return FakeResp(404, {})

    mirror = ShortVideoMirror(settings, db, session=FakeSession())  # type: ignore[arg-type]
    item = NormalizedItem(
        source_name="Muzvar",
        title="Дорофєєва презентувала новий кліп",
        url="https://example.com/d",
        canonical_url="https://example.com/d",
        matched_entities=["DOROFEEVA"],
        category="releases",
        fingerprint="sv-1",
        similarity_key="dorofeeva clip",
    )

    first = mirror.mirror(
        item_id=101,
        item=item,
        mp4_bytes=b"\x00\x00\x00\x18ftypmp42",
        hosted_video_url="https://cdn.example.com/101.mp4",
        caption="Новий кліп Дорофєєвої!",
        headline="Дорофєєва презентувала новий кліп",
    )
    assert first["youtube"]["ok"] is True
    assert first["youtube"]["video_id"] == "ytVid999"
    assert first["tiktok"]["ok"] is True
    assert any(
        "hook.example.com" in u and kw["headers"].get("Authorization") == "Bearer secret-tt"
        for u, kw in calls
    )

    # Second call same Kyiv day hits short_video_daily_cap=1 on both platforms
    second = mirror.mirror(
        item_id=102,
        item=item,
        mp4_bytes=b"\x00\x00\x00\x18ftypmp42",
        hosted_video_url="https://cdn.example.com/102.mp4",
        caption="Ще один кліп",
        headline="Другий кліп",
    )
    assert second["youtube"] == {"skipped": "daily_cap"}
    assert second["tiktok"] == {"skipped": "daily_cap"}


def test_ig_analytics_reports_missing_insights_permission(tmp_path: Path) -> None:
    from app.services.ig_analytics import InstagramAnalyticsService

    db = Database(tmp_path / "ig_diag.db")
    db.migrate()
    settings = Settings(
        db_path=tmp_path / "ig_diag.db",
        instagram_user_id="1784140000",
        instagram_access_token="IGAAtesttoken",
    )

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self.ok = status_code < 400
            self._payload = payload
            self.text = str(payload)

        def raise_for_status(self) -> None:
            if not self.ok:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict:
            return self._payload

    class FakeSession:
        def get(self, url: str, **kwargs):
            if url.endswith("/1784140000"):
                return FakeResp(200, {"username": "zirkiua", "followers_count": 120, "media_count": 5})
            if url.endswith("/1784140000/media"):
                return FakeResp(200, {"data": [{"id": "m1", "caption": "Пост", "like_count": 4, "comments_count": 1, "media_type": "IMAGE"}]})
            if "/insights" in url:
                return FakeResp(400, {"error": {"code": 10, "message": "(#10) Application does not have permission for this action (instagram_manage_insights)"}})
            return FakeResp(404, {})

    svc = InstagramAnalyticsService(settings, db, session=FakeSession())  # type: ignore[arg-type]
    rep = svc.collect_and_save(limit=5)
    assert rep["ok"] is True
    assert rep["insights_status"] == "missing_permission"
    assert "instagram_manage_insights" in rep["insights_error"]


def test_bugfix_regressions_db_relevance_html_caption_and_llm(tmp_path: Path) -> None:
    from app.config import AISTUDIO_OPENAI_BASE_URL
    from app.models import RawItem, RewriteResult, TrackedEntity
    from app.services.formatter import TelegramFormatter
    from app.services.ig_analytics import InstagramAnalyticsService
    from app.services.relevance import RelevanceEngine
    from app.services.rewrite import RewriteService
    from app.telegram.bot_client import TelegramBotClient

    # 1. DB: last_published_post_at & recent_published_texts ignore polls/shorts; ready_items_for_publish handles bad dates
    db = Database(tmp_path / "reg.db")
    db.migrate()
    db.record_special_post(
        telegram_message_id=1,
        telegram_chat_id="@uastarsnews",
        published_text="POLL: Хто правий?",
        post_type="poll",
    )
    assert db.last_published_post_at() is None
    assert db.recent_published_texts(limit=5) == []

    # 2. Relevance: Ukrainian alias in title gets +25; P1 body mention in war/politics article is rejected
    engine = RelevanceEngine(
        [
            TrackedEntity(name="Tina Karol", aliases=["Тіна Кароль"], category="singer", priority="P2"),
            TrackedEntity(name="DOROFEEVA", aliases=["Дорофєєва"], category="singer", priority="P1"),
        ],
        threshold=60,
        content_scope="stars",
    )
    ukr_title_item = RawItem(
        source_name="Oboz Show",
        source_url="https://oboz.ua",
        title="Тіна Кароль здивувала новиною",
        url="https://oboz.ua/tina",
        snippet="",
    )
    res_tina = engine.analyze(ukr_title_item)
    assert res_tina.is_relevant is True
    assert res_tina.relevance_score >= 80  # 55 + 25 alias-in-title boost

    politics_passing = RawItem(
        source_name="Oboz",
        source_url="https://oboz.ua",
        title="Верховна Рада ухвалила новий закон про податки",
        url="https://oboz.ua/rada",
        snippet="У коментарі згадали навіть Дорофєєву та інші приклади.",
    )
    assert engine.analyze(politics_passing).is_relevant is False

    # 3. HTML truncation in RewriteService & TelegramFormatter never leaves unclosed <blockquote>
    rw_svc = RewriteService(language="uk", content_scope="stars")
    long_lines = [
        "<b>Заголовок</b>",
        "<blockquote>«" + ("Це дуже довга цитата зірки про концерт у Києві. " * 14) + "»</blockquote>",
        "<i>Як вам?</i>",
        '<b><a href="https://t.me/uastarsnews">UA Stars News</a></b>',
        "#концерти",
    ]
    finalized = rw_svc._finalize_lines(long_lines)
    assert finalized.count("<blockquote>") == finalized.count("</blockquote>")

    fmt = TelegramFormatter("stars", post_format="standard", show_external_source_link=False)
    std_out = fmt.format_post(
        NormalizedItem(
            source_name="Oboz", title="t", url="https://oboz.ua/1", canonical_url="https://oboz.ua/1",
            category="social", fingerprint="fmt-1", similarity_key="fmt-1",
        ),
        RewriteResult(
            hook="Заголовок",
            text="<b>Заголовок</b>\n\n<blockquote>Перший рядок цитати\nДругий рядок цитати</blockquote>\n\n<b><a href=\"https://t.me/uastarsnews\">UA Stars News</a></b>",
            short_title="t",
            hashtags=[],
        ),
    )
    assert std_out.count("<blockquote>") == std_out.count("</blockquote>") == 1

    # 4. _photo_caption preserves UA Stars News brand footer when truncating >1024 chars
    bot = TelegramBotClient(token="", dry_run=True)
    huge_post = (
        "<b>Головний заголовок</b>\n\n"
        + ("Дуже довгий абзац тексту новини. " * 40)
        + '\n\n<b><a href="https://t.me/uastarsnews">UA Stars News</a></b> · підпишись\n\n#зірки'
    )
    cap = bot._photo_caption(huge_post)
    assert "UA Stars News" in cap
    assert len(cap) <= 1024

    # 5. IG analytics reads refreshed token from DB
    db.save_channel_settings({"token": "IG_REFRESHED_999", "source_token": "IG_ENV_111"}, key="instagram_token")
    ig_svc = InstagramAnalyticsService(
        Settings(db_path=tmp_path / "reg.db", instagram_access_token="IG_ENV_111", instagram_user_id="123"),
        db,
    )
    assert ig_svc._resolved_token() == "IG_REFRESHED_999"

    # 6. resolve_llm_config ignores OPENAI_BASE_URL for aistudio and defaults to gemini-3.5-flash-lite
    llm_settings = Settings(
        db_path=tmp_path / "reg.db",
        llm_provider="aistudio",
        aistudio_api_key="gem-key",
        aistudio_model="",
        openai_base_url="https://api.openai.com/v1",
    )
    key, base_url, model = llm_settings.resolve_llm_config()
    assert key == "gem-key"
    assert base_url == AISTUDIO_OPENAI_BASE_URL
    assert model == "gemini-3.5-flash-lite"


def test_cross_promo_does_not_spam_on_same_milestone_and_skips_youtube_meta(tmp_path: Path) -> None:
    from app.services.monetization import MonetizationService
    from app.sources.base import BaseSource, SourceConfig

    # 1. HTML metadata fetcher skips youtube.com links to avoid Google 429 CAPTCHA
    class DummySource(BaseSource):
        def fetch_items(self):
            return []

    src = DummySource(SourceConfig(name="BBC Ukraine", base_url="https://www.bbc.com/ukrainian", type="news_html"))
    assert src.extract_page_metadata("https://www.youtube.com/watch?v=TCfF5WqSTmc") == {}
    assert src.extract_page_metadata("https://youtu.be/abc123") == {}

    # 2. Cross-promo fires ONCE on milestone (organic_count == 2) and does NOT spam on next 5-min tick
    db = Database(tmp_path / "cp.db")
    db.migrate()
    for i in range(2):
        iid = db.insert_discovered_item(
            NormalizedItem(
                source_name="Oboz",
                title=f"Post {i}",
                url=f"https://oboz.ua/{i}",
                canonical_url=f"https://oboz.ua/{i}",
                category="social",
                fingerprint=f"cp-{i}",
                similarity_key=f"cp {i}",
            ),
            status=ItemStatus.PUBLISHED,
        )
        db.insert_published_post(iid, 10 + i, "@uastarsnews", f"Post {i}", "social", None, "Oboz")

    settings = Settings(
        db_path=tmp_path / "cp.db",
        telegram_channel_id="@uastarsnews",
        sister_channel_handle="@topnewsuaUKR",
        cross_promo_every_n_posts=2,
        dry_run=False,
        auto_publish=True,
    )
    fake = _FakeTelegramClient()
    mon = MonetizationService(settings, db, client=fake)

    assert asyncio.run(mon.maybe_publish_cross_promo()) is True
    assert asyncio.run(mon.maybe_publish_cross_promo()) is False
    assert len(fake.messages) == 1


def test_cpa_offer_rotation_respects_daily_cap_quiet_hours_and_round_robin(tmp_path: Path) -> None:
    from app.services.monetization import CPA_OFFERS_KEY, MonetizationService

    db = Database(tmp_path / "cpa.db")
    db.migrate()
    db.save_channel_settings(
        {
            "enabled": True,
            "daily_cap": 1,
            "min_interval_hours": 10,
            "offers": [
                {
                    "id": "rev",
                    "title": "Revolut 40€",
                    "text_html": "<b>Revolut для українців у ЄС</b> — відкрий картку безкоштовно.",
                    "cta_label": "Отримати бонус ↗️",
                    "cta_url": "https://revolut.com/referral/test123",
                    "active": True,
                },
                {
                    "id": "tickets",
                    "title": "Квитки Варшава",
                    "text_html": "<b>Концерти українських зірок у Польщі</b> — бронюй місця.",
                    "cta_label": "Дивитись квитки ↗️",
                    "cta_url": "https://ticketsbox.com/?utm_source=uastarsnews",
                    "active": True,
                },
            ],
        },
        key=CPA_OFFERS_KEY,
    )

    settings = Settings(
        db_path=tmp_path / "cpa.db",
        telegram_channel_id="@uastarsnews",
        dry_run=False,
        auto_publish=True,
    )
    fake = _FakeTelegramClient()
    mon = MonetizationService(settings, db, client=fake)

    # Quiet hours (02:00 UTC = 04:00 Kyiv) -> skipped
    quiet_res = asyncio.run(mon.maybe_publish_cpa_offer(now=datetime(2026, 12, 26, 2, 0, tzinfo=UTC)))
    assert quiet_res["published"] is False and quiet_res["reason"] == "quiet_hours"

    # Daytime (12:00 UTC = 14:00 Kyiv) -> publishes offer 0 (Revolut)
    day_res = asyncio.run(mon.maybe_publish_cpa_offer(now=datetime(2026, 12, 26, 12, 0, tzinfo=UTC)))
    assert day_res["published"] is True
    assert day_res["title"] == "Revolut 40€"
    assert len(fake.messages) == 1
    assert fake.messages[0]["source_url"] == "https://revolut.com/referral/test123"

    # Same day -> blocked by daily cap = 1
    cap_res = asyncio.run(mon.maybe_publish_cpa_offer(now=datetime(2026, 12, 26, 16, 0, tzinfo=UTC)))
    assert cap_res["published"] is False and cap_res["reason"] == "daily_cap_reached"

    # Next day -> rotates to offer 1 (Квитки Варшава)
    next_day = asyncio.run(mon.maybe_publish_cpa_offer(now=datetime(2026, 12, 27, 12, 0, tzinfo=UTC)))
    assert next_day["published"] is True
    assert next_day["title"] == "Квитки Варшава"
    assert len(fake.messages) == 2











