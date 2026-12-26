"""Mirror high-virality Telegram posts to an Instagram professional account.

Supports three viral formats (configured via `INSTAGRAM_FORMAT`):
  - `carousel` (default): 2-slide branded 1080x1350 (4:5) editorial carousel
    (Slide 1: full-bleed photo + category badge + 2-tone hook headline;
     Slide 2: blurred backdrop + full story facts + comment-bait question);
  - `reels`: 7-second 1080x1920 H.264 zoom Reel (falls back to `carousel` if ffmpeg unavailable);
  - `card`: single branded 1080x1350 cover card;
  - `raw`: legacy unbranded photo.

Never raises into the Telegram flow: every failure is logged and skipped.
"""

from __future__ import annotations

import base64
import html
import io
import json
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import requests
import structlog

from app.config import Settings
from app.constants import DEFAULT_TRACKED_ENTITIES
from app.db import Database
from app.models import NormalizedItem
from app.services.ig_analytics import load_performance_context
from app.services.instagram_cards import (
    ViralCardSpec,
    clean_card_body,
    clean_card_headline,
    fetch_article_extra_images,
    render_carousel_slides,
    render_cover_card,
    render_reel_mp4,
)
from app.services.relevance import is_russian_article
from app.services.short_video_mirror import ShortVideoMirror
from app.services.video_clipper import download_video_bounded, render_clipped_star_reel_mp4
from app.utils.dates import KYIV_TZ
from app.utils.text import strip_emojis

log = structlog.get_logger()

GRAPH_VERSION = "v21.0"
CAPTION_LIMIT = 2200
# Instagram finds posts by hashtags (Telegram has no feed): broad Ukrainian showbiz tags after the post's own.
DISCOVERY_HASHTAGS = ["#зіркиua", "#українськізірки", "#шоубізнес", "#новинишоубізнесу", "#плітки"]
TELEGRAM_CTA = "⚡ Не підписався — дізнаєшся про головні скандали й інсайди останнім. Підписуйся на @zirkiua та наш Telegram @uastarsnews (лінк у шапці) 👆"


def telegram_funnel_cta(item: NormalizedItem) -> str:
    """Category-specific Instagram FOMO follow + Telegram conversion CTA."""
    if item.category == "concerts" or "source_kind=ticket" in (item.raw_body or ""):
        return "🎟 Квитки розлітаються за години — не пропусти свій! Підписуйся на @zirkiua, а всі ціни й прямі посилання на квитки вже в Telegram @uastarsnews 👆"
    if extract_item_video_url(item) or (item.source_name or "").endswith(("Telegram", "Discovery", "Social")):
        return "🔥 Поки інші тільки пишуть новину, наші підписники вже бачили повне відео. Підписуйся на @zirkiua та Telegram @uastarsnews (лінк у шапці) 👆"
    return TELEGRAM_CTA
MIN_RATIO, MAX_RATIO = 4 / 5, 1.91  # width / height allowed for feed photos
TARGET_WIDTH = 1080

P1_ENTITIES: set[str] = {
    e["name"] for e in DEFAULT_TRACKED_ENTITIES if e.get("priority") == "P1"
}

ENTITY_UK_LABELS: dict[str, str] = {
    e["name"]: next(
        (a for a in [e["name"], *e.get("aliases", [])] if not a.endswith("*") and re.search(r"[А-Яа-яІіЇїЄєҐґ]", a)),
        e["name"],
    )
    for e in DEFAULT_TRACKED_ENTITIES
}

# Official public Instagram handles of top Ukrainian stars (without '@') for photo user_tags & mentions.
STAR_INSTAGRAM_HANDLES: dict[str, str] = {
    "Jerry Heil": "thejerryheil",
    "alyona alyona": "alyona.alyona.official",
    "DOROFEEVA": "nadyadorofeeva",
    "Tina Karol": "tina_karol",
    "Anna Trincher": "annatrincher_official",
    "KOLA": "kola__official",
    "Olya Polyakova": "polyakovamusic",
    "Zlata Ognevich": "zlata.ognevich",
    "MAMARIKA": "mamarika_official",
    "YAKTAK": "yaktak_official",
    "Artem Pivovarov": "pivovarovmusic",
    "MÉLOVIN": "melovin_official",
    "Klavdia Petrivna": "klavdia_petrivna",
    "MONATIK": "monatik_official",
    "Max Barskih": "max_barskih",
    "NK": "kamenskux",
    "The Hardkiss": "the_hardkiss",
    "KAZKA": "kazka.band",
    "Alina Grosu": "alina_grosu",
    "Lesia Nikitiuk": "lesia_nikituk",
    "Natalka Denysenko": "natalkadenisenko",
    "Taras Tsymbaliuk": "taras.tsymbaliuk",
    "Hryhorii Reshetnik": "grisha_reshetnik",
    "Jamala": "jamalajaaa",
    "Masha Efrosinina": "mashaefrosinina",
    "LOBODA": "lobodaofficial",
    "Olia Tsybulska": "cybulskaya",
    "Nataliia Mohylevska": "nataliya_mogilevskaya",
    "Volodymyr Ostapchuk": "vova_ostapchuk",
    "Kateryna Osadcha": "kosadcha",
    "Yurii Horbunov": "gorbunovyuriy",
    "Volodymyr Dantes": "vladimirdantes",
    "Slava Diomin": "slavademin_official",
    "Hector Jimenez-Bravo": "hectorjimenezbravo",
    "Ksenia Mishyna": "misha.k.ua",
    "Dasha Astafieva": "da_astafieva",
    "Khrystyna Soloviy": "soloviyka",
    "Міша Лебіга": "misha_lebiga",
    "Олексій Дурнєв": "aleksey_durnev",
    "Ніколас Карма": "nicolas_karma_official",
    "Даша Кацуріна": "dasha_katsurina",
    "Раміна Есхакзай": "raminalalala",
    "Олександр Усик": "usykaa",
    "Еліна Світоліна": "elisvitolina",
    "Ярослава Магучіх": "rosya_dp",
}

_NUMBERS_OR_MONEY_RE = re.compile(r"\b\d+\s*(тис|млн|грн|\$|дол|євро|кг|рік|років|місяц)", re.IGNORECASE)
_QUOTE_RE = re.compile(r"[«\"„].{4,80}[»\"”]")


def extract_item_video_url(item: NormalizedItem) -> str | None:
    raw_value = f"{item.raw_body or ''}\n{item.raw_snippet or ''}"
    marker = "video_url="
    if marker not in raw_value:
        return None
    candidate = raw_value.split(marker, 1)[1].split("\n", 1)[0].split()[0].strip()
    return candidate if candidate.startswith("http") else None


def extract_item_extra_image_urls(item: NormalizedItem) -> list[str]:
    raw_value = f"{item.raw_body or ''}\n{item.raw_snippet or ''}"
    urls: list[str] = []
    for line in raw_value.splitlines():
        stripped = line.strip()
        if stripped.startswith("extra_image_url="):
            u = stripped.split("=", 1)[1].split()[0].strip()
            if u.startswith("http") and u not in urls:
                urls.append(u)
    return urls[:2]


def instagram_virality_score(item: NormalizedItem) -> int:
    """Estimate 0..100 cold-feed virality potential on Instagram."""
    if is_russian_article(item.title, item.raw_snippet):
        return 0
    if "source_kind=ticket" in (item.raw_body or ""):
        return 15  # Ticket price tables are useful in Telegram, but low-reach in IG Explore.

    base_by_category = {
        "emergency": 76,
        "scandal": 74,
        "relationships": 66,
        "money": 66,
        "social": 58,
        "tv": 56,
        "interviews": 52,
        "lifestyle": 50,
        "releases": 46,
        "concerts": 45,
        "charity": 46,
    }
    score = base_by_category.get(item.category, 44)
    entities = item.matched_entities or ([item.primary_entity] if item.primary_entity else [])
    if any(e in P1_ENTITIES for e in entities):
        score += 14
    if len(entities) >= 2:
        score += 8
    text = f"{item.title or ''} {item.raw_snippet or ''}"
    if _QUOTE_RE.search(item.title or ""):
        score += 7
    if _NUMBERS_OR_MONEY_RE.search(text):
        score += 6
    if extract_item_video_url(item):
        score += 10
    if (item.source_name or "").endswith(("Telegram", "Discovery", "Social")):
        score += 6
    if item.relevance_score >= 85:
        score += 5
    return min(score, 100)


def matched_star_handles(item: NormalizedItem) -> list[str]:
    handles: list[str] = []
    for ent in item.matched_entities or ([item.primary_entity] if item.primary_entity else []):
        handle = STAR_INSTAGRAM_HANDLES.get(ent or "")
        if handle and handle not in handles:
            handles.append(handle)
    return handles[:3]


def instagram_caption(telegram_text: str, item: NormalizedItem) -> str:
    """Telegram HTML post -> plain Instagram caption (links are not clickable there)."""
    text = strip_emojis(telegram_text or "")
    blocks: list[str] = []
    for block in text.split("\n\n"):
        lowered = block.casefold()
        if "більше в джерелі" in lowered or "t.me/" in lowered or lowered.startswith("джерело:"):
            continue  # Telegram footer with links and the channel brand
        plain = html.unescape(re.sub(r"<[^>]+>", "", block)).strip()
        if plain:
            blocks.append(plain)
    hashtags = [b for b in blocks if b.startswith("#")]
    body = [b for b in blocks if not b.startswith("#")]
    body.append(telegram_funnel_cta(item))
    own = " ".join(hashtags).split()
    tags = own + [t for t in DISCOVERY_HASHTAGS if t not in own]
    caption = "\n\n".join([*body, " ".join(tags)] if tags else body)
    if len(caption) > CAPTION_LIMIT:
        caption = caption[: CAPTION_LIMIT - 1].rstrip() + "…"
    return caption


def _extract_spec_from_telegram(telegram_text: str, item: NormalizedItem) -> ViralCardSpec:
    plain_blocks: list[str] = []
    question = ""
    for raw_block in (telegram_text or "").split("\n\n"):
        lowered = raw_block.casefold()
        if "більше в джерелі" in lowered or "t.me/" in lowered or lowered.startswith("джерело:"):
            continue
        clean = html.unescape(re.sub(r"<[^>]+>", "", strip_emojis(raw_block))).strip()
        if not clean or clean.startswith("#"):
            continue
        if clean.endswith("?") and len(clean) < 140:
            question = clean
        else:
            plain_blocks.append(clean)

    headline = clean_card_headline(plain_blocks[0] if plain_blocks else item.title)
    raw_body = " ".join(plain_blocks[1:]) if len(plain_blocks) > 1 else (item.raw_snippet or "")
    body = clean_card_body(raw_body, headline=headline) or clean_card_body(item.raw_snippet or "", headline=headline)
    if not question:
        question = _contextual_debate_question(item)

    main_ent = item.matched_entities[0] if item.matched_entities else (item.primary_entity or "")
    entity_label = ENTITY_UK_LABELS.get(main_ent, main_ent)
    return ViralCardSpec(
        headline=headline,
        body=body or headline,
        question=question,
        category=item.category or "other",
        entity_label=entity_label,
    )


def _contextual_debate_question(item: NormalizedItem) -> str:
    by_cat = {
        "scandal": "На чиєму ви боці в цій ситуації? Пишіть у коментарях 👇",
        "relationships": "Вірите в щирість цієї історії чи це піар? 👇",
        "money": "Як вам такі суми — виправдано чи занадто? 👇",
        "concerts": "Пішли б на такий виступ наживо? 👇",
        "releases": "Вже оцінили новинку — хіт чи прохідний трек? 👇",
    }
    return by_cat.get(item.category, "А що ви думаєте про це? Поділіться в коментарях 👇")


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
        self.short_video_mirror = ShortVideoMirror(settings, db, session=self.http)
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
        kyiv_midnight_utc = (
            datetime.now(KYIV_TZ).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        )
        if self.db.instagram_posts_since(kyiv_midnight_utc) >= self.settings.instagram_daily_cap:
            return "daily_cap"
        return None

    def _editorial_skip_reason(self, item: NormalizedItem) -> str | None:
        min_score = self.settings.instagram_min_virality_score
        if min_score > 0 and instagram_virality_score(item) < min_score:
            return "low_virality"
        cooldown_h = self.settings.instagram_entity_cooldown_hours
        main_ent = item.matched_entities[0] if item.matched_entities else (item.primary_entity or "")
        if cooldown_h > 0 and main_ent and item.category != "emergency":
            cutoff = datetime.now(UTC) - timedelta(hours=cooldown_h)
            for row in self.db.recent_instagram_items(limit=40):
                if row.get("primary_entity") != main_ent:
                    continue
                ts_raw = row.get("ig_published_at")
                if not ts_raw:
                    continue
                try:
                    dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                    dt = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
                    if dt >= cutoff:
                        return f"entity_cooldown:{main_ent}"
                except Exception:
                    continue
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

    # ---- viral AI packaging -------------------------------------------------------------
    def _build_viral_copy(self, item: NormalizedItem, telegram_text: str) -> tuple[ViralCardSpec, str]:
        brand_label = (self.settings.cover_brand_label or "@zirki_ua").strip()
        fallback_spec = _extract_spec_from_telegram(telegram_text, item)
        fallback_spec.brand_label = brand_label
        handles = matched_star_handles(item)
        mention_line = " ".join(f"@{h}" for h in handles)

        llm_api_key, llm_base_url, llm_model = self.settings.resolve_llm_config()
        if not (self.settings.instagram_ai_copy and llm_api_key):
            base_caption = instagram_caption(telegram_text, item)
            if mention_line and mention_line not in base_caption:
                parts = base_caption.split("\n\n")
                parts.insert(max(len(parts) - 2, 1), f"Зірка у пості: {mention_line}")
                base_caption = "\n\n".join(parts)[:CAPTION_LIMIT]
            return fallback_spec, base_caption

        try:
            from openai import OpenAI

            kwargs: dict[str, Any] = {"api_key": llm_api_key}
            if llm_base_url:
                kwargs["base_url"] = llm_base_url
            client = OpenAI(**kwargs)
            stars_str = ", ".join(ENTITY_UK_LABELS.get(e, e) for e in (item.matched_entities or [])) or fallback_spec.entity_label
            perf_ctx = load_performance_context(self.db)
            perf_hint = str(perf_ctx.get("prompt_context") or "").strip()
            user_content = (
                f"Зірки: {stars_str}\n"
                f"Категорія: {item.category}\n"
                f"Заголовок джерела: {item.title}\n"
                f"Факти: {(item.raw_snippet or '')[:900]}\n"
                f"Чернетка поста: {strip_emojis(telegram_text)[:700]}"
            )
            if perf_hint:
                user_content += f"\nАналітика попередніх постів (що найкраще заходить аудиторії): {perf_hint}"
            resp = client.chat.completions.create(
                model=llm_model or "gpt-4o-mini",
                temperature=0.6,
                response_format={"type": "json_object"},
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Ти шеф-редактор вірусного українського Instagram-медіа про шоу-бізнес «Зірки UA». "
                            "Пиши ТІЛЬКИ сучасною живою українською мовою без вигаданих фактів і без кліше «Читайте на сайті». "
                            "Якщо в джерелі є конкретні суми/ціни (квитки, образи, гонорари, збори), дати або яскрава пряма цитата — обов'язково винеси їх на перший план. "
                            "Поверни JSON з ключами:\n"
                            "- cover_headline: чіткий, правдивий і читабельний заголовок для обкладинки (5–9 слів, ім'я зірки + головний факт/цифра, БЕЗ перекручування фактів і БЕЗ обірваних речень);\n"
                            "- slide2_body: 2–3 короткі конкретні речення з головними фактами/цитатою без води (до 280 символів);\n"
                            "- question: гостре бінарне запитання з вибором двох позицій на 1 речення, щоб люди сперечалися в коментарях;\n"
                            "- caption_hook: перший рядок опису поста з 1 доречним емодзі (до 105 символів, чіпляє до кнопки «ще»)."
                        ),
                    },
                    {
                        "role": "user",
                        "content": user_content,
                    },
                ],
            )
            payload = json.loads(resp.choices[0].message.content or "{}")
            headline = clean_card_headline(str(payload.get("cover_headline") or fallback_spec.headline), max_words=11)
            body = clean_card_body(str(payload.get("slide2_body") or fallback_spec.body), headline=headline) or fallback_spec.body
            question = str(payload.get("question") or fallback_spec.question).strip()
            hook = str(payload.get("caption_hook") or headline).strip()

            spec = ViralCardSpec(
                headline=headline,
                body=body,
                question=question,
                category=item.category or "other",
                entity_label=fallback_spec.entity_label,
                brand_label=brand_label,
            )

            own_tags = [
                b for b in re.findall(r"#[\wіїєґІЇЄҐʼ']+", telegram_text or "")
            ]
            tags = own_tags + [t for t in DISCOVERY_HASHTAGS if t not in own_tags]
            caption_blocks = [hook, body, f"💬 {question}"]
            if mention_line:
                caption_blocks.append(f"Зірки: {mention_line}")
            caption_blocks.append(telegram_funnel_cta(item))
            caption_blocks.append(" ".join(tags))
            caption = "\n\n".join(b for b in caption_blocks if b.strip())[:CAPTION_LIMIT]
            return spec, caption
        except Exception as exc:
            log.warning("instagram_ai_copy_failed_using_fallback", error=str(exc)[:250])
            return fallback_spec, instagram_caption(telegram_text, item)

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
            account = self._call(
                "GET", self.settings.instagram_user_id, fields="username,followers_count,media_count"
            )
            username = account.get("username")
        except Exception as exc:
            log.warning("instagram_account_check_failed", error=str(exc)[:500])
            return None
        self.db.save_channel_settings(
            {
                "checked_at": datetime.now(UTC).isoformat(),
                "source_token_tail": self._source_token[-8:],
                "username": username,
                "followers": account.get("followers_count"),
                "media": account.get("media_count"),
            },
            key="instagram_check",
        )
        log.info(
            "instagram_account",
            username=username,
            user_id=self.settings.instagram_user_id,
            followers=account.get("followers_count"),
            media=account.get("media_count"),
        )
        return username

    def mirror(self, item_id: int, item: NormalizedItem, telegram_text: str, image_url: str | None) -> str | None:
        if not self.enabled:
            return None
        video_url_src = extract_item_video_url(item)
        if not image_url and not video_url_src:
            log.info("instagram_skipped", reason="no_image", item_id=item_id)
            return None
        reason = (
            "already_posted"
            if self.db.instagram_posted(item_id)
            else (self._skip_reason() or self._editorial_skip_reason(item))
        )
        if reason:
            log.info("instagram_skipped", reason=reason, item_id=item_id)
            return None
        try:
            self._load_token()
            raw_image = self._download(image_url) if image_url else None
            fmt = (self.settings.instagram_format or "carousel").strip().lower()
            v_score = instagram_virality_score(item)
            boost_entities = set(load_performance_context(self.db).get("boost_entities") or [])
            if boost_entities and boost_entities.intersection(item.matched_entities or []):
                v_score = min(v_score + 10, 100)
            if fmt == "auto":
                effective_fmt = "reels" if (video_url_src or v_score >= 80) else "carousel"
            elif fmt == "card_reels":
                effective_fmt = "reels" if (video_url_src or v_score >= 76) else "card"
            else:
                effective_fmt = fmt
            handles = matched_star_handles(item)

            rendered_mp4: bytes | None = None
            hosted_video_url = ""
            mirror_caption = ""
            mirror_headline = item.title
            mirror_spec: ViralCardSpec | None = None

            if effective_fmt == "raw":
                if not raw_image:
                    return None
                jpeg = to_instagram_jpeg(raw_image)
                public_url = self._host_media(item_id, jpeg, suffix="jpg")
                mirror_caption = instagram_caption(telegram_text, item)
                media_id = self._publish_single(public_url, mirror_caption, handles=handles)
                used_fmt = "raw"
            else:
                spec, caption = self._build_viral_copy(item, telegram_text)
                mirror_spec = spec
                mirror_caption = caption
                mirror_headline = spec.headline
                media_id = ""
                used_fmt = effective_fmt
                if effective_fmt == "reels":
                    try:
                        mp4: bytes | None = None
                        if video_url_src:
                            vid_bytes = download_video_bounded(video_url_src, session=self.http)
                            if vid_bytes:
                                mp4 = render_clipped_star_reel_mp4(
                                    vid_bytes,
                                    spec,
                                    api_key=self.settings.openai_api_key,
                                    base_url=self.settings.openai_base_url,
                                    chat_model=self.settings.openai_model,
                                )
                                used_fmt = "clipped_reel"
                        if not mp4 and raw_image:
                            mp4 = render_reel_mp4(raw_image, spec)
                            used_fmt = "reels"
                        if mp4:
                            rendered_mp4 = mp4
                            hosted_video_url = self._host_media(item_id, mp4, suffix="mp4")
                            media_id = self._publish_reel(hosted_video_url, caption)
                    except Exception as reel_exc:
                        log.warning("instagram_reel_fallback_to_carousel", item_id=item_id, error=str(reel_exc)[:250])
                        media_id = ""
                if not media_id and effective_fmt in {"card", "card_reels"} and raw_image:
                    card_jpeg = render_cover_card(
                        raw_image,
                        spec,
                        total_slides=1,
                        show_badges=self.settings.cover_show_badges,
                    )
                    public_url = self._host_media(item_id, card_jpeg, suffix="jpg")
                    media_id = self._publish_single(public_url, caption, handles=handles)
                    used_fmt = "card"
                elif not media_id and fmt == "card_reels" and raw_image:
                    # Reel fallback in card_reels mode stays a single clean cover card (no multi-slide carousel).
                    card_jpeg = render_cover_card(
                        raw_image,
                        spec,
                        total_slides=1,
                        show_badges=self.settings.cover_show_badges,
                    )
                    public_url = self._host_media(item_id, card_jpeg, suffix="jpg")
                    media_id = self._publish_single(public_url, caption, handles=handles)
                    used_fmt = "card"
                if not media_id:
                    if not raw_image:
                        return None
                    extra_photos: list[bytes] = []
                    for extra_u in extract_item_extra_image_urls(item):
                        try:
                            extra_photos.append(self._download(extra_u))
                        except Exception:
                            continue
                    if not extra_photos:
                        extra_photos = fetch_article_extra_images(
                            item.url,
                            raw_image,
                            session=self.http,
                            max_extra=2,
                        )
                    slides = render_carousel_slides(
                        raw_image,
                        spec,
                        extra_images=extra_photos,
                        show_badges=self.settings.cover_show_badges,
                    )
                    urls = [
                        self._host_media(item_id, slide_bytes, suffix=f"s{idx}.jpg")
                        for idx, slide_bytes in enumerate(slides, start=1)
                    ]
                    media_id = self._publish_carousel(urls, caption, handles=handles)
                    used_fmt = "carousel"
        except Exception as exc:
            log.warning("instagram_failed", item_id=item_id, error=str(exc)[:500])
            return None
        self.db.record_instagram_post(item_id, media_id)
        log.info(
            "instagram_published",
            item_id=item_id,
            media_id=media_id,
            format=used_fmt,
            virality=v_score,
        )
        if self.short_video_mirror.any_enabled:
            try:
                if not rendered_mp4 and raw_image and mirror_spec is not None and (video_url_src or v_score >= 76):
                    rendered_mp4 = render_reel_mp4(raw_image, mirror_spec)
                    hosted_video_url = self._host_media(item_id, rendered_mp4, suffix="mp4")
                if rendered_mp4 and hosted_video_url:
                    self.short_video_mirror.mirror(
                        item_id=item_id,
                        item=item,
                        mp4_bytes=rendered_mp4,
                        hosted_video_url=hosted_video_url,
                        caption=mirror_caption,
                        headline=mirror_headline,
                    )
            except Exception as sv_exc:
                log.warning("short_video_mirror_error", item_id=item_id, error=str(sv_exc)[:300])
        return media_id

    # ---- steps --------------------------------------------------------------------------
    def _download(self, url: str) -> bytes:
        resp = self.http.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (compatible; UAStarsBot/1.0)"})
        resp.raise_for_status()
        if len(resp.content) < 2048:
            raise ValueError("image too small or empty")
        return resp.content

    def _host_media(self, item_id: int, content: bytes, *, suffix: str = "jpg") -> str:
        repo = self.settings.github_repository
        branch = self.settings.instagram_media_branch
        path = f"{self.settings.app_profile}/{datetime.now(UTC):%Y/%m}/{item_id}-{int(time.time())}-{suffix}"
        resp = self.http.put(
            f"https://api.github.com/repos/{repo}/contents/{path}",
            headers={
                "Authorization": f"Bearer {self.settings.github_token}",
                "Accept": "application/vnd.github+json",
            },
            json={"message": f"ig media {item_id}", "content": base64.b64encode(content).decode(), "branch": branch},
            timeout=45,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"github upload {resp.status_code}: {resp.text[:200]}")
        return f"https://raw.githubusercontent.com/{repo}/{branch}/{path}"

    def _host_image(self, item_id: int, jpeg: bytes) -> str:
        return self._host_media(item_id, jpeg, suffix="jpg")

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

    def _wait_container(self, container_id: str, attempts: int = 24, sleep_sec: int = 3) -> None:
        for _ in range(attempts):
            status = self._call("GET", container_id, fields="status_code").get("status_code")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise RuntimeError(f"container {status}")
            time.sleep(sleep_sec)
        raise RuntimeError("container not ready in time")

    @staticmethod
    def _build_user_tags_json(handles: list[str] | None) -> str | None:
        if not handles:
            return None
        positions = ((0.5, 0.35), (0.35, 0.35), (0.65, 0.35))
        tags = [
            {"username": h, "x": positions[idx][0], "y": positions[idx][1]}
            for idx, h in enumerate(handles[:3])
        ]
        return json.dumps(tags)

    def _create_photo_container(self, image_url: str, *, caption: str | None = None, carousel_item: bool = False, handles: list[str] | None = None) -> str:
        user = self.settings.instagram_user_id
        params: dict[str, Any] = {"image_url": image_url}
        if carousel_item:
            params["is_carousel_item"] = "true"
        if caption is not None:
            params["caption"] = caption
        user_tags = self._build_user_tags_json(handles)
        if user_tags:
            try:
                return self._call("POST", f"{user}/media", **params, user_tags=user_tags)["id"]
            except Exception as exc:
                log.info("instagram_user_tags_fallback", handles=handles, error=str(exc)[:180])
        return self._call("POST", f"{user}/media", **params)["id"]

    def _publish_single(self, image_url: str, caption: str, *, handles: list[str] | None = None) -> str:
        user = self.settings.instagram_user_id
        container = self._create_photo_container(image_url, caption=caption, carousel_item=False, handles=handles)
        self._wait_container(container)
        return self._call("POST", f"{user}/media_publish", creation_id=container)["id"]

    def _publish(self, image_url: str, caption: str) -> str:
        return self._publish_single(image_url, caption)

    def _publish_carousel(self, image_urls: list[str], caption: str, *, handles: list[str] | None = None) -> str:
        user = self.settings.instagram_user_id
        children: list[str] = []
        for idx, url in enumerate(image_urls):
            slide_handles = handles if idx == 0 else None
            cid = self._create_photo_container(url, carousel_item=True, handles=slide_handles)
            self._wait_container(cid)
            children.append(cid)
        carousel_id = self._call(
            "POST",
            f"{user}/media",
            media_type="CAROUSEL",
            children=",".join(children),
            caption=caption,
        )["id"]
        self._wait_container(carousel_id)
        return self._call("POST", f"{user}/media_publish", creation_id=carousel_id)["id"]

    def _publish_reel(self, video_url: str, caption: str) -> str:
        user = self.settings.instagram_user_id
        reel_id = self._call(
            "POST",
            f"{user}/media",
            media_type="REELS",
            video_url=video_url,
            caption=caption,
            share_to_feed="true",
        )["id"]
        self._wait_container(reel_id, attempts=30, sleep_sec=4)
        return self._call("POST", f"{user}/media_publish", creation_id=reel_id)["id"]
