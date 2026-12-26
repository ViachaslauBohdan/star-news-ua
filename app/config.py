from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


AISTUDIO_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


class Settings(BaseSettings):
    app_profile: str = "stars"
    telegram_bot_token: str = ""
    telegram_channel_id: str = ""
    telegram_admin_chat_id: str = ""
    openai_api_key: str = ""
    aistudio_api_key: str = ""
    aistudio_model: str = "gemini-3.5-flash-lite"
    llm_provider: str = "auto"

    app_language: str = "uk"
    content_scope: str = "stars"
    dry_run: bool = True
    auto_publish: bool = False
    preview_mode: bool = False
    enable_instagram: bool = False
    enable_instagram_discovery: bool = False
    instagram_discovery_token: str = ""
    instagram_discovery_batch_size: int = Field(default=8, ge=1, le=25)
    enable_telethon_sources: bool = False
    enable_telegram_public_sources: bool = False
    instagram_export_dir: Path = Path("data/social/instagram")
    instagram_feed_url: str = ""
    instagram_handles_json: str = "{}"

    scan_interval_minutes: int = Field(default=15, ge=1)
    analytics_interval_hours: int = Field(default=24, ge=1)
    relevance_threshold: int = Field(default=60, ge=0, le=100)
    fuzzy_dup_threshold: int = Field(default=88, ge=0, le=100)
    ad_slot_every_n_posts: int = Field(default=0, ge=0)
    cross_promo_every_n_posts: int = Field(default=0, ge=0)
    sister_channel_handle: str = ""
    sister_channel_pitch: str = ""
    ad_contact_handle: str = ""
    affiliate_params_json: str = "{}"
    quiet_hours_enabled: bool = False
    quiet_hours_start: int = Field(default=23, ge=0, le=23)
    quiet_hours_end: int = Field(default=7, ge=0, le=23)
    show_source_inline_button: bool = False
    # Keep readers inside Telegram by default for editorial posts (ticket/affiliate links still stay clickable).
    show_external_source_link: bool = True
    # Render a single branded 1080x1350 cover card with the factual headline on the photo for Telegram posts.
    telegram_branded_cover: bool = False
    # Telegram media mode: "album" (cover + 1-2 proof photos from article), "cover" (1 branded card), "raw", or "none".
    telegram_media_mode: str = "cover"
    telegram_album_max_photos: int = Field(default=3, ge=1, le=5)
    cover_brand_label: str = "@zirki_ua"
    cover_show_badges: bool = False
    show_engagement_question: bool = True
    show_fomo_footer: bool = True
    require_proof_photo_for_visual_posts: bool = False
    min_body_chars: int = Field(default=0, ge=0, le=500)
    # Native Telegram polls (1-2 per Kyiv day on top showbiz stories to boost ERR).
    daily_polls_cap: int = Field(default=0, ge=0, le=5)
    poll_min_interval_hours: int = Field(default=5, ge=1)
    # Public channel username (without @) for the "share" button under each post; empty = no button.
    share_button_channel: str = ""
    delayed_publish_seconds: int = Field(default=300, ge=0)
    min_post_interval_minutes: int = Field(default=0, ge=0)
    stars_entity_cooldown_minutes: int = Field(default=0, ge=0)
    stars_require_tracked_entity: bool = True
    post_emojis: bool = False
    category_hashtags: bool = True
    post_format: str = "detailed"
    instagram_enabled: bool = False
    instagram_user_id: str = ""
    instagram_access_token: str = ""
    instagram_min_interval_minutes: int = Field(default=30, ge=0)
    instagram_daily_cap: int = Field(default=45, ge=0, le=50)
    instagram_media_branch: str = "ig-media"
    instagram_format: str = "carousel"
    instagram_min_virality_score: int = Field(default=0, ge=0, le=100)
    instagram_entity_cooldown_hours: int = Field(default=0, ge=0)
    instagram_ai_copy: bool = True
    # During quiet hours Telegram stays silent, but Instagram keeps posting (paced as above).
    instagram_during_quiet_hours: bool = True
    # Multi-platform short-video mirror (reuses rendered 9:16 MP4 Reels for YouTube Shorts & TikTok webhook).
    youtube_shorts_enabled: bool = False
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    tiktok_mirror_enabled: bool = False
    tiktok_webhook_url: str = ""
    tiktok_webhook_token: str = ""
    short_video_daily_cap: int = Field(default=3, ge=0, le=20)
    github_token: str = ""
    github_repository: str = ""
    urgent_post_interval_minutes: int = Field(default=2, ge=0)
    max_publish_per_run: int = Field(default=3, ge=0)
    max_item_age_hours: int = Field(default=0, ge=0)
    require_published_at_for_freshness: bool = False

    db_path: Path = Path("data/app.db")
    database_url: str = ""
    log_level: str = "INFO"
    http_timeout_seconds: int = Field(default=15, ge=1)
    source_fetch_concurrency: int = Field(default=4, ge=1, le=8)
    user_agent: str = "UAStarsMoneyBot/1.0 (+https://telegram.org)"
    enable_openai: bool = False
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def resolve_llm_config(self) -> tuple[str, str, str]:
        """Return (api_key, base_url, model) supporting OpenAI or Google AI Studio (Gemini)."""
        provider = (self.llm_provider or "auto").strip().lower()
        openai_key = (self.openai_api_key or "").strip()
        aistudio_key = (self.aistudio_api_key or "").strip()
        custom_base = (self.openai_base_url or "").strip()

        if provider == "aistudio" and aistudio_key:
            return aistudio_key, custom_base or AISTUDIO_OPENAI_BASE_URL, (self.aistudio_model or "gemini-2.5-flash").strip()
        if openai_key and provider != "aistudio":
            return openai_key, custom_base, (self.openai_model or "gpt-4o-mini").strip()
        if aistudio_key:
            return aistudio_key, custom_base or AISTUDIO_OPENAI_BASE_URL, (self.aistudio_model or "gemini-2.5-flash").strip()
        return "", custom_base, (self.openai_model or "gpt-4o-mini").strip()


def get_settings(env_file: str | Path | None = None) -> Settings:
    if env_file:
        return Settings(_env_file=(".env", env_file))
    return Settings()
