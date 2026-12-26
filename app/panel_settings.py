"""Channel settings edited from the web control panel.

The panel writes one JSON document per channel database into the
``channel_settings`` table (key ``config``). Every bot run reads it and lays it
over the environment-based Settings, so the panel wins over workflow defaults.
Unknown or invalid values are ignored, never fatal.
"""

from __future__ import annotations

from typing import Any

import structlog

from app.config import Settings

log = structlog.get_logger()

POST_FORMATS = ("detailed", "standard", "short")
TELEGRAM_MEDIA_MODES = ("album", "cover", "raw", "none")
INSTAGRAM_FORMATS = ("carousel", "card_reels", "card", "reels")

# panel key -> (min, max)
_INT_FIELDS = {
    "min_post_interval_minutes": (0, 24 * 60),
    "urgent_post_interval_minutes": (0, 24 * 60),
    "max_item_age_hours": (1, 72),
    "instagram_min_interval_minutes": (0, 24 * 60),
    "instagram_daily_cap": (0, 20),
    "daily_polls_cap": (0, 5),
    "telegram_album_max_photos": (1, 5),
    "min_body_chars": (0, 300),
    "short_video_daily_cap": (0, 20),
    "ad_slot_every_n_posts": (0, 100),
}
_BOOL_FIELDS = (
    "post_emojis",
    "category_hashtags",
    "stars_require_tracked_entity",
    "quiet_hours_enabled",
    "instagram_enabled",
    "instagram_during_quiet_hours",
    "show_external_source_link",
    "show_engagement_question",
    "show_fomo_footer",
    "cover_show_badges",
    "require_proof_photo_for_visual_posts",
    "youtube_shorts_enabled",
    "tiktok_mirror_enabled",
)


def apply_panel_settings(settings: Settings, panel: dict[str, Any] | None) -> Settings:
    if not panel:
        return settings
    update: dict[str, Any] = {}
    for key in _BOOL_FIELDS:
        if isinstance(panel.get(key), bool):
            update[key] = panel[key]
    for key, (low, high) in _INT_FIELDS.items():
        value = panel.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
            update[key] = value
    if panel.get("post_format") in POST_FORMATS:
        update["post_format"] = panel["post_format"]
    if panel.get("telegram_media_mode") in TELEGRAM_MEDIA_MODES:
        update["telegram_media_mode"] = panel["telegram_media_mode"]
        update["telegram_branded_cover"] = panel["telegram_media_mode"] in {"album", "cover"}
    if panel.get("instagram_format") in INSTAGRAM_FORMATS:
        update["instagram_format"] = panel["instagram_format"]
    brand = panel.get("cover_brand_label")
    if isinstance(brand, str) and 1 <= len(brand.strip()) <= 32:
        update["cover_brand_label"] = brand.strip()
    ad_contact = panel.get("ad_contact_handle")
    if isinstance(ad_contact, str) and len(ad_contact.strip()) <= 64:
        update["ad_contact_handle"] = ad_contact.strip()
    if panel.get("paused") is True:
        # Keep scanning, stop sending: queued items simply wait (and expire by freshness).
        update["auto_publish"] = False
    if update:
        log.info("panel_settings_applied", **{k: v for k, v in update.items()})
    return settings.model_copy(update=update)


def source_overrides(panel: dict[str, Any] | None) -> dict[str, bool]:
    sources = (panel or {}).get("sources")
    if not isinstance(sources, dict):
        return {}
    return {str(name): value for name, value in sources.items() if isinstance(value, bool)}
