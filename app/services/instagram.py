"""Mirror Telegram posts to an Instagram professional account (single image + caption).

Flow per post:
  1. download the post's image, convert it to an Instagram-safe JPEG (1080px wide, 4:5..1.91:1);
  2. upload it to the `ig-media` branch of this public repo (raw.githubusercontent.com is the
     public URL Instagram downloads from);
  3. create a media container, wait until Instagram has processed it, publish it.

Never raises into the Telegram flow: every failure is logged and skipped.
"""

from __future__ import annotations

import base64
import html
import io
import re
import time
from datetime import UTC, datetime, timedelta

import requests
import structlog

from app.config import Settings
from app.db import Database
from app.models import NormalizedItem
from app.utils.text import strip_emojis

log = structlog.get_logger()

GRAPH_VERSION = "v21.0"
CAPTION_LIMIT = 2200
MIN_RATIO, MAX_RATIO = 4 / 5, 1.91  # width / height allowed for feed photos
TARGET_WIDTH = 1080


def instagram_caption(telegram_text: str, item: NormalizedItem) -> str:
    """Telegram HTML post -> plain Instagram caption (links are not clickable there)."""
    text = strip_emojis(telegram_text or "")
    blocks: list[str] = []
    for block in text.split("\n\n"):
        lowered = block.casefold()
        if "більше в джерелі" in lowered or "t.me/" in lowered:
            continue  # Telegram footer with links and the channel brand
        plain = html.unescape(re.sub(r"<[^>]+>", "", block)).strip()
        if plain:
            blocks.append(plain)
    hashtags = [b for b in blocks if b.startswith("#")]
    body = [b for b in blocks if not b.startswith("#")]
    if item.source_name:
        body.append(f"Джерело: {item.source_name}")
    caption = "\n\n".join([*body, *hashtags])
    if len(caption) > CAPTION_LIMIT:
        caption = caption[: CAPTION_LIMIT - 1].rstrip() + "…"
    return caption


def to_instagram_jpeg(raw: bytes) -> bytes:
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(raw)) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[-1])
            img = background
        else:
            img = img.convert("RGB")
        w, h = img.size
        ratio = w / h
        if ratio < MIN_RATIO:  # too tall: crop height, keep the top third (faces) in frame
            new_h = int(w / MIN_RATIO)
            top = min(max(0, int((h - new_h) * 0.3)), h - new_h)
            img = img.crop((0, top, w, top + new_h))
        elif ratio > MAX_RATIO:  # too wide: crop sides around the centre
            new_w = int(h * MAX_RATIO)
            left = (w - new_w) // 2
            img = img.crop((left, 0, left + new_w, h))
        w, h = img.size
        if w != TARGET_WIDTH:
            img = img.resize((TARGET_WIDTH, round(h * TARGET_WIDTH / w)), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=88, optimize=True, progressive=True)
        return out.getvalue()


class InstagramMirror:
    def __init__(self, settings: Settings, db: Database, session: requests.Session | None = None):
        self.settings = settings
        self.db = db
        self.http = session or requests.Session()
        self._source_token = settings.instagram_access_token
        self._token_loaded = False

    # ---- gating -------------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        s = self.settings
        return bool(s.instagram_enabled and s.instagram_user_id and s.instagram_access_token and s.github_token and s.github_repository)

    def blocked_reason(self) -> str | None:
        """Why a post right now would be skipped (dry run, pacing, daily cap), or None."""
        return self._skip_reason()

    def _skip_reason(self) -> str | None:
        if self.settings.dry_run:
            return "dry_run"
        last = self.db.last_instagram_post_at()
        if last and datetime.now(UTC) - last < timedelta(minutes=self.settings.instagram_min_interval_minutes):
            return "interval"
        if self.db.instagram_posts_since(datetime.now(UTC) - timedelta(hours=24)) >= self.settings.instagram_daily_cap:
            return "daily_cap"
        return None

    # ---- token -------------------------------------------------------------------------
    def _current_token(self) -> str:
        """Env token, or a newer one this bot refreshed earlier (stored in channel_settings)."""
        stored = self.db.get_channel_settings("instagram_token")
        env_token = self.settings.instagram_access_token
        # A different env token means someone pasted a new one: it wins over the stored copy.
        if stored.get("token") and stored.get("source_token") == env_token:
            return str(stored["token"])
        return env_token

    def _maybe_refresh_token(self) -> None:
        token = self.settings.instagram_access_token
        if not token.startswith("IG"):
            return  # Facebook-login tokens need the app secret to refresh; renew those by hand.
        stored = self.db.get_channel_settings("instagram_token")
        refreshed_at = stored.get("refreshed_at")
        if refreshed_at and stored.get("source_token") == self._source_token:
            age = datetime.now(UTC) - datetime.fromisoformat(refreshed_at)
            if age < timedelta(days=7):
                return
        resp = self.http.get(
            "https://graph.instagram.com/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": token},
            timeout=20,
        )
        data = resp.json() if resp.content else {}
        if resp.status_code == 200 and data.get("access_token"):
            self.db.save_channel_settings(
                {"token": data["access_token"], "source_token": self._source_token, "refreshed_at": datetime.now(UTC).isoformat()},
                key="instagram_token",
            )
            self.settings = self.settings.model_copy(update={"instagram_access_token": data["access_token"]})
            log.info("instagram_token_refreshed")
        else:
            log.warning("instagram_token_refresh_failed", status=resp.status_code)

    def _load_token(self) -> None:
        if not self._token_loaded:
            self.settings = self.settings.model_copy(update={"instagram_access_token": self._current_token()})
            self._token_loaded = True
            self._maybe_refresh_token()

    # ---- public entry points ------------------------------------------------------------
    def check_account(self, every_hours: int = 6) -> str | None:
        """Log which Instagram account the token posts to; also catches a dead token early.

        Runs at most every few hours (and right away after the token changes), publishes nothing.
        """
        if not self.enabled:
            return None
        stored = self.db.get_channel_settings("instagram_check")
        checked_at = stored.get("checked_at")
        if checked_at and stored.get("source_token_tail") == self._source_token[-8:]:
            if datetime.now(UTC) - datetime.fromisoformat(checked_at) < timedelta(hours=every_hours):
                return None
        try:
            self._load_token()
            username = self._call("GET", self.settings.instagram_user_id, fields="username").get("username")
        except Exception as exc:
            log.warning("instagram_account_check_failed", error=str(exc)[:500])
            return None
        self.db.save_channel_settings(
            {"checked_at": datetime.now(UTC).isoformat(), "source_token_tail": self._source_token[-8:], "username": username},
            key="instagram_check",
        )
        log.info("instagram_account", username=username, user_id=self.settings.instagram_user_id)
        return username

    def mirror(self, item_id: int, item: NormalizedItem, telegram_text: str, image_url: str | None) -> str | None:
        if not self.enabled:
            return None
        if not image_url:
            log.info("instagram_skipped", reason="no_image", item_id=item_id)
            return None
        reason = "already_posted" if self.db.instagram_posted(item_id) else self._skip_reason()
        if reason:
            log.info("instagram_skipped", reason=reason, item_id=item_id)
            return None
        try:
            self._load_token()
            jpeg = to_instagram_jpeg(self._download(image_url))
            public_url = self._host_image(item_id, jpeg)
            media_id = self._publish(public_url, instagram_caption(telegram_text, item))
        except Exception as exc:
            log.warning("instagram_failed", item_id=item_id, error=str(exc)[:500])
            return None
        self.db.record_instagram_post(item_id, media_id)
        log.info("instagram_published", item_id=item_id, media_id=media_id)
        return media_id

    # ---- steps --------------------------------------------------------------------------
    def _download(self, url: str) -> bytes:
        resp = self.http.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (compatible; UAStarsBot/1.0)"})
        resp.raise_for_status()
        if len(resp.content) < 2048:
            raise ValueError("image too small or empty")
        return resp.content

    def _host_image(self, item_id: int, jpeg: bytes) -> str:
        repo = self.settings.github_repository
        branch = self.settings.instagram_media_branch
        path = f"{self.settings.app_profile}/{datetime.now(UTC):%Y/%m}/{item_id}-{int(time.time())}.jpg"
        resp = self.http.put(
            f"https://api.github.com/repos/{repo}/contents/{path}",
            headers={
                "Authorization": f"Bearer {self.settings.github_token}",
                "Accept": "application/vnd.github+json",
            },
            json={"message": f"ig media {item_id}", "content": base64.b64encode(jpeg).decode(), "branch": branch},
            timeout=30,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"github upload {resp.status_code}: {resp.text[:200]}")
        return f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"

    def _graph(self) -> str:
        token = self.settings.instagram_access_token
        host = "graph.instagram.com" if token.startswith("IG") else "graph.facebook.com"
        return f"https://{host}/{GRAPH_VERSION}"

    def _call(self, method: str, path: str, **params) -> dict:
        params["access_token"] = self.settings.instagram_access_token
        resp = self.http.request(method, f"{self._graph()}/{path}", data=params if method == "POST" else None,
                                 params=params if method == "GET" else None, timeout=30)
        payload = resp.json() if resp.content else {}
        if resp.status_code >= 400 or "error" in payload:
            message = (payload.get("error") or {}).get("message") or resp.text[:300]
            raise RuntimeError(f"instagram {path} {resp.status_code}: {message}")
        return payload

    def _publish(self, image_url: str, caption: str) -> str:
        user = self.settings.instagram_user_id
        container = self._call("POST", f"{user}/media", image_url=image_url, caption=caption)["id"]
        for _ in range(20):  # processing usually takes a few seconds
            status = self._call("GET", container, fields="status_code").get("status_code")
            if status == "FINISHED":
                break
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"container {status}")
            time.sleep(3)
        else:
            raise RuntimeError("container not ready after 60s")
        return self._call("POST", f"{user}/media_publish", creation_id=container)["id"]
