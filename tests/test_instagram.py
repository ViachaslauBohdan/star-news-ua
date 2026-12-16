import io
from pathlib import Path

from PIL import Image

from app.config import Settings
from app.db import Database
from app.models import NormalizedItem
from app.services.instagram import InstagramMirror, instagram_caption, to_instagram_jpeg

TG_TEXT = (
    "💔 <b>Оля Полякова розповіла, як познайомилася з новим коханим</b>\n\n"
    "Співачка зізналася, що роман почався на зйомках &amp; кліпу.\n\n"
    'Більше в джерелі: <a href="https://tsn.ua/x">TSN Glamur</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n'
    "#стосунки"
)


def _item() -> NormalizedItem:
    return NormalizedItem(
        source_name="TSN Glamur", title="t", url="https://tsn.ua/x", canonical_url="https://tsn.ua/x",
        fingerprint="f", similarity_key="t", category="relationships",
    )


def _jpeg(w: int, h: int, mode: str = "RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, (w, h), "red").save(out, "PNG")
    return out.getvalue()


def test_caption_is_plain_text_with_source_and_hashtags_last() -> None:
    caption = instagram_caption(TG_TEXT, _item())
    assert caption == (
        "Оля Полякова розповіла, як познайомилася з новим коханим\n\n"
        "Співачка зізналася, що роман почався на зйомках & кліпу.\n\n"
        "Джерело: TSN Glamur\n\n"
        "⚡ Головні зіркові новини швидше за ЗМІ — у нашому Telegram @uastarsnews (лінк у шапці профілю) 👆\n\n"
        "#стосунки #зіркиua #українськізірки #шоубізнес #новинишоубізнесу #плітки"
    )
    concert_item = NormalizedItem(
        source_name="Concert.ua", title="t", url="https://concert.ua/x", canonical_url="https://concert.ua/x",
        raw_body="source_kind=ticket", fingerprint="f2", similarity_key="t2", category="concerts",
    )
    assert "Усі ціни та прямі посилання на квитки" in instagram_caption(TG_TEXT, concert_item)


def test_image_is_converted_to_instagram_safe_jpeg() -> None:
    for w, h in ((600, 2000), (3000, 600), (800, 800)):
        out = Image.open(io.BytesIO(to_instagram_jpeg(_jpeg(w, h, "RGBA"))))
        assert out.format == "JPEG" and out.width == 1080
        assert 0.8 - 0.01 <= out.width / out.height <= 1.91 + 0.01


class FakeResponse:
    def __init__(self, status: int, payload=None, content: bytes | None = None):
        self.status_code = status
        self._payload = payload or {}
        self.content = content if content is not None else b"{}"
        self.text = str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        return FakeResponse(200, content=_jpeg(1200, 900))

    def put(self, url, **kw):
        self.calls.append(("PUT", url))
        return FakeResponse(201, {"content": {}})

    def request(self, method, url, **kw):
        self.calls.append((method, url))
        if url.endswith("/media"):
            return FakeResponse(200, {"id": "C1"})
        if url.endswith("/C1"):
            return FakeResponse(200, {"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResponse(200, {"id": "M1"})
        return FakeResponse(404, {"error": {"message": "nope"}})


def _settings(**kw) -> Settings:
    base = dict(
        instagram_enabled=True, instagram_user_id="123", instagram_access_token="EAAtest",
        github_token="gh", github_repository="o/r", app_profile="stars", dry_run=False,
    )
    base.update(kw)
    return Settings(**base)


def test_mirror_publishes_then_respects_interval(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    session = FakeSession()
    mirror = InstagramMirror(_settings(), db, session=session)
    assert mirror.mirror(1, _item(), TG_TEXT, "https://img/x.webp") == "M1"
    assert any(m == "PUT" and "api.github.com/repos/o/r/contents/stars/" in u for m, u in session.calls)
    assert db.instagram_posts_since(__import__("datetime").datetime(2000, 1, 1, tzinfo=__import__("datetime").UTC)) == 1
    # second post inside the 30-minute window is skipped
    assert mirror.mirror(2, _item(), TG_TEXT, "https://img/y.jpg") is None


def test_mirror_disabled_or_without_image_does_nothing(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    session = FakeSession()
    assert InstagramMirror(_settings(instagram_enabled=False), db, session=session).mirror(1, _item(), TG_TEXT, "https://i") is None
    assert InstagramMirror(_settings(), db, session=session).mirror(1, _item(), TG_TEXT, None) is None
    assert session.calls == []


class AccountSession(FakeSession):
    def request(self, method, url, **kw):
        self.calls.append((method, url))
        if url.endswith("/123"):
            return FakeResponse(200, {"username": "zirkiua", "id": "123"})
        return FakeResponse(400, {"error": {"message": "Invalid OAuth access token"}})


def test_check_account_logs_username_once_then_waits(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    session = AccountSession()
    assert InstagramMirror(_settings(), db, session=session).check_account() == "zirkiua"
    assert db.get_channel_settings("instagram_check")["username"] == "zirkiua"
    # next run within the window makes no request
    assert InstagramMirror(_settings(), db, session=session).check_account() is None
    assert len(session.calls) == 1
    # a new token is checked right away
    assert InstagramMirror(_settings(instagram_access_token="EAAnewtoken"), db, session=session).check_account() == "zirkiua"


def test_check_account_survives_bad_token(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    bad = _settings(instagram_user_id="999")
    assert InstagramMirror(bad, db, session=AccountSession()).check_account() is None
    assert db.get_channel_settings("instagram_check") == {}


def test_quiet_hours_posts_to_instagram_only_once_per_item(tmp_path: Path) -> None:
    import asyncio
    from datetime import UTC, datetime

    from app.models import ItemStatus
    from app.services.source_runner import RunStats, SourceRunner

    db = Database(tmp_path / "app.db")
    db.migrate()
    db.seed_defaults("stars")
    settings = _settings(content_scope="stars", db_path=tmp_path / "app.db", instagram_min_interval_minutes=0)
    item = _item().model_copy(update={
        "published_at": datetime.now(UTC),
        "raw_body": "image_url=https://img/x.jpg",
        "fingerprint": "night-1",
        "matched_entities": ["Jerry Heil"],
    })
    item_id = db.insert_discovered_item(item, status=ItemStatus.READY)
    runner = SourceRunner(settings, db)
    session = FakeSession()
    runner.publisher.instagram.http = session

    asyncio.run(runner._instagram_quiet_hours_post(RunStats(), set(), [], 84))
    assert db.instagram_posted(item_id)
    # Telegram got nothing and the item is still waiting for the morning
    assert not db.item_already_published(item_id)
    assert [i for i, _ in db.ready_items_for_publish(limit=10)] == [item_id]
    # next quiet-hours run does not repeat it on Instagram
    calls = len(session.calls)
    asyncio.run(runner._instagram_quiet_hours_post(RunStats(), set(), [], 84))
    assert len(session.calls) == calls


def test_viral_carousel_renders_two_1080x1350_slides_and_cleans_teasers() -> None:
    from app.services.instagram_cards import ViralCardSpec, clean_card_body, clean_card_headline, render_carousel_slides

    cleaned_head = clean_card_headline(
        "Влучила в саме яблучко: Ксенія Мішина в худі та без макіяжу лаконічно пояснила, що таке"
    )
    assert not cleaned_head.endswith("що таке")
    assert not cleaned_head.endswith("що")

    cleaned_body = clean_card_body(
        "Популярна акторка опублікувала нове відео з відповіддю хейтерам. Читайте, яке формулювання озвучила знаменитість."
    )
    assert "Популярна акторка" in cleaned_body
    assert "Читайте" not in cleaned_body

    slides = render_carousel_slides(
        _jpeg(1400, 900),
        ViralCardSpec(
            headline=cleaned_head,
            body=cleaned_body,
            question="Чи мають зірки відповідати хейтерам публічно?",
            category="scandal",
            entity_label="Ксенія Мішина",
        ),
    )
    assert len(slides) == 2
    for raw_slide in slides:
        im = Image.open(io.BytesIO(raw_slide))
        assert im.format == "JPEG" and im.size == (1080, 1350)


def test_virality_gate_and_entity_cooldown_filter_low_reach_and_repeat_stars(tmp_path: Path) -> None:
    from app.models import ItemStatus
    from app.services.instagram import instagram_virality_score

    ticket_item = _item().model_copy(update={"category": "concerts", "raw_body": "source_kind=ticket"})
    scandal_item = _item().model_copy(update={
        "title": '«Це ганьба»: Макс Барських публічно відповів глядачці після затримки шоу',
        "category": "scandal",
        "matched_entities": ["Max Barskih", "Artem Pivovarov"],
        "primary_entity": "Max Barskih",
    })
    assert instagram_virality_score(ticket_item) < 30
    assert instagram_virality_score(scandal_item) >= 85

    db = Database(tmp_path / "app.db")
    db.migrate()
    settings = _settings(
        instagram_min_interval_minutes=0,
        instagram_min_virality_score=55,
        instagram_entity_cooldown_hours=12,
    )
    session = FakeSession()
    mirror = InstagramMirror(settings, db, session=session)

    # Low-virality ticket listing is skipped
    t_id = db.insert_discovered_item(ticket_item.model_copy(update={"fingerprint": "t1"}), status=ItemStatus.READY)
    assert mirror.mirror(t_id, ticket_item, TG_TEXT, "https://img/t.jpg") is None

    # High-virality scandal publishes as a 2-slide carousel and includes @max_barskih mention
    s1_id = db.insert_discovered_item(scandal_item.model_copy(update={"fingerprint": "s1"}), status=ItemStatus.READY)
    assert mirror.mirror(s1_id, scandal_item, TG_TEXT, "https://img/s1.jpg") == "M1"

    # Second story about the same primary star within 12h cooldown is skipped on Instagram
    s2 = scandal_item.model_copy(update={"fingerprint": "s2", "url": "https://tsn.ua/s2", "canonical_url": "https://tsn.ua/s2"})
    s2_id = db.insert_discovered_item(s2, status=ItemStatus.READY)
    assert mirror.mirror(s2_id, s2, TG_TEXT, "https://img/s2.jpg") is None


def test_yesterday_posts_before_kyiv_midnight_do_not_block_today_daily_cap(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta
    from app.utils.dates import KYIV_TZ

    db = Database(tmp_path / "app.db")
    db.migrate()
    db._ensure_instagram_table()

    kyiv_midnight_utc = datetime.now(KYIV_TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    yesterday_ts = (kyiv_midnight_utc - timedelta(hours=2)).isoformat()
    with db.connect() as conn:
        for idx in range(1, 9):
            conn.execute(
                "INSERT INTO instagram_posts (discovered_item_id, media_id, published_at) VALUES (?, ?, ?)",
                (9000 + idx, f"OLD{idx}", yesterday_ts),
            )

    settings = _settings(instagram_daily_cap=6, instagram_min_interval_minutes=30)
    session = FakeSession()
    mirror = InstagramMirror(settings, db, session=session)
    assert mirror.blocked_reason() is None
    assert mirror.mirror(1, _item(), TG_TEXT, "https://img/fresh.jpg") == "M1"


def test_split_collage_and_clause_aware_headline_keep_full_meaning_and_faces() -> None:
    from PIL import ImageDraw
    from app.services.instagram_cards import (
        ViralCardSpec,
        _has_center_vertical_seam,
        clean_card_headline,
        render_cover_card,
    )

    # 12-word TSN headline must keep 'деталі', not chop at word 11 ('Андрюшин розкрив')
    full_12w = clean_card_headline(
        "Вихопила пензель у візажиста і змусила його переробляти макіяж: Андрюшин розкрив деталі"
    )
    assert full_12w.endswith("Андрюшин розкрив деталі")

    # Over-14-word headline with ':' keeps complete first clause instead of chopping mid-second-clause
    long_with_colon = clean_card_headline(
        "Оля Полякова публічно відповіла на звинувачення візажиста після гучного скандалу: всі подробиці конфлікту зірок за лаштунками шоу"
    )
    assert long_with_colon == "Оля Полякова публічно відповіла на звинувачення візажиста після гучного скандалу"

    # Synthetic 1200x675 2-up split collage (blue left half, warm light right half)
    collage = Image.new("RGB", (1200, 675), (48, 122, 168))
    draw = ImageDraw.Draw(collage)
    draw.rectangle((600, 0, 1200, 675), fill=(232, 224, 215))
    assert _has_center_vertical_seam(collage) is True

    buf = io.BytesIO()
    collage.save(buf, "JPEG")
    out_bytes = render_cover_card(
        buf.getvalue(),
        ViralCardSpec(headline=full_12w, body="Деталі конфлікту.", question="Хто правий?", category="scandal"),
        total_slides=2,
    )
    rendered = Image.open(io.BytesIO(out_bytes))
    assert rendered.size == (1080, 1350)


def test_auto_format_uses_reels_for_high_virality_and_falls_back_to_carousel(tmp_path: Path, monkeypatch) -> None:
    from app.models import ItemStatus
    from app.services import instagram as ig_mod

    db = Database(tmp_path / "app.db")
    db.migrate()
    high_viral = _item().model_copy(update={
        "title": '«Це ганьба»: Макс Барських публічно відповів глядачці після затримки шоу',
        "category": "scandal",
        "matched_entities": ["Max Barskih", "Artem Pivovarov"],
        "primary_entity": "Max Barskih",
    })
    item_id = db.insert_discovered_item(high_viral, status=ItemStatus.READY)

    # Simulate rendered MP4 bytes so auto mode chooses Reels (virality >= 80)
    monkeypatch.setattr(ig_mod, "render_reel_mp4", lambda raw, spec: b"0" * 20_000)
    session = FakeSession()
    mirror = InstagramMirror(_settings(instagram_format="auto", instagram_min_interval_minutes=0), db, session=session)
    assert mirror.mirror(item_id, high_viral, TG_TEXT, "https://img/scandal.jpg") == "M1"
    assert any(m == "PUT" and u.endswith("-mp4") for m, u in session.calls)


def test_landscape_3x2_preserves_left_and_right_edges_and_slide2_renders_sharp_photo() -> None:
    from PIL import ImageDraw
    from app.services.instagram_cards import ViralCardSpec, clean_card_headline, render_carousel_slides

    # Redundant 'MONATIK: ' prefix is stripped when entity_label='MONATIK'
    assert clean_card_headline(
        'MONATIK: На "Голосі країни-14" фіналістка поступилася місцем іншій',
        entity_label="MONATIK",
    ) == 'На "Голосі країни-14" фіналістка поступилася місцем іншій'

    # 1200x800 (3:2 TSN ratio) with bright green left edge and bright blue right edge
    photo1 = Image.new("RGB", (1200, 800), (90, 40, 40))
    d1 = ImageDraw.Draw(photo1)
    d1.rectangle((0, 100, 40, 600), fill=(0, 240, 40))
    d1.rectangle((1160, 100, 1200, 600), fill=(20, 120, 255))
    b1 = io.BytesIO()
    photo1.save(b1, "JPEG", quality=95)

    # Distinct bright yellow second photo for Slide 2
    photo2 = Image.new("RGB", (1200, 800), (240, 200, 20))
    b2 = io.BytesIO()
    photo2.save(b2, "JPEG", quality=95)

    slides = render_carousel_slides(
        b1.getvalue(),
        ViralCardSpec(
            headline='MONATIK: На "Голосі країни-14" фіналістка поступилася місцем іншій',
            body="Він пообіцяв допомогти учасниці здійснити мрію.",
            question="Як вам такий вчинок? 👇",
            category="social",
            entity_label="MONATIK",
        ),
        extra_images=[b2.getvalue()],
    )
    assert len(slides) == 2
    s1 = Image.open(io.BytesIO(slides[0]))
    s2 = Image.open(io.BytesIO(slides[1]))

    # Slide 1 keeps both the far-left green strip and far-right blue strip (0% horizontal crop!)
    r_left, g_left, b_left = s1.getpixel((12, 320))
    r_right, g_right, b_right = s1.getpixel((1068, 320))
    assert g_left > r_left + 80 and g_left > b_left + 80
    assert b_right > r_right + 80

    # Slide 2 top half actually shows the bright yellow second photo (not a dark blurred cover!)
    r_mid, g_mid, b_mid = s2.getpixel((540, 320))
    assert r_mid > 170 and g_mid > 140 and b_mid < 80
