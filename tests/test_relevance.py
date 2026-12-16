from app.models import RawItem, TrackedEntity
from app.services.relevance import RelevanceEngine


def test_relevance_matches_alias_and_category() -> None:
    engine = RelevanceEngine(
        [
            TrackedEntity(
                name="Tina Karol",
                aliases=["Тіна Кароль", "Тина Кароль"],
            )
        ],
        threshold=60,
    )

    result = engine.analyze(
        RawItem(
            source_name="Test",
            source_url="https://example.com",
            title="Тіна Кароль оголосила великий концерт",
            url="https://example.com/news",
            snippet="Співачка готує новий виступ для фанів.",
        )
    )

    assert result.is_relevant is True
    assert result.main_entity == "Tina Karol"
    assert result.category == "concerts"
    assert result.relevance_score >= 60


def test_relevance_rejects_untracked_general_news() -> None:
    engine = RelevanceEngine([TrackedEntity(name="Jerry Heil", aliases=["Джеррі Хейл"])], threshold=60)

    result = engine.analyze(
        RawItem(
            source_name="Test",
            source_url="https://example.com",
            title="Новини економіки України",
            url="https://example.com/news",
            snippet="Загальний огляд без шоу-бізнесу.",
        )
    )

    assert result.is_relevant is False
    assert result.relevance_score == 0


def test_ticket_source_match_is_classified_as_concert() -> None:
    engine = RelevanceEngine([TrackedEntity(name="YAKTAK", aliases=["YAKTAK", "Яктак"])], threshold=60)

    result = engine.analyze(
        RawItem(
            source_name="Tickets",
            source_url="https://example.com",
            title="YAKTAK 29.08 Київ Atlas 800-3000 ₴",
            url="https://example.com/event",
            snippet="YAKTAK 29.08 Київ Atlas 800-3000 ₴",
            metadata={"source_kind": "ticket", "category_hint": "concerts"},
        )
    )

    assert result.is_relevant is True
    assert result.category == "concerts"
    assert result.relevance_score >= 80


def test_new_artist_alias_matching_latin_and_cyrillic() -> None:
    engine = RelevanceEngine(
        [
            TrackedEntity(
                name="Max Barskih",
                aliases=["Max Barskih", "Макс Барських", "Макс Барских"],
            )
        ],
        threshold=60,
    )

    result = engine.analyze(
        RawItem(
            source_name="Test",
            source_url="https://example.com",
            title="Макс Барських анонсував великий тур",
            url="https://example.com/max-barskih-tour",
            snippet="Артист готує серію концертів для фанів.",
        )
    )

    assert result.is_relevant is True
    assert result.main_entity == "Max Barskih"
    assert result.category == "concerts"


def test_turkey_politics_is_not_classified_as_concert() -> None:
    engine = RelevanceEngine([], threshold=60, content_scope="ukraine_news")

    result = engine.analyze(
        RawItem(
            source_name="TSN",
            source_url="https://example.com",
            title="Переговори з РФ: Україна звернулася до Туреччини за допомогою",
            url="https://example.com/politics",
            snippet="Україна просить дипломатичної підтримки.",
            metadata={"source_priority": 90, "source_credibility": 80},
        )
    )

    assert result.is_relevant is True
    assert result.category == "politics"


def test_short_alias_does_not_match_inside_word() -> None:
    engine = RelevanceEngine([TrackedEntity(name="DOVI", aliases=["DOVI", "Дові", "Дови"])], threshold=60)

    result = engine.analyze(
        RawItem(
            source_name="Test",
            source_url="https://example.com",
            title="Онука Ротару в брендових луках назнімала стильний контент",
            url="https://example.com/fashion",
            snippet="Фото з Парижа.",
        )
    )

    assert result.is_relevant is False
    assert result.matched_entities == []


def _open_engine():
    from app.models import TrackedEntity
    from app.services.relevance import RelevanceEngine

    return RelevanceEngine(
        [TrackedEntity(name="Jerry Heil", aliases=["Джеррі Хейл"])],
        content_scope="stars",
        require_tracked_entity=False,
    )


def _raw(title: str, url: str, **metadata):
    from datetime import UTC, datetime

    from app.models import RawItem

    return RawItem(
        source_name="Oboz Show",
        source_url="https://example.com",
        title=title,
        url=url,
        published_at=datetime.now(UTC),
        snippet="Зірка поділилася новиною в інстаграмі.",
        metadata=metadata,
    )


def test_stars_open_scope_accepts_untracked_showbiz_article() -> None:
    result = _open_engine().analyze(
        _raw("Катерина Кухар вперше показала нового коханого", "https://example.com/show/kuhar")
    )
    assert result.is_relevant is True
    assert "scope:stars_open" in result.reasons


def test_stars_open_scope_still_rejects_horoscopes_and_untracked_tickets() -> None:
    engine = _open_engine()
    assert engine.analyze(_raw("Гороскоп на завтра для всіх знаків зодіаку", "https://example.com/a")).is_relevant is False
    assert (
        engine.analyze(_raw("Концерт гурту Ляпис у Львові 2027 року", "https://karabas.com/e/1", source_kind="ticket")).is_relevant
        is False
    )


def test_stars_default_scope_still_requires_tracked_entity() -> None:
    from app.models import TrackedEntity
    from app.services.relevance import RelevanceEngine

    engine = RelevanceEngine([TrackedEntity(name="Jerry Heil", aliases=["Джеррі Хейл"])], content_scope="stars")
    assert engine.analyze(_raw("Катерина Кухар вперше показала нового коханого", "https://example.com/show/kuhar")).is_relevant is False


def test_stars_open_scope_rejects_lifehack_from_showbiz_feed() -> None:
    engine = _open_engine()
    title = "Не робіть цього з фольгою: популярний лайфгак з соцмереж псує техніку та спричиняє пожежі"
    lead = "Застеляти плиту алюмінієвою фольгою, щоб не витрачати час на прибирання, здається зручним рішенням."
    for url in (
        "https://tsn.ua/other/ne-robit-tsyoho-z-folhoiu-3238415.html",
        "https://tsn.ua/glamur/ne-robit-tsyoho-z-folhoiu-3238415.html",
    ):
        item = _raw(title, url)
        item.snippet = lead
        assert engine.analyze(item).is_relevant is False


def test_ticket_artist_page_without_date_is_rejected() -> None:
    from app.models import RawItem, TrackedEntity
    from app.services.relevance import RelevanceEngine

    engine = RelevanceEngine([TrackedEntity(name="MONATIK", aliases=["MONATIK", "Монатик"])], content_scope="stars")
    item = RawItem(
        source_name="mticket Europe Events",
        source_url="https://mticket.eu/uk",
        title="Монатик (Monatik)",
        url="https://mticket.eu/uk/artist/monatik",
        snippet="Монатик (Monatik)",
        raw_body="source_kind=ticket",
        metadata={"source_kind": "ticket", "category_hint": "concerts"},
    )
    assert engine.analyze(item).is_relevant is False


def test_ticket_post_explains_concert_and_has_ticket_hashtag() -> None:
    from datetime import UTC, datetime, timedelta

    from app.models import RawItem, TrackedEntity
    from app.services.extractor import Extractor
    from app.services.relevance import RelevanceEngine
    from app.services.rewrite import RewriteService

    engine = RelevanceEngine([TrackedEntity(name="MONATIK", aliases=["MONATIK"])], content_scope="stars")
    raw = RawItem(
        source_name="mticket Europe Events",
        source_url="https://mticket.eu/uk",
        title="MONATIK — Великий тур 2027",
        url="https://mticket.eu/uk/event/monatik-warsaw",
        published_at=datetime.now(UTC) + timedelta(days=90),
        snippet="Дата: 14 березня 2027, 19:00 · Місто: Варшава · Місце: COS Torwar · Квитки: від 159 PLN",
        raw_body="source_kind=ticket",
        metadata={"source_kind": "ticket", "category_hint": "concerts"},
    )
    result = engine.analyze(raw)
    text = RewriteService(content_scope="stars")._fallback_rewrite(Extractor().normalize(raw, None, result)).text
    assert "квитки на концерт уже в продажу" in text
    assert "Дата: 14 березня 2027" in text
    assert "Місце: Варшава" in text
    assert text.rstrip().splitlines()[-1] == "#квитки #концерти #MONATIK"
    assert (
        "<i>Підете на концерт, чи ціни на квитки зараз кусаються?</i>" in text
        or "<i>Яку пісню найбільше хотіли б почути наживо на цьому концерті?</i>" in text
    )


def test_untracked_stars_post_uses_stars_style_and_category_hashtag() -> None:
    from app.services.extractor import Extractor
    from app.services.rewrite import RewriteService

    engine = _open_engine()
    raw = _raw("Катерина Кухар вперше показала нового коханого на прогулянці", "https://tsn.ua/glamur/kuhar.html")
    text = RewriteService(content_scope="stars")._fallback_rewrite(Extractor().normalize(raw, None, engine.analyze(raw))).text
    assert text.startswith("💔 <b>Катерина Кухар")
    assert "#новини" not in text
    assert text.rstrip().splitlines()[-1] == "#стосунки #шоубіз"


def test_formatter_strips_emoji_icons_by_default() -> None:
    from app.models import NormalizedItem, RewriteResult
    from app.services.formatter import TelegramFormatter

    item = NormalizedItem(source_name="x", title="t", url="https://e.com", canonical_url="https://e.com", fingerprint="f", similarity_key="t")
    rewrite = RewriteResult(hook="h", text="💔 <b>Заголовок</b>\n\n▪️ факт\n\n#стосунки", short_title="t", hashtags=[])
    assert TelegramFormatter("stars").format_post(item, rewrite) == "<b>Заголовок</b>\n\nфакт\n\n#стосунки"
    assert "💔" in TelegramFormatter("stars", post_emojis=True).format_post(item, rewrite)


def test_formatter_layouts_and_category_hashtag() -> None:
    from app.models import NormalizedItem, RewriteResult
    from app.services.formatter import TelegramFormatter

    item = NormalizedItem(
        source_name="x", title="t", url="https://e.com", canonical_url="https://e.com",
        fingerprint="f", similarity_key="t", category="relationships",
    )
    text = (
        "<b>Заголовок</b>\n\nфакт один\nфакт два\n\nцитата\n\n"
        'Більше в джерелі: <a href="https://e.com">x</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n#старий'
    )
    rewrite = RewriteResult(hook="h", text=text, short_title="t", hashtags=[])
    detailed = TelegramFormatter("stars", post_format="detailed", category_hashtags=True).format_post(item, rewrite)
    standard = TelegramFormatter("stars", post_format="standard", category_hashtags=True).format_post(item, rewrite)
    short = TelegramFormatter("stars", post_format="short", category_hashtags=False).format_post(item, rewrite)
    assert "цитата" in detailed and detailed.splitlines()[-1].startswith("#стосунки") and "#старий" not in detailed
    assert "факт один" in standard and "факт два" not in standard and "цитата" not in standard
    assert short.startswith("<b>Заголовок</b>\n\nБільше в джерелі") and "#" not in short.split("</a></b>")[-1]


def test_panel_settings_override_env_and_sources(tmp_path) -> None:
    from app.config import Settings
    from app.db import Database
    from app.panel_settings import apply_panel_settings

    db = Database(tmp_path / "app.db")
    db.migrate()
    db.seed_defaults("stars")
    names = [row["name"] for row in db.get_enabled_sources()]
    assert names
    db.save_channel_settings(
        {"paused": True, "post_format": "short", "min_post_interval_minutes": 45, "post_emojis": "bad", "sources": {names[0]: False}}
    )
    settings = apply_panel_settings(Settings(auto_publish=True), db.get_channel_settings())
    assert settings.auto_publish is False
    assert settings.post_format == "short"
    assert settings.min_post_interval_minutes == 45
    assert settings.post_emojis is False
    assert names[0] not in [row["name"] for row in db.get_enabled_sources()]


def _whitelist_engine():
    from app.constants import DEFAULT_TRACKED_ENTITIES
    from app.models import TrackedEntity
    from app.services.relevance import RelevanceEngine

    entities = [TrackedEntity(name=e["name"], aliases=e["aliases"], category=e["category"], priority=e["priority"])
                for e in DEFAULT_TRACKED_ENTITIES]
    return RelevanceEngine(entities, content_scope="stars", require_tracked_entity=True)


def _wl_raw(title: str, snippet: str = ""):
    from app.models import RawItem
    return RawItem(source_name="TSN Glamur", source_url="https://tsn.ua", title=title,
                   url="https://tsn.ua/glamur/x", snippet=snippet)


def test_whitelist_has_no_duplicate_names_and_marks_priorities() -> None:
    from app.constants import DEFAULT_TRACKED_ENTITIES
    names = [e["name"] for e in DEFAULT_TRACKED_ENTITIES]
    assert len(names) == len(set(names))
    assert all(e["priority"] in {"P1", "P2"} for e in DEFAULT_TRACKED_ENTITIES)
    by = {e["name"]: e for e in DEFAULT_TRACKED_ENTITIES}
    assert by["Юлія Верба"]["priority"] == "P1" and by["Олександр Усик"]["priority"] == "P2"


def test_stem_alias_matches_ukrainian_cases() -> None:
    result = _whitelist_engine().analyze(_wl_raw("Дружина Олексія Дурнєва показала нове фото з відпочинку"))
    assert result.is_relevant and "Олексій Дурнєв" in result.matched_entities
    assert "whitelist:p1" in result.reasons


def test_passing_mention_is_not_news() -> None:
    # P2 name only in the body: dropped
    result = _whitelist_engine().analyze(
        _wl_raw("Українська співачка вийшла заміж за бізнесмена", "На весіллі був і Сергій Притула")
    )
    assert "Сергій Притула" not in result.matched_entities
    # P2 in the headline: a story about them
    result = _whitelist_engine().analyze(_wl_raw("Сергій Притула вперше показав доньку"))
    assert result.is_relevant and result.matched_entities == ["Сергій Притула"]


def test_whitelist_mode_rejects_showbiz_without_listed_person() -> None:
    result = _whitelist_engine().analyze(_wl_raw("Відома акторка серіалу розлучилася з чоловіком після 10 років шлюбу"))
    assert not result.is_relevant


def test_whitelist_entries_do_not_overlap() -> None:
    from app.constants import DEFAULT_TRACKED_ENTITIES as E
    from app.utils.text import normalize_for_match
    engine = _whitelist_engine()
    for a in E:
        names = normalize_for_match(" ".join(x for x in [a["name"], *a["aliases"]] if not x.endswith("*")))
        for b in E:
            if a is not b:
                assert not any(engine._contains_alias(names, al) for al in [b["name"], *b["aliases"]]), (a["name"], b["name"])


def test_retired_duplicates_are_switched_off(tmp_path) -> None:
    from app.db import Database
    db = Database(tmp_path / "w.db")
    db.migrate()
    with db.connect() as conn:
        conn.execute("INSERT INTO tracked_entities (name, aliases_json, created_at) VALUES ('Катя Осадча', '[]', 'x')")
    db.seed_defaults("stars")
    active = {e.name: e for e in db.get_tracked_entities()}
    assert "Катя Осадча" not in active
    assert active["Kateryna Osadcha"].priority == "P1" and active["Kateryna Osadcha"].category == "tv"


def test_industry_entities_need_an_event_story() -> None:
    engine = _whitelist_engine()
    concert = engine.analyze(_wl_raw(
        "Atlas Weekend оголосив дати фестивалю 2027", "Фестиваль відбудеться в Києві, квитки на концерт уже в продажу."))
    assert concert.is_relevant and concert.main_entity == "Atlas Weekend"
    from app.services.stars_editorial import entity_hashtag
    assert entity_hashtag("Atlas Weekend") == "#AtlasWeekend"

    venue_shelter = engine.analyze(_wl_raw(
        "У Києві пролунали вибухи", "Люди ховалися в укритті біля Палацу спорту під час повітряної тривоги."))
    assert "Палац спорту" not in venue_shelter.matched_entities

    venue_concert = engine.analyze(_wl_raw(
        "Великий концерт у Палаці спорту", "Артисти виступлять із концертом, квитки вже у продажу."))
    assert "Палац спорту" in venue_concert.matched_entities


def test_star_beats_venue_as_main_entity() -> None:
    engine = _whitelist_engine()
    result = engine.analyze(_wl_raw(
        "Джеррі Хейл дасть концерт у Палаці спорту", "Співачка анонсувала великий сольний концерт, квитки в продажу."))
    assert result.main_entity == "Jerry Heil"
    assert "Палац спорту" in result.matched_entities


def test_ticket_listing_with_only_venue_or_seller_is_dropped() -> None:
    from app.models import RawItem
    engine = _whitelist_engine()
    raw = RawItem(source_name="Karabas Concerts", source_url="https://karabas.com", title="Вечір романсів",
                  url="https://karabas.com/x", snippet="15 грудня 2026, 19:00, Палац спорту, Київ. Karabas",
                  metadata={"source_kind": "ticket"})
    assert not engine.analyze(raw).is_relevant


def test_russian_language_articles_are_blocked_in_ukrainian_channels() -> None:
    engine = _whitelist_engine()
    ru_glavred_1 = _wl_raw(
        '"Вижу изменения": Alyona Alyona показала новую фигуру после похудения',
        "Рэп-исполнительница рассказала, сколько потеряла в весе и сантиметрах после операции.",
    )
    ru_glavred_2 = _wl_raw(
        '"Развонялись": Макс Барских разошелся в Threads и зацепил Пивоварова',
        "Певец вступил в перепалку со зрителями после задержки концерта.",
    )
    uk_story = _wl_raw(
        "Alyona alyona після зменшення шлунку показала нові параметри",
        "Реперка відверто розповіла, скільки кілограмів втратила за півтора місяця.",
    )
    r1 = engine.analyze(ru_glavred_1)
    r2 = engine.analyze(ru_glavred_2)
    r_uk = engine.analyze(uk_story)
    assert not r1.is_relevant and "blocked:russian_language" in r1.reasons
    assert not r2.is_relevant and "blocked:russian_language" in r2.reasons
    assert r_uk.is_relevant and r_uk.main_entity == "alyona alyona"
