from app.models import NormalizedItem, RewriteResult
from app.services.formatter import TelegramFormatter


def test_formatter_escapes_html_and_preserves_final_post_layout() -> None:
    item = NormalizedItem(
        source_id=1,
        source_name="Source <Test>",
        title="Title",
        url="https://example.com/news?a=1&b=2",
        canonical_url="https://example.com/news",
        raw_snippet="snippet",
        matched_entities=["Okean Elzy"],
        category="releases",
        fingerprint="abc",
        similarity_key="title",
        relevance_score=90,
    )
    rewrite = RewriteResult(
        hook="Hook <hot>",
        text="⚡️ Hook <hot>\n\nBody & details\n\n👉 Деталі: https://example.com/news?a=1&b=2\n\n#новини",
        short_title="Short",
        hashtags=["#OkeanElzy", "#releases"],
    )

    text = TelegramFormatter(content_scope="other").format_post(item, rewrite)

    assert "&lt;hot&gt;" in text
    assert "https://example.com/news?a=1&amp;b=2" in text
    assert "\n\n" in text
    assert "#новини" in text


def test_formatter_strips_single_char_junk_body_lines() -> None:
    item = NormalizedItem(
        source_name="UKR.NET Show Business",
        title="Макс Барських жорстко відповів фанатці",
        url="https://example.com/barskih",
        canonical_url="https://example.com/barskih",
        matched_entities=["Max Barskih"],
        category="concerts",
        fingerprint="fp-junk",
        similarity_key="barskih",
    )
    rewrite = RewriteResult(
        hook="Макс Барських жорстко відповів фанатці",
        text=(
            "<b>Макс Барських жорстко відповів фанатці</b>\n\n"
            "%\n\n"
            "<i>Підете на концерт?</i>\n\n"
            'Більше в джерелі: <a href="https://example.com/barskih">UKR.NET</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n'
            "#концерти #МаксБарських"
        ),
        short_title="Макс Барських",
        hashtags=[],
    )
    out = TelegramFormatter(content_scope="stars").format_post(item, rewrite)
    assert "\n\n%\n\n" not in out
    assert "Підете на концерт?" in out


def test_formatter_strips_read_more_on_site_boilerplate() -> None:
    item = NormalizedItem(
        source_name="RBC Lite",
        title="Чоловік FIЇNKA розповів про підготовку до Нацвідбору",
        url="https://example.com/fiinka",
        canonical_url="https://example.com/fiinka",
        matched_entities=["FIЇNKA"],
        category="scandal",
        fingerprint="fp-readmore",
        similarity_key="fiinka",
    )
    rewrite = RewriteResult(
        hook="Чоловік FIЇNKA розповів про підготовку до Нацвідбору",
        text=(
            "<b>Чоловік FIЇNKA розповів про підготовку до Нацвідбору</b>\n\n"
            "Подробиці читайте на сайті\n\n"
            "<i>Чим закінчиться ця історія?</i>\n\n"
            'Більше в джерелі: <a href="https://example.com/fiinka">RBC</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n'
            "#скандал #FIЇNKA"
        ),
        short_title="FIЇNKA",
        hashtags=[],
    )
    out = TelegramFormatter(content_scope="stars").format_post(item, rewrite)
    assert "Подробиці читайте на сайті" not in out
    assert "Чим закінчиться ця історія?" in out


def test_formatter_hides_outbound_news_link_when_disabled_but_keeps_tickets() -> None:
    news_item = NormalizedItem(
        source_name="TSN Glamur",
        title="Тіна Кароль відповіла на критику",
        url="https://tsn.ua/glamur/tina-1",
        canonical_url="https://tsn.ua/glamur/tina-1",
        matched_entities=["Tina Karol"],
        category="scandal",
        fingerprint="fp-nolink",
        similarity_key="tina",
    )
    ticket_item = NormalizedItem(
        source_name="Concert.ua",
        title="Анна Трінчер — концерт у Варшаві",
        url="https://concert.ua/uk/event/anna-trincher",
        canonical_url="https://concert.ua/uk/event/anna-trincher",
        raw_body="source_kind=ticket",
        matched_entities=["Anna Trincher"],
        category="concerts",
        fingerprint="fp-ticket",
        similarity_key="trincher",
    )
    rewrite_news = RewriteResult(
        hook="Тіна Кароль відповіла на критику",
        text=(
            "<b>Тіна Кароль відповіла на критику</b>\n\n"
            "Співачка пояснила свою позицію у прямому ефірі.\n\n"
            'Більше в джерелі: <a href="https://tsn.ua/glamur/tina-1">TSN Glamur</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n'
            "#скандал #ТінаКароль"
        ),
        short_title="Тіна Кароль",
        hashtags=[],
    )
    rewrite_ticket = RewriteResult(
        hook="Анна Трінчер — концерт у Варшаві",
        text=(
            "<b>Анна Трінчер — концерт у Варшаві</b>\n\n"
            "Квитки від 199 PLN.\n\n"
            'Більше в джерелі: <a href="https://concert.ua/uk/event/anna-trincher">Concert.ua</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n'
            "#квитки #АннаТрінчер"
        ),
        short_title="Анна Трінчер",
        hashtags=[],
    )

    fmt = TelegramFormatter(content_scope="stars", show_external_source_link=False)
    news_out = fmt.format_post(news_item, rewrite_news)
    ticket_out = fmt.format_post(ticket_item, rewrite_ticket)

    assert "https://tsn.ua/glamur/tina-1" not in news_out
    assert "Джерело" not in news_out
    assert "TSN Glamur" not in news_out
    assert "https://t.me/uastarsnews" in news_out
    assert 'href="https://concert.ua/uk/event/anna-trincher"' in ticket_out

