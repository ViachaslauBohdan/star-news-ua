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
