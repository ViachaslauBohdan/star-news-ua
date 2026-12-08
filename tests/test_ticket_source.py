from __future__ import annotations

from datetime import UTC, datetime, timedelta

from bs4 import BeautifulSoup

from app.models import NormalizedItem
from app.services.rewrite import RewriteService
from app.sources.base import SourceConfig
from app.sources.ticket_source import TicketListingSource


def make_source() -> TicketListingSource:
    return TicketListingSource(
        SourceConfig(
            name="mticket Europe Events",
            base_url="https://mticket.eu/uk",
            type="ticket_html",
        )
    )


def test_ticket_source_extracts_schema_event_and_live_facts() -> None:
    source = make_source()
    start = (datetime.now(UTC) + timedelta(days=30)).astimezone().replace(hour=19, minute=30, second=0, microsecond=0)
    document = BeautifulSoup(
        f'''<script type="application/ld+json">{{
          "@type":"MusicEvent",
          "name":"PULSE OF NATION fest",
          "url":"/uk/prague/pulse-of-nation.html",
          "startDate":"{start.isoformat()}",
          "performer":[{{"@type":"Person","name":"Jerry Heil"}}],
          "location":{{"name":"Areál7","address":{{"addressLocality":"Прага"}}}},
          "offers":{{"lowPrice":"1400","priceCurrency":"CZK"}},
          "image":"https://mticket.eu/images/pulse.jpg"
        }}</script>''',
        "html.parser",
    )

    [event] = source._jsonld_events(document)
    item = source._event_item(event)

    assert item is not None
    assert item.title == "Jerry Heil — PULSE OF NATION fest"
    assert item.url == "https://mticket.eu/uk/prague/pulse-of-nation.html"
    assert "Місто: Прага" in item.snippet
    assert "Місце: Areál7" in item.snippet
    assert "Квитки: від 1400 CZK" in item.snippet
    assert item.metadata["category_hint"] == "concerts"
    assert item.metadata["image_url"] == "https://mticket.eu/images/pulse.jpg"


def test_ticket_source_skips_cancelled_and_past_events() -> None:
    source = make_source()
    event = {
        "@type": "MusicEvent",
        "name": "UA artist live show",
        "url": "/event/ua-artist",
        "startDate": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
    }
    assert source._event_item(event) is None
    event["startDate"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    event["eventStatus"] = "https://schema.org/EventCancelled"
    assert source._event_item(event) is None


def test_concert_post_uses_only_event_facts_and_has_no_generic_filler() -> None:
    item = NormalizedItem(
        source_name="mticket Europe Events",
        title="Jerry Heil — PULSE OF NATION fest",
        url="https://mticket.eu/uk/prague/pulse-of-nation.html",
        canonical_url="https://mticket.eu/uk/prague/pulse-of-nation.html",
        raw_snippet="Дата: 21 серпня 2027, 19:30 · Місто: Прага · Місце: Areál7 · Квитки: від 1400 CZK",
        raw_body="source_kind=ticket\nimage_url=https://mticket.eu/images/pulse.jpg",
        matched_entities=["Jerry Heil"],
        category="concerts",
        fingerprint="concert-ticket",
        similarity_key="jerry heil pulse fest",
    )

    result = RewriteService(content_scope="stars").rewrite(item)
    post = result.text

    assert "21 серпня 2027, 19:30" in post
    assert "Прага" in post
    assert "Areál7" in post
    assert "від 1400 CZK" in post
    assert "Є сторінка події" not in post
    assert "Фанам варто перевірити" not in post
    assert '<b><a href="https://t.me/uastarsnews">UA Stars News</a></b>' in post


def test_ticket_post_without_structured_facts_does_not_invent_body() -> None:
    item = NormalizedItem(
        source_name="mticket Europe Events",
        title="Jerry Heil — концерт у Празі",
        url="https://mticket.eu/uk/prague/jerry-heil.html",
        canonical_url="https://mticket.eu/uk/prague/jerry-heil.html",
        raw_body="source_kind=ticket",
        matched_entities=["Jerry Heil"],
        category="concerts",
        fingerprint="concert-no-facts",
        similarity_key="jerry heil prague",
    )

    post = RewriteService(content_scope="stars").rewrite(item).text

    assert "Є сторінка події" not in post
    assert "Фанам варто перевірити" not in post
    assert "📅" not in post
    assert "📍" not in post
    assert "🎟" not in post
