from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import requests
import structlog

from app.config import Settings
from app.db import Database
from app.models import NormalizedItem
from app.utils.dates import KYIV_TZ

log = structlog.get_logger()

YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"


def build_shorts_title(headline: str) -> str:
    """Build a YouTube Shorts title <= 100 chars with #Shorts tag."""
    clean = " ".join((headline or "").split()).strip()
    if not clean:
        clean = "Головне про українських зірок"
    if "#shorts" not in clean.casefold():
        suffix = " #Shorts"
        max_base = 100 - len(suffix)
        if len(clean) > max_base:
            clean = clean[: max_base - 1].rstrip(" ,;:-") + "…"
        return clean + suffix
    return clean[:100]


def build_short_video_tags(item: NormalizedItem) -> list[str]:
    base = ["українські зірки", "шоубізнес", "новини зірок", "shorts", "україна"]
    seen = {t.casefold() for t in base}
    out = list(base)
    for ent in item.matched_entities or []:
        clean = str(ent).strip()
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            out.append(clean)
    return out[:10]


class ShortVideoMirror:
    """Mirrors rendered 9:16 MP4 Reels to YouTube Shorts (Data API v3) and TikTok (webhook)."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        session: requests.Session | None = None,
    ):
        self.settings = settings
        self.db = db
        self.http = session or requests.Session()

    @property
    def youtube_ready(self) -> bool:
        return bool(
            self.settings.youtube_shorts_enabled
            and (self.settings.youtube_client_id or "").strip()
            and (self.settings.youtube_client_secret or "").strip()
            and (self.settings.youtube_refresh_token or "").strip()
        )

    @property
    def tiktok_ready(self) -> bool:
        return bool(
            self.settings.tiktok_mirror_enabled
            and (self.settings.tiktok_webhook_url or "").strip()
        )

    @property
    def any_enabled(self) -> bool:
        return self.youtube_ready or self.tiktok_ready

    def _kyiv_today(self) -> str:
        return datetime.now(UTC).astimezone(KYIV_TZ).strftime("%Y-%m-%d")

    def _refresh_youtube_access_token(self) -> str:
        resp = self.http.post(
            YOUTUBE_TOKEN_URL,
            data={
                "client_id": self.settings.youtube_client_id.strip(),
                "client_secret": self.settings.youtube_client_secret.strip(),
                "refresh_token": self.settings.youtube_refresh_token.strip(),
                "grant_type": "refresh_token",
            },
            timeout=20,
        )
        resp.raise_for_status()
        token = str((resp.json() or {}).get("access_token") or "").strip()
        if not token:
            raise RuntimeError("YouTube OAuth response missing access_token")
        return token

    def publish_youtube_short(
        self,
        *,
        mp4_bytes: bytes,
        title: str,
        description: str,
        tags: list[str],
    ) -> dict[str, Any]:
        access_token = self._refresh_youtube_access_token()
        boundary = f"yt_short_{uuid.uuid4().hex}"
        metadata = {
            "snippet": {
                "title": build_shorts_title(title),
                "description": (description or "")[:4900],
                "tags": tags[:10],
                "categoryId": "24",  # Entertainment
                "defaultLanguage": "uk",
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": False,
            },
        }
        meta_json = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        body = (
            f"--{boundary}\r\n"
            f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        ).encode("utf-8") + meta_json + (
            f"\r\n--{boundary}\r\n"
            f"Content-Type: video/mp4\r\n\r\n"
        ).encode("utf-8") + mp4_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        resp = self.http.post(
            YOUTUBE_UPLOAD_URL,
            params={"uploadType": "multipart", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": f"multipart/related; boundary={boundary}",
            },
            data=body,
            timeout=90,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        vid = str(payload.get("id") or "")
        return {
            "ok": bool(vid),
            "video_id": vid,
            "url": f"https://youtube.com/shorts/{vid}" if vid else "",
        }

    def publish_tiktok_webhook(
        self,
        *,
        video_url: str,
        title: str,
        caption: str,
        tags: list[str],
        entity: str,
        item_id: int,
    ) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        tok = (self.settings.tiktok_webhook_token or "").strip()
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        resp = self.http.post(
            self.settings.tiktok_webhook_url.strip(),
            headers=headers,
            json={
                "platform": "tiktok",
                "item_id": item_id,
                "video_url": video_url,
                "title": title,
                "caption": caption[:2200],
                "tags": tags[:10],
                "entity": entity,
            },
            timeout=30,
        )
        resp.raise_for_status()
        return {"ok": True, "status": resp.status_code}

    def mirror(
        self,
        *,
        item_id: int,
        item: NormalizedItem,
        mp4_bytes: bytes,
        hosted_video_url: str,
        caption: str,
        headline: str,
    ) -> dict[str, Any]:
        results: dict[str, Any] = {"youtube": None, "tiktok": None}
        if not self.any_enabled:
            return results
        if self.settings.dry_run:
            log.info("short_video_mirror_dry_run", item_id=item_id, youtube=self.youtube_ready, tiktok=self.tiktok_ready)
            return {"youtube": {"skipped": "dry_run"} if self.youtube_ready else None,
                    "tiktok": {"skipped": "dry_run"} if self.tiktok_ready else None}

        today = self._kyiv_today()
        cap = max(0, int(self.settings.short_video_daily_cap))
        tags = build_short_video_tags(item)
        entity = (item.matched_entities[0] if item.matched_entities else "") or ""

        if self.youtube_ready and mp4_bytes:
            if cap > 0 and self.db.special_post_count_today("youtube_short", today) >= cap:
                results["youtube"] = {"skipped": "daily_cap"}
            else:
                try:
                    yt_res = self.publish_youtube_short(
                        mp4_bytes=mp4_bytes,
                        title=headline or item.title,
                        description=caption,
                        tags=tags,
                    )
                    results["youtube"] = yt_res
                    if yt_res.get("ok"):
                        self.db.record_special_post(
                            telegram_message_id=None,
                            telegram_chat_id="youtube_shorts",
                            published_text=f"item:{item_id} {yt_res.get('url') or headline}",
                            post_type="youtube_short",
                            category=item.category or "other",
                            source_name=item.source_name,
                        )
                        log.info("youtube_short_published", item_id=item_id, video_id=yt_res.get("video_id"))
                except Exception as exc:
                    log.warning("youtube_short_failed", item_id=item_id, error=str(exc)[:300])
                    results["youtube"] = {"ok": False, "error": str(exc)[:200]}

        if self.tiktok_ready and hosted_video_url:
            if cap > 0 and self.db.special_post_count_today("tiktok_video", today) >= cap:
                results["tiktok"] = {"skipped": "daily_cap"}
            else:
                try:
                    tt_res = self.publish_tiktok_webhook(
                        video_url=hosted_video_url,
                        title=headline or item.title,
                        caption=caption,
                        tags=tags,
                        entity=entity,
                        item_id=item_id,
                    )
                    results["tiktok"] = tt_res
                    if tt_res.get("ok"):
                        self.db.record_special_post(
                            telegram_message_id=None,
                            telegram_chat_id="tiktok_webhook",
                            published_text=f"item:{item_id} {hosted_video_url}",
                            post_type="tiktok_video",
                            category=item.category or "other",
                            source_name=item.source_name,
                        )
                        log.info("tiktok_mirror_sent", item_id=item_id, status=tt_res.get("status"))
                except Exception as exc:
                    log.warning("tiktok_mirror_failed", item_id=item_id, error=str(exc)[:300])
                    results["tiktok"] = {"ok": False, "error": str(exc)[:200]}

        return results
