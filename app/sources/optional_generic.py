from __future__ import annotations

from app.sources.base import SourceConfig
from app.sources.html_source import HTMLSource
from app.sources.rss_source import RSSSource
from app.sources.telegram_public import TelegramPublicSource
from app.sources.ticket_source import TicketListingSource


def build_generic_source(
    config: SourceConfig,
    timeout: int,
    user_agent: str,
    *,
    openai_api_key: str = "",
    openai_base_url: str = "",
    max_age_hours: int = 8,
):
    if config.type == "rss":
        return RSSSource(config, timeout=timeout, user_agent=user_agent)
    if config.type == "ticket_html":
        return TicketListingSource(config, timeout=timeout, user_agent=user_agent)
    if config.type == "telegram_public":
        return TelegramPublicSource(
            config,
            timeout=timeout,
            user_agent=user_agent,
            openai_api_key=openai_api_key,
            openai_base_url=openai_base_url,
            max_age_hours=max_age_hours,
        )
    return HTMLSource(config, timeout=timeout, user_agent=user_agent)
