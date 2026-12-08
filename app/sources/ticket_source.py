from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from app.models import RawItem
from app.sources.base import BaseSource
from app.utils.text import compact_whitespace
from app.utils.urls import absolute_url


PRICE_OR_DATE_RE = re.compile(
    r"(\d{1,2}[./]\d{1,2}|\d{1,2}\s+[а-яіїєґa-z]+|₴|uah|грн|квитк|buy|tickets?)",
    re.IGNORECASE,
)


class TicketListingSource(BaseSource):
    """Extract event-like links from ticket marketplaces."""

    def fetch_items(self) -> list[RawItem]:
        soup = self.soup()
        items: list[RawItem] = []
        seen_urls: set[str] = set()
        limit = int(self.config.extra.get("limit", 80))
        for event in self._jsonld_events(soup):
            item = self._event_item(event)
            if not item or item.url in seen_urls:
                continue
            seen_urls.add(item.url)
            items.append(item)
            if len(items) >= limit:
                return items

        for link in soup.select(self.config.selectors.get("event_link", "a[href]")):
            title = compact_whitespace(link.get_text(" ", strip=True))
            href = link.get("href") or ""
            url = absolute_url(self.config.base_url, href)
            if url in seen_urls:
                continue
            card = link.find_parent(["article", "li"]) or link.parent or link
            card_text = compact_whitespace(card.get_text(" ", strip=True))
            if not self._looks_like_event(title, url, card_text):
                continue
            image_url = self.extract_image_url(card)
            seen_urls.add(url)
            items.append(
                RawItem(
                    source_name=self.config.name,
                    source_url=self.config.base_url,
                    title=title,
                    url=url,
                    snippet=card_text or title,
                    raw_body="source_kind=ticket",
                    metadata={
                        "source_kind": "ticket",
                        "category_hint": "concerts",
                        **({"image_url": image_url} if image_url else {}),
                    },
                )
            )
            if len(items) >= limit:
                break
        return items

    def _jsonld_events(self, soup) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        pending: list[Any] = []
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                pending.append(json.loads(script.string or script.get_text(" ", strip=True)))
            except json.JSONDecodeError:
                continue
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            pending.extend(node.get("@graph", []) if isinstance(node.get("@graph"), list) else [])
            node_type = node.get("@type", [])
            types = node_type if isinstance(node_type, list) else [node_type]
            if any("event" in str(value).casefold() for value in types) and node.get("name"):
                events.append(node)
        return events

    def _event_item(self, event: dict[str, Any]) -> RawItem | None:
        status = str(event.get("eventStatus") or "").casefold()
        if "cancelled" in status or "postponed" in status:
            return None

        start_raw = str(event.get("startDate") or "").strip()
        start_at = self._parse_datetime(start_raw)
        if start_at and start_at.astimezone(UTC) < datetime.now(UTC):
            return None

        event_name = compact_whitespace(str(event.get("name") or ""))
        performer_names = self._names(event.get("performer"))
        performer_names = performer_names[:2]
        title = event_name
        if performer_names and not all(self._name_in_text(name, event_name) for name in performer_names):
            title = f"{', '.join(performer_names)} — {event_name}"

        event_url = absolute_url(self.config.base_url, str(event.get("url") or ""))
        if not event_url or event_url.rstrip("/") == self.config.base_url.rstrip("/"):
            return None

        location = event.get("location") or {}
        if isinstance(location, list):
            location = location[0] if location else {}
        if isinstance(location, str):
            location = {"name": location}
        if not isinstance(location, dict):
            location = {}
        address = location.get("address") or {}
        if isinstance(address, str):
            address_text = compact_whitespace(address)
        elif isinstance(address, dict):
            address_text = compact_whitespace(
                " ".join(
                    str(address.get(key) or "")
                    for key in ("addressLocality", "addressRegion", "addressCountry")
                )
            )
        else:
            address_text = ""
        venue = compact_whitespace(str(location.get("name") or ""))
        city = compact_whitespace(str(address.get("addressLocality") or "")) if isinstance(address, dict) else ""
        if not city:
            city = address_text

        details: list[str] = []
        date_text = self._format_event_date(start_at) if start_at else start_raw
        if date_text:
            details.append(f"Дата: {date_text}")
        if city:
            details.append(f"Місто: {city}")
        if venue:
            details.append(f"Місце: {venue}")
        price = self._offer_price(event.get("offers"))
        if price:
            details.append(f"Квитки: {price}")

        image_url = self._event_image(event.get("image"))
        metadata: dict[str, Any] = {
            "source_kind": "ticket",
            "category_hint": "concerts",
            "performers": performer_names,
            "event_date": start_raw,
            "event_city": city,
            "event_venue": venue,
            "event_price": price,
        }
        if image_url:
            metadata["image_url"] = absolute_url(event_url, image_url)
        return RawItem(
            source_name=self.config.name,
            source_url=self.config.base_url,
            title=title,
            url=event_url,
            published_at=start_at,
            snippet=" · ".join(details),
            raw_body="source_kind=ticket",
            metadata=metadata,
        )

    def _parse_datetime(self, value: str) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed

    def _format_event_date(self, value: datetime) -> str:
        months = (
            "січня", "лютого", "березня", "квітня", "травня", "червня",
            "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
        )
        result = f"{value.day} {months[value.month - 1]} {value.year}"
        if value.hour or value.minute:
            result += f", {value.hour:02d}:{value.minute:02d}"
        return result

    def _names(self, value: Any) -> list[str]:
        if not value:
            return []
        nodes = value if isinstance(value, list) else [value]
        return [
            compact_whitespace(str(node.get("name") if isinstance(node, dict) else node))
            for node in nodes
            if isinstance(node, (dict, str)) and (node.get("name") if isinstance(node, dict) else node)
        ]

    def _name_in_text(self, name: str, text: str) -> bool:
        return name.casefold() in text.casefold()

    def _offer_price(self, offers: Any) -> str:
        nodes = offers if isinstance(offers, list) else [offers]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            amount = node.get("lowPrice") or node.get("price") or node.get("highPrice")
            currency = str(node.get("priceCurrency") or "").strip().upper()
            if amount is not None:
                return f"від {amount} {currency}".strip()
        return ""

    def _event_image(self, value: Any) -> str:
        if isinstance(value, list):
            value = value[0] if value else ""
        if isinstance(value, dict):
            value = value.get("url") or value.get("contentUrl") or ""
        return str(value or "").strip()

    def _looks_like_event(self, title: str, url: str, context: str = "") -> bool:
        if len(title) < 8:
            return False
        lowered_url = url.casefold()
        if any(skip in lowered_url for skip in ("login", "help", "offer", "privacy", "payment", "delivery")):
            return False
        return bool(PRICE_OR_DATE_RE.search(f"{title} {context}")) or any(
            token in lowered_url for token in ("concert", "event", "tickets", "kvit", "afisha", "artist/")
        )
