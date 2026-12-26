"""Render viral branded 1080x1350 (4:5) Instagram cards, multi-photo carousels, and 9:16 MP4 Reels."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

CARD_W, CARD_H = 1080, 1350
REEL_W, REEL_H = 1080, 1920

ACCENT_GOLD = (255, 208, 0)       # #FFD000 — warm Ukrainian flag gold
ACCENT_BLUE = (18, 96, 246)       # #1260F6 — vibrant royal Ukrainian blue
ACCENT_LIME = ACCENT_GOLD         # backwards-compat alias for video_clipper imports
ACCENT_RED = (235, 38, 74)        # #EB264A — urgent scandal crimson
ACCENT_PINK = (242, 68, 132)      # #F24484 — relationships rose
WHITE = (255, 255, 255)
MUTED_WHITE = (210, 220, 238)
DARK_BG = (6, 14, 34)             # #060E22 — deep midnight royal sapphire

CATEGORY_BADGES: dict[str, tuple[str, tuple[int, int, int], tuple[int, int, int]]] = {
    "scandal": ("СКАНДАЛ", ACCENT_RED, WHITE),
    "emergency": ("ТЕРМІНОВО", ACCENT_RED, WHITE),
    "relationships": ("СТОСУНКИ", ACCENT_PINK, WHITE),
    "money": ("ГРОШІ", ACCENT_GOLD, DARK_BG),
    "concerts": ("ШОУ-БІЗ", ACCENT_BLUE, WHITE),
    "releases": ("ПРЕМ'ЄРА", ACCENT_GOLD, DARK_BG),
    "social": ("ЕКСКЛЮЗИВ", ACCENT_GOLD, DARK_BG),
    "tv": ("ТЕЛЕШОУ", ACCENT_BLUE, WHITE),
    "interviews": ("ІНСАЙД", ACCENT_GOLD, DARK_BG),
    "lifestyle": ("ЗІРКИ UA", ACCENT_GOLD, DARK_BG),
}

BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
)

REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
)

_TEASER_SENTENCE_RE = re.compile(
    r"^(читайте|дізнайтеся|дивіться|більше\s+про\s+це|детальніше\s+читайте|про\s+це\s+пише|подробиці\s+читайте)\b",
    re.IGNORECASE,
)

_JUNK_IMG_URL_RE = re.compile(
    r"(?:logo|icon|avatar|sprite|banner|ads?|pixel|tracker|emoji|svg|\.gif\b|1x1|blank|placeholder|telegram|facebook|twitter)",
    re.IGNORECASE,
)

_EMOJI_STRIP_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\uFE0F\u200D"
    "]+",
    flags=re.UNICODE,
)


def _strip_pillow_emojis(text: str) -> str:
    """Remove color emojis that TrueType text fonts (Arial/DejaVu) render as '□' boxes."""
    return re.sub(r"\s+", " ", _EMOJI_STRIP_RE.sub("", text or "")).strip()


@dataclass(slots=True)
class ViralCardSpec:
    headline: str
    body: str
    question: str
    category: str = "other"
    entity_label: str = ""
    brand_label: str = "@zirki_ua"


def _load_font(size: int, *, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = BOLD_FONT_CANDIDATES if bold else REGULAR_FONT_CANDIDATES
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def strip_entity_prefix(headline: str, entity_label: str = "") -> str:
    """Remove redundant 'MONATIK: ...' prefix when an entity pill is already displayed above."""
    text = (headline or "").strip()
    if ":" not in text:
        return text
    prefix, rest = text.split(":", 1)
    rest = rest.strip()
    if len(rest) < 18:
        return text
    # Strip short speaker/entity prefix (1-3 words) when it matches entity_label or is an uppercase stage name
    p_words = prefix.strip().split()
    if 1 <= len(p_words) <= 3:
        if entity_label and (
            prefix.strip().casefold() == entity_label.strip().casefold()
            or entity_label.strip().casefold() in prefix.strip().casefold()
        ):
            return rest
        if len(p_words) == 1 and prefix.strip().isupper() and len(prefix.strip()) >= 2:
            return rest
    return text


def clean_card_headline(raw: str, max_words: int = 14, entity_label: str = "") -> str:
    """Clean truncated or noisy RSS titles into a crisp, complete cover headline."""
    text = re.sub(r"<[^>]+>", "", raw or "").strip()
    text = re.sub(r"\s+", " ", text)
    # Remove raw parser prefixes like "MÉLOVIN у Telegram: ..." or "Тіна Кароль: у Telegram: ..."
    text = re.sub(r"\s*:?\s+у\s+Telegram\s*:\s*", ": ", text, flags=re.IGNORECASE)
    text = strip_entity_prefix(text, entity_label=entity_label)
    text = re.sub(r"\s*[—–-]\s*(як\s+відреагували.*|що\s+відомо.*|фото|відео)\s*$", "", text, flags=re.IGNORECASE)
    text = text.rstrip(" .…,:;-–—")

    dangling = {
        "що", "як", "та", "і", "й", "або", "але", "про", "на", "у", "в", "з", "із", "зі", "до", "від", "за", "таке",
        "чи", "хто", "де", "коли", "чому", "який", "яка", "яке", "які", "несподіване",
        "це", "я", "ми", "ти", "він", "вона", "вони", "їх", "його", "її", "свій", "своя", "своє", "свої",
    }
    truncated_verbs = {
        "розкрив", "розкрила", "розповів", "розповіла", "пояснив", "пояснила",
        "зізнався", "зізналася", "заявив", "заявила", "показав", "показала",
    }

    words = text.split()
    was_truncated = False

    if len(words) > max_words:
        # First prefer ending cleanly on a complete sentence boundary (. ! ?)
        sent_match = re.match(r"^(.+?[.!?])(?:\s+|$)", text)
        if sent_match:
            first_sent = sent_match.group(1).strip().rstrip(" .…,:;-–—")
            sent_words = first_sent.split()
            if 4 <= len(sent_words) <= max_words:
                words = sent_words
            else:
                words = words[:max_words]
                was_truncated = True
        else:
            for sep in (": ", " — ", " – "):
                if sep in text:
                    first_clause = text.split(sep, 1)[0].strip().rstrip(" .…,:;-–—")
                    clause_words = first_clause.split()
                    if 5 <= len(clause_words) <= max_words:
                        words = clause_words
                        break
            else:
                words = words[:max_words]
                was_truncated = True

    allowed_dangling = dangling | (truncated_verbs if was_truncated else set())
    while len(words) > 4 and words[-1].casefold().strip("«»\"':;,.!?") in allowed_dangling:
        words.pop()
    cleaned = " ".join(words).strip().rstrip(" ,:;-–—")
    if cleaned.count("«") > cleaned.count("»"):
        cleaned += "»"
    if cleaned.count('"') % 2 == 1:
        cleaned += '"'
    return cleaned or "Новий поворот у житті української зірки"


def clean_card_body(raw: str, headline: str = "") -> str:
    """Keep factual sentences and drop 'Читайте у матеріалі...' clickbait teasers."""
    text = re.sub(r"<[^>]+>", "", raw or "").strip()
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    kept: list[str] = []
    head_norm = headline.casefold().strip()
    for sent in sentences:
        s = re.sub(r"\s+", " ", sent).strip()
        if not s or len(s) < 12:
            continue
        if _TEASER_SENTENCE_RE.search(s):
            continue
        if head_norm and s.casefold().rstrip(".!?…") == head_norm.rstrip(".!?…"):
            continue
        if s.endswith("..."):
            continue
        kept.append(s)
        if len(" ".join(kept)) >= 300:
            break
    result = " ".join(kept).strip()
    if len(result) > 330:
        result = result[:327].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    return result


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        bbox = draw.textbbox((0, 0), trial, font=font)
        if bbox[2] - bbox[0] <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _prepare_rgb_image(raw: bytes) -> Image.Image:
    with Image.open(io.BytesIO(raw)) as src:
        img = ImageOps.exif_transpose(src)
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (18, 20, 26))
            bg.paste(rgba, mask=rgba.split()[-1])
            return bg
        return img.convert("RGB")


def _image_ahash(img: Image.Image) -> int:
    """8x8 perceptual average hash to avoid repeating identical photos on Slide 1 and Slide 2."""
    tiny = img.convert("L").resize((8, 8), Image.BILINEAR)
    pixels = list(tiny.getdata())
    avg = sum(pixels) / 64.0
    bits = 0
    for px in pixels:
        bits = (bits << 1) | (1 if px >= avg else 0)
    return bits


def _hamming_distance(h1: int, h2: int) -> int:
    return (h1 ^ h2).bit_count()


def fetch_article_extra_images(
    article_url: str,
    primary_raw_image: bytes,
    *,
    session: requests.Session | None = None,
    max_extra: int = 2,
    timeout: int = 10,
) -> list[bytes]:
    """Fetch up to `max_extra` distinct real photos from inside the article body for Slide 2 / Slide 3."""
    if not article_url or not article_url.startswith("http") or "t.me/" in article_url or "instagram.com/" in article_url:
        return []
    http = session or requests.Session()
    try:
        resp = http.get(
            article_url,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; UAStarsBot/1.0)"},
        )
        if resp.status_code >= 400 or not resp.text or "<html" not in resp.text[:600].lower():
            return []
    except Exception:
        return []

    try:
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception:
        return []

    # Remove related-news sidebars, navs, and footers so we only grab photos of THIS story.
    for noisy in soup.select("aside, footer, nav, header, .related, .read-also, .recommendations, .popular"):
        noisy.decompose()

    container = (
        soup.select_one("article, .article__content, .article-body, .post_text, .entry-content, main")
        or soup
    )

    candidate_urls: list[str] = []
    for node in container.select("figure img, picture source, article img, p img, .article__content img, img"):
        raw_candidates: list[str] = []
        srcset = node.get("srcset") or node.get("data-srcset") or ""
        if srcset:
            parts = [p.strip().split()[0] for p in srcset.split(",") if p.strip()]
            if parts:
                raw_candidates.append(parts[-1])  # highest-res entry in srcset
        for attr in ("data-src", "data-original", "data-lazy-src", "src"):
            val = (node.get(attr) or "").strip()
            if val:
                raw_candidates.append(val)

        # Skip explicitly tiny HTML dimensions
        w_attr = str(node.get("width") or "").strip()
        h_attr = str(node.get("height") or "").strip()
        if w_attr.isdigit() and int(w_attr) < 320:
            continue
        if h_attr.isdigit() and int(h_attr) < 220:
            continue

        for raw_u in raw_candidates:
            if raw_u.startswith("data:"):
                continue
            full_u = urljoin(article_url, raw_u)
            if not full_u.startswith("http") or _JUNK_IMG_URL_RE.search(full_u):
                continue
            if full_u not in candidate_urls:
                candidate_urls.append(full_u)

    if not candidate_urls:
        return []

    primary_hash = _image_ahash(_prepare_rgb_image(primary_raw_image))
    seen_hashes = [primary_hash]
    extras: list[bytes] = []

    for img_url in candidate_urls[:10]:
        try:
            r = http.get(img_url, timeout=8, headers={"User-Agent": "Mozilla/5.0 (compatible; UAStarsBot/1.0)"})
            if r.status_code >= 400 or len(r.content) < 10_000:
                continue
            im = _prepare_rgb_image(r.content)
            if im.width < 400 or im.height < 280:
                continue
            h_val = _image_ahash(im)
            if any(_hamming_distance(h_val, prev) <= 6 for prev in seen_hashes):
                continue
            seen_hashes.append(h_val)
            extras.append(r.content)
            if len(extras) >= max_extra:
                break
        except Exception:
            continue
    return extras


def _draw_progress_bars(overlay: ImageDraw.ImageDraw, active_index: int, total: int = 2) -> None:
    if total < 2:
        return
    margin_x = 64
    gap = 14
    avail_w = CARD_W - margin_x * 2 - gap * (total - 1)
    bar_w = avail_w // total
    y = 34
    for i in range(total):
        x0 = margin_x + i * (bar_w + gap)
        color = (*ACCENT_GOLD, 248) if i == active_index else (140, 175, 245, 82)
        overlay.rounded_rectangle((x0, y, x0 + bar_w, y + 7), radius=4, fill=color)


def _draw_ua_flag_icon(overlay: ImageDraw.ImageDraw, x: int, y: int, w: int = 24, h: int = 16) -> None:
    """Crisp vector Ukrainian flag [royal blue / warm gold] so it never depends on emoji fonts."""
    half = h // 2
    overlay.rounded_rectangle((x, y, x + w, y + h), radius=3, fill=(*ACCENT_GOLD, 255))
    overlay.rectangle((x, y, x + w, y + half), fill=(*ACCENT_BLUE, 255))
    overlay.rounded_rectangle((x, y, x + w, y + h), radius=3, outline=(255, 255, 255, 70), width=1)


def _draw_top_atmosphere(overlay: ImageDraw.ImageDraw, width: int) -> None:
    """Subtle royal-blue glow + tiny starry sparkles echoing the Telegram channel avatar."""
    sparkles = (
        (width - 96, 68, 3, (*ACCENT_GOLD, 195)),
        (width - 142, 54, 2, (165, 200, 255, 170)),
        (width - 68, 86, 2, (255, 255, 255, 155)),
        (width - 188, 78, 2, (*ACCENT_GOLD, 145)),
    )
    for sx, sy, sr, col in sparkles:
        overlay.line((sx - sr * 2, sy, sx + sr * 2, sy), fill=col, width=1)
        overlay.line((sx, sy - sr * 2, sx, sy + sr * 2), fill=col, width=1)
        overlay.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=col)


def _draw_brand_chip(
    overlay: ImageDraw.ImageDraw,
    label: str,
    y: int = 58,
    *,
    subtitle: str = "",
    canvas_width: int = CARD_W,
) -> None:
    _draw_top_atmosphere(overlay, canvas_width)
    full_label = f"{label}  |  {subtitle}" if subtitle and "|" not in label and "·" not in label else label
    font = _load_font(21, bold=True)
    bbox = overlay.textbbox((0, 0), full_label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 18, 10
    flag_w, flag_h = 24, 16
    chip_w = tw + pad_x * 2 + flag_w + 14
    chip_h = max(th + pad_y * 2 + 4, 42)
    x0 = 64
    overlay.rounded_rectangle(
        (x0, y, x0 + chip_w, y + chip_h),
        radius=chip_h // 2,
        fill=(8, 22, 54, 212),
        outline=(*ACCENT_GOLD, 130),
        width=1,
    )
    fy = y + (chip_h - flag_h) // 2
    _draw_ua_flag_icon(overlay, x0 + 16, fy, w=flag_w, h=flag_h)
    overlay.text((x0 + 16 + flag_w + 12, y + (chip_h - th) // 2 - bbox[1]), full_label, font=font, fill=(*WHITE, 255))


def _has_center_vertical_seam(img: Image.Image) -> bool:
    """Detect 2-person side-by-side split collages common in Ukrainian tabloid thumbnails."""
    w, h = img.size
    if w / max(h, 1) < 1.2:
        return False
    small_w, small_h = 200, 120
    thumb = img.convert("RGB").resize((small_w, small_h), Image.BILINEAR)
    px = thumb.load()
    y0, y1 = int(small_h * 0.12), int(small_h * 0.88)
    rows = max(y1 - y0, 1)

    def col_diff(x: int) -> float:
        total = 0
        for y in range(y0, y1):
            r1, g1, b1 = px[x - 1, y]
            r2, g2, b2 = px[x, y]
            total += abs(r1 - r2) + abs(g1 - g2) + abs(b1 - b2)
        return total / (rows * 3.0)

    center_jump = max(col_diff(x) for x in range(97, 104))
    neighbor_cols = [*range(72, 92), *range(109, 129)]
    neighbor_avg = sum(col_diff(x) for x in neighbor_cols) / len(neighbor_cols)
    return center_jump >= 22.0 and center_jump >= max(neighbor_avg * 2.1, neighbor_avg + 14.0)


def _extract_split_collage_portrait(base: Image.Image, side: str = "right") -> bytes:
    """Crop a clean individual portrait half from a 2-person [Left | Right] split collage."""
    w, h = base.size
    mid = w // 2
    margin = max(4, w // 120)
    box = (0, 0, max(mid - margin, 10), h) if side == "left" else (min(mid + margin, w - 10), 0, w, h)
    half = base.crop(box)
    buf = io.BytesIO()
    half.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _place_uncropped_top_photo(
    base: Image.Image,
    *,
    hero_top: int,
    max_hero_bottom: int,
) -> tuple[Image.Image, int]:
    """Place ANY photo on a 1080x1350 dark editorial canvas with ZERO horizontal face cropping.

    - Landscape photos (w > h): scaled to full 1080px width (0% horizontal crop!). If proportional height
      exceeds the available slot, scaled down slightly with soft blurred side blend so 100% of image still fits.
    - Portrait/square photos (w <= h): fitted cleanly into the upper photo slot with top-third face centering.
    Returns (rgba_canvas, actual_photo_bottom_y).
    """
    w, h = base.size
    ratio = w / max(h, 1)
    avail_h = max(max_hero_bottom - hero_top, 460)

    # Ambient blurred royal-sapphire dark canvas behind everything (echoing Telegram channel branding).
    ambient = ImageOps.fit(base, (CARD_W, CARD_H), method=Image.LANCZOS, centering=(0.5, 0.3))
    ambient = ambient.filter(ImageFilter.GaussianBlur(radius=38))
    canvas = Image.alpha_composite(
        ambient.convert("RGBA"),
        Image.new("RGBA", (CARD_W, CARD_H), (*DARK_BG, 214)),
    )
    # Subtle royal-blue top header glow (0..135px) matching the blue silk in the Telegram avatar
    top_glow = Image.new("L", (1, CARD_H), 0)
    gpx = top_glow.load()
    for y in range(min(145, CARD_H)):
        gpx[0, y] = int(95 * (1 - y / 145.0) ** 1.3)
    canvas.paste(
        Image.new("RGBA", (CARD_W, CARD_H), (*ACCENT_BLUE, 255)),
        (0, 0),
        mask=top_glow.resize((CARD_W, CARD_H), Image.BILINEAR),
    )

    enhanced = ImageEnhance.Contrast(base).enhance(1.05)
    enhanced = ImageEnhance.Color(enhanced).enhance(1.04)

    if ratio > 1.02:
        # Landscape photo: preserve 100% of left-to-right width (ZERO horizontal crop!).
        prop_h = round(CARD_W * h / max(w, 1))
        if prop_h <= avail_h:
            disp_w, disp_h = CARD_W, prop_h
        else:
            scale = avail_h / prop_h
            disp_w, disp_h = max(round(CARD_W * scale), 600), avail_h
        hero = enhanced.resize((disp_w, disp_h), Image.LANCZOS)
        x_offset = (CARD_W - disp_w) // 2
    else:
        # Portrait or square photo: fill the upper slot cleanly, keeping heads/eyes in upper third.
        disp_w, disp_h = CARD_W, avail_h
        hero = ImageOps.fit(enhanced, (disp_w, disp_h), method=Image.LANCZOS, centering=(0.5, 0.2))
        x_offset = 0

    # Smooth feather at top (20px) and bottom (120px) into the dark editorial canvas.
    mask_col = Image.new("L", (1, disp_h), 255)
    mpx = mask_col.load()
    top_fade = 18
    bot_fade = min(130, disp_h // 3)
    for y in range(disp_h):
        if y < top_fade:
            mpx[0, y] = int(255 * (y / top_fade) ** 0.8)
        elif y > disp_h - bot_fade:
            t = (disp_h - y) / max(bot_fade, 1)
            mpx[0, y] = int(255 * (t**1.1))

    hero_rgba = hero.convert("RGBA")
    hero_rgba.putalpha(mask_col.resize((disp_w, disp_h), Image.BILINEAR))
    canvas.alpha_composite(hero_rgba, (x_offset, hero_top))

    photo_bottom = hero_top + disp_h
    # Deep dark gradient below photo_bottom - 90 so text below is 100% razor-sharp.
    bot_col = Image.new("L", (1, CARD_H), 0)
    bpx = bot_col.load()
    fade_start = max(photo_bottom - 95, 0)
    for y in range(fade_start, CARD_H):
        t = (y - fade_start) / max(CARD_H - fade_start, 1)
        bpx[0, y] = min(248, int(252 * (t**0.9)))
    canvas.paste(
        Image.new("RGBA", (CARD_W, CARD_H), (*DARK_BG, 255)),
        (0, 0),
        mask=bot_col.resize((CARD_W, CARD_H), Image.BILINEAR),
    )
    return canvas, photo_bottom


_GOLD_UNIT_WORDS = {
    "грн", "гривень", "гривні", "гривня", "₴", "zł", "pln", "злотих", "злотий",
    "eur", "євро", "€", "usd", "доларів", "долари", "долар", "$",
    "тис", "млн", "млрд", "%", "відсотків",
    "рік", "роки", "років", "міс", "днів", "міст", "годин", "хвилин", "разів",
}


def _tokenize_headline_highlights(lines: list[str]) -> list[list[tuple[str, bool]]]:
    """Highlight numbers/prices/units and quoted phrases in gold; fallback to last line in gold."""
    if not lines:
        return []
    result: list[list[tuple[str, bool]]] = []
    any_gold = False
    in_quote = False

    for line in lines:
        # Split keeping whitespace tokens so spacing is preserved exactly.
        raw_parts = re.split(r"(\s+)", line)
        line_spans: list[tuple[str, bool]] = []
        prev_was_number = False

        for part in raw_parts:
            if not part:
                continue
            if part.isspace():
                # Keep space gold only if inside a quote or bridging number+unit (handled below).
                line_spans.append((part, in_quote))
                continue

            stripped = part.strip(".,!?:;()[]—–-").casefold()
            core = part.strip(".,!?:;()[]—–-")
            has_digit = any(ch.isdigit() for ch in part)
            starts_quote = core.startswith(("«", '"', "„", "“"))
            ends_quote = core.endswith(("»", '"', "“", "”"))

            if starts_quote:
                in_quote = True

            is_unit_after_num = prev_was_number and stripped in _GOLD_UNIT_WORDS
            is_gold = in_quote or has_digit or is_unit_after_num

            if is_unit_after_num and line_spans and line_spans[-1][0].isspace():
                # Also color the space between number and unit gold for clean grouping.
                line_spans[-1] = (line_spans[-1][0], True)

            if is_gold:
                any_gold = True

            line_spans.append((part, is_gold))
            prev_was_number = has_digit or is_unit_after_num

            if ends_quote and not (starts_quote and len(core) == 1):
                in_quote = False

        # Merge adjacent spans with the same color.
        merged: list[tuple[str, bool]] = []
        for text_seg, gold_flag in line_spans:
            if merged and merged[-1][1] == gold_flag:
                merged[-1] = (merged[-1][0] + text_seg, gold_flag)
            else:
                merged.append((text_seg, gold_flag))
        result.append(merged)

    if not any_gold:
        highlight_idx = len(lines) - 1 if len(lines) >= 2 else 0
        return [[(ln, idx == highlight_idx)] for idx, ln in enumerate(lines)]

    return result


def _draw_highlighted_headline(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    *,
    x: int,
    text_top: int,
    line_step: int,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    shadow_alpha: int = 180,
) -> None:
    """Draw multi-line headline with smart gold accents for numbers, prices, and quotes."""
    tokenized = _tokenize_headline_highlights(lines)
    for idx, spans in enumerate(tokenized):
        y = text_top + idx * line_step
        cursor_x = float(x)
        for seg_text, is_gold in spans:
            color = ACCENT_GOLD if is_gold else WHITE
            draw.text((cursor_x, y + 3), seg_text, font=font, fill=(2, 6, 18, shadow_alpha))
            draw.text((cursor_x, y), seg_text, font=font, fill=(*color, 255))
            try:
                seg_w = float(draw.textlength(seg_text, font=font))
            except Exception:
                bb = draw.textbbox((0, 0), seg_text, font=font)
                seg_w = float(bb[2] - bb[0])
            cursor_x += seg_w


def _save_jpeg(img: Image.Image, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def render_telegram_album_cover(
    raw_image: bytes,
    spec: ViralCardSpec,
    *,
    show_badges: bool = False,
) -> bytes:
    """Render a 1200x800 (3:2) landscape cover for Telegram album Slot 1 so Telegram never crops heads or headline."""
    tw, th = 1200, 800
    base = _prepare_rgb_image(raw_image)
    bw, bh = base.size

    # Always preserve the entire top of the photo (heads/faces!): fit full photo cleanly above the headline.
    probe_img = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe_img)
    headline = clean_card_headline(_strip_pillow_emojis(spec.headline), max_words=13)
    max_text_w = tw - 112

    chosen_font = _load_font(44, bold=True)
    chosen_size = 44
    lines: list[str] = []
    for size in (46, 42, 38, 34):
        font = _load_font(size, bold=True)
        wrapped = _wrap_lines(probe_draw, headline, font, max_text_w)
        if len(wrapped) <= 3:
            chosen_font = font
            chosen_size = size
            lines = wrapped
            break
    if not lines:
        chosen_font = _load_font(32, bold=True)
        chosen_size = 32
        lines = _wrap_lines(probe_draw, headline, chosen_font, max_text_w)[:3]

    line_step = int(chosen_size * 1.2)
    text_block_h = len(lines) * line_step
    text_top = th - 36 - text_block_h

    # Blurred sapphire backdrop + uncropped top-anchored photo so heads are 100% visible!
    bg = ImageOps.fit(base, (tw, th), method=Image.LANCZOS, centering=(0.5, 0.15))
    bg = bg.filter(ImageFilter.GaussianBlur(radius=22))
    bg = ImageEnhance.Brightness(bg).enhance(0.45)
    canvas = bg.convert("RGBA")

    photo_top = 0
    photo_max_h = max(text_top + 48, int(th * 0.72))
    scale = min(tw / max(bw, 1), photo_max_h / max(bh, 1))
    # For wide landscape photos, fill width and top-align so heads never get clipped.
    if (bw / max(bh, 1)) >= 1.25:
        fitted = ImageOps.fit(base, (tw, photo_max_h), method=Image.LANCZOS, centering=(0.5, 0.05))
        canvas.paste(fitted.convert("RGBA"), (0, photo_top))
    else:
        nw = max(1, int(bw * scale))
        nh = max(1, int(bh * scale))
        resized = base.resize((nw, nh), Image.LANCZOS)
        canvas.paste(resized.convert("RGBA"), ((tw - nw) // 2, photo_top))

    # Smooth bottom gradient for crisp headline readability without hiding faces at the top.
    alpha_col = Image.new("L", (1, th), 0)
    px = alpha_col.load()
    grad_start = max(int(text_top - 150), int(th * 0.42))
    for y in range(th):
        if y < 95:
            px[0, y] = int(90 * (1 - y / 95) ** 1.4)
        elif y >= grad_start:
            t = (y - grad_start) / max(th - grad_start, 1)
            px[0, y] = min(252, int(252 * (t**1.15)))
    canvas.paste(
        Image.new("RGBA", (tw, th), (*DARK_BG, 255)),
        (0, 0),
        mask=alpha_col.resize((tw, th), Image.BILINEAR),
    )

    ui = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ui)
    _draw_brand_chip(draw, spec.brand_label, y=24, subtitle="", canvas_width=tw)

    if show_badges:
        badge_text, badge_bg, badge_fg = CATEGORY_BADGES.get(spec.category, ("ІНСАЙД", ACCENT_LIME, DARK_BG))
        badge_font = _load_font(20, bold=True)
        bb = draw.textbbox((0, 0), badge_text, font=badge_font)
        b_w, b_h = bb[2] - bb[0], bb[3] - bb[1]
        bx, by = 56, text_top - b_h - 32
        draw.rounded_rectangle((bx, by, bx + b_w + 30, by + b_h + 16), radius=(b_h + 16) // 2, fill=(*badge_bg, 255))
        draw.text((bx + 15, by + 8 - bb[1]), badge_text, font=badge_font, fill=(*badge_fg, 255))

    _draw_highlighted_headline(
        draw,
        lines,
        x=56,
        text_top=text_top,
        line_step=line_step,
        font=chosen_font,
        shadow_alpha=185,
    )

    return _save_jpeg(Image.alpha_composite(canvas, ui))


def prepare_telegram_album_extra_photo(raw_image: bytes) -> bytes:
    """Frame portrait extra photos into 4:3 (1080x810) with blurred backdrop so Telegram album tiles never cut off heads."""
    base = _prepare_rgb_image(raw_image)
    w, h = base.size
    ratio = w / max(h, 1)
    # Landscape/square photos already display cleanly in Telegram's bottom album tiles.
    if ratio >= 1.1:
        return _save_jpeg(base)
    tw, th = 1080, 810
    bg = ImageOps.fit(base, (tw, th), method=Image.LANCZOS, centering=(0.5, 0.2))
    bg = bg.filter(ImageFilter.GaussianBlur(radius=24))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    scale = min(tw / max(w, 1), th / max(h, 1))
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    resized = base.resize((nw, nh), Image.LANCZOS)
    bg.paste(resized, ((tw - nw) // 2, (th - nh) // 2))
    return _save_jpeg(bg)


def render_cover_card(
    raw_image: bytes,
    spec: ViralCardSpec,
    *,
    total_slides: int = 2,
    show_badges: bool = False,
) -> bytes:
    """Render Slide 1: uncropped top photo (100% faces visible!) + badge + bold 2-tone headline."""
    base = _prepare_rgb_image(raw_image)
    w, h = base.size
    is_true_portrait = (w / max(h, 1)) <= 0.92

    probe_img = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe_img)
    headline = clean_card_headline(_strip_pillow_emojis(spec.headline))
    max_text_w = CARD_W - 128

    chosen_font = _load_font(56, bold=True)
    lines: list[str] = []
    chosen_size = 56
    for size in (58, 54, 50, 46, 42):
        font = _load_font(size, bold=True)
        wrapped = _wrap_lines(probe_draw, headline, font, max_text_w)
        if len(wrapped) <= 4:
            chosen_font = font
            chosen_size = size
            lines = wrapped
            break
    if not lines:
        chosen_font = _load_font(40, bold=True)
        chosen_size = 40
        lines = _wrap_lines(probe_draw, headline, chosen_font, max_text_w)[:5]

    line_step = int(chosen_size * 1.22)
    footer_space = 128 if total_slides >= 2 else 72
    text_block_h = len(lines) * line_step
    text_top = CARD_H - footer_space - text_block_h - 14
    badge_top = text_top - (72 if show_badges else 24)

    if is_true_portrait:
        # True vertical portrait photo (e.g. 4:5 or 9:16): full-bleed looks natural with 0% side face cutoff.
        fitted = ImageOps.fit(base, (CARD_W, CARD_H), method=Image.LANCZOS, centering=(0.5, 0.2))
        fitted = ImageEnhance.Contrast(fitted).enhance(1.05)
        canvas = fitted.convert("RGBA")
        alpha_col = Image.new("L", (1, CARD_H), 0)
        px = alpha_col.load()
        for y in range(CARD_H):
            if y < 170:
                px[0, y] = int(125 * (1 - y / 170) ** 1.4)
            elif y > 520:
                t = (y - 520) / (CARD_H - 520)
                px[0, y] = min(248, int(252 * (t**1.3)))
        canvas.paste(
            Image.new("RGBA", (CARD_W, CARD_H), (*DARK_BG, 255)),
            (0, 0),
            mask=alpha_col.resize((CARD_W, CARD_H), Image.BILINEAR),
        )
    else:
        # Any landscape or square photo: NEVER crop left/right sides! Place complete photo above badges.
        hero_top = 116 if total_slides >= 2 else 98
        canvas, _ = _place_uncropped_top_photo(base, hero_top=hero_top, max_hero_bottom=badge_top + 28)

    ui = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ui)

    _draw_progress_bars(draw, active_index=0, total=total_slides)
    _draw_brand_chip(draw, spec.brand_label, y=60 if total_slides >= 2 else 46, subtitle="")

    if show_badges:
        badge_text, badge_bg, badge_fg = CATEGORY_BADGES.get(spec.category, ("ІНСАЙД", ACCENT_LIME, DARK_BG))
        badge_font = _load_font(23, bold=True)
        bb = draw.textbbox((0, 0), badge_text, font=badge_font)
        bw, bh = bb[2] - bb[0], bb[3] - bb[1]
        bx, by = 64, text_top - bh - 44
        pill_w, pill_h = bw + 36, bh + 20
        draw.rounded_rectangle((bx, by, bx + pill_w, by + pill_h), radius=pill_h // 2, fill=(*badge_bg, 255))
        draw.text((bx + 18, by + 10 - bb[1]), badge_text, font=badge_font, fill=(*badge_fg, 255))
        if spec.entity_label:
            ent_text = spec.entity_label.upper()
            eb = draw.textbbox((0, 0), ent_text, font=badge_font)
            ew = eb[2] - eb[0]
            ex = bx + pill_w + 14
            if ex + ew + 38 < CARD_W - 64:
                draw.rounded_rectangle(
                    (ex, by, ex + ew + 34, by + pill_h),
                    radius=pill_h // 2,
                    fill=(14, 62, 168, 185),
                    outline=(*ACCENT_GOLD, 150),
                    width=1,
                )
                draw.text((ex + 17, by + 10 - eb[1]), ent_text, font=badge_font, fill=(*WHITE, 255))

    _draw_highlighted_headline(
        draw,
        lines,
        x=64,
        text_top=text_top,
        line_step=line_step,
        font=chosen_font,
        shadow_alpha=175,
    )

    if total_slides >= 2:
        cta_font = _load_font(27, bold=False)
        cta_y = CARD_H - 92
        draw.text((64, cta_y), "Гортай фото та деталі →", font=cta_font, fill=(*MUTED_WHITE, 238))
        btn_r = 32
        cx, cy = CARD_W - 64 - btn_r, cta_y + 14
        draw.ellipse((cx - btn_r - 3, cy - btn_r - 3, cx + btn_r + 3, cy + btn_r + 3), fill=(*ACCENT_BLUE, 180))
        draw.ellipse((cx - btn_r, cy - btn_r, cx + btn_r, cy + btn_r), fill=(*ACCENT_GOLD, 255))
        draw.line((cx - 12, cy, cx + 11, cy), fill=(*DARK_BG, 255), width=4)
        draw.line((cx + 3, cy - 9, cx + 12, cy), fill=(*DARK_BG, 255), width=4)
        draw.line((cx + 3, cy + 9, cx + 12, cy), fill=(*DARK_BG, 255), width=4)

    out_img = Image.alpha_composite(canvas, ui).convert("RGB")
    buf = io.BytesIO()
    out_img.save(buf, "JPEG", quality=91, optimize=True, progressive=True)
    return buf.getvalue()


def render_details_card(
    raw_image: bytes,
    spec: ViralCardSpec,
    *,
    slide_index: int = 1,
    total_slides: int = 2,
    show_question: bool = True,
) -> bytes:
    """Render Slide 2+ WITH A REAL SHARP PHOTO on top + concise story text & debate question below."""
    base = _prepare_rgb_image(raw_image)

    probe_img = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe_img)
    inner_w = CARD_W - 128

    headline = clean_card_headline(_strip_pillow_emojis(spec.headline), max_words=13, entity_label=spec.entity_label)
    body_text = _strip_pillow_emojis(clean_card_body(spec.body, headline=headline) or headline)
    question_text = _strip_pillow_emojis(spec.question or "А що ви думаєте про цю історію?")

    body_font = _load_font(34, bold=False)
    q_label_font = _load_font(21, bold=True)
    q_font = _load_font(31, bold=True)
    footer_font = _load_font(22, bold=False)

    body_lines = _wrap_lines(probe_draw, body_text, body_font, inner_w - 26)[:5]
    q_lines = _wrap_lines(probe_draw, question_text, q_font, inner_w)[:2] if (show_question and question_text) else []

    body_block_h = len(body_lines) * 46
    q_block_h = (len(q_lines) * 42 + 64) if q_lines else 0
    footer_h = 74
    total_text_h = body_block_h + q_block_h + footer_h + 24

    text_start_y = CARD_H - total_text_h
    hero_top = 116
    # Give the real photo on Slide 2 maximum upper canvas space (at least 540..760px tall!)
    canvas, _ = _place_uncropped_top_photo(base, hero_top=hero_top, max_hero_bottom=text_start_y + 10)

    ui = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ui)

    _draw_progress_bars(draw, active_index=slide_index, total=total_slides)
    sub = "ПОДРОБИЦІ & ЕКСКЛЮЗИВ" if slide_index == 1 else "ФОТО & ДЕТАЛІ"
    _draw_brand_chip(draw, spec.brand_label, y=58, subtitle=sub)

    # Dual Ukrainian Blue + Gold vertical accent bar next to the story paragraph
    bar_h = max(body_block_h - 8, 36)
    bar_mid = text_start_y + 4 + bar_h // 2
    draw.rounded_rectangle((64, text_start_y + 4, 73, text_start_y + 4 + bar_h), radius=4, fill=(*ACCENT_GOLD, 255))
    draw.rounded_rectangle((64, text_start_y + 4, 73, bar_mid), radius=4, fill=(*ACCENT_BLUE, 255))

    cy = text_start_y
    for line in body_lines:
        draw.text((92, cy), line, font=body_font, fill=(*WHITE, 248))
        cy += 46

    if q_lines:
        cy += 22
        draw.text((64, cy), "ОБГОВОРЕННЯ В КОМЕНТАРЯХ:", font=q_label_font, fill=(*ACCENT_GOLD, 245))
        cy += 32
        for line in q_lines:
            draw.text((64, cy), line, font=q_font, fill=(*WHITE, 255))
            cy += 42

    footer = "Більше ексклюзивів — у Telegram «Зірки UA | Україна» (лінк у профілі)"
    draw.text((64, CARD_H - 60), footer, font=footer_font, fill=(*MUTED_WHITE, 195))

    out_img = Image.alpha_composite(canvas, ui).convert("RGB")
    buf = io.BytesIO()
    out_img.save(buf, "JPEG", quality=91, optimize=True, progressive=True)
    return buf.getvalue()


def render_carousel_slides(
    raw_image: bytes,
    spec: ViralCardSpec,
    *,
    extra_images: list[bytes] | None = None,
    show_badges: bool = False,
) -> list[bytes]:
    """Build a 2- or 3-slide carousel where EVERY slide shows a real, sharp celebrity photo."""
    secondary_photos = list(extra_images or [])

    # If the article didn't supply a 2nd photo, check if Slide 1 is a 2-person [Left | Right] split collage:
    # extract a sharp individual portrait half so Slide 2 shows a distinct close-up portrait without any seam!
    if not secondary_photos:
        base = _prepare_rgb_image(raw_image)
        if _has_center_vertical_seam(base):
            secondary_photos.append(_extract_split_collage_portrait(base, side="right"))
        else:
            secondary_photos.append(raw_image)

    secondary_photos = secondary_photos[:2]
    total_slides = 1 + len(secondary_photos)

    slides = [render_cover_card(raw_image, spec, total_slides=total_slides, show_badges=show_badges)]

    if len(secondary_photos) == 1:
        slides.append(
            render_details_card(
                secondary_photos[0],
                spec,
                slide_index=1,
                total_slides=total_slides,
                show_question=True,
            )
        )
    else:
        # 3-photo story: split body across Slide 2 and Slide 3 so every slide has a fresh photo + bite-sized text!
        sentences = [
            s.strip()
            for s in re.split(r"(?<=[.!?…])\s+", clean_card_body(spec.body, headline=spec.headline) or spec.body)
            if s.strip()
        ]
        mid = max(1, len(sentences) // 2)
        part1 = " ".join(sentences[:mid]) or spec.body
        part2 = " ".join(sentences[mid:]) if len(sentences) >= 2 else ""

        spec_s2 = ViralCardSpec(
            headline=spec.headline,
            body=part1,
            question="",
            category=spec.category,
            entity_label=spec.entity_label,
            brand_label=spec.brand_label,
        )
        spec_s3 = ViralCardSpec(
            headline=spec.headline,
            body=part2,
            question=spec.question,
            category=spec.category,
            entity_label=spec.entity_label,
            brand_label=spec.brand_label,
        )
        slides.append(render_details_card(secondary_photos[0], spec_s2, slide_index=1, total_slides=3, show_question=False))
        slides.append(render_details_card(secondary_photos[1], spec_s3, slide_index=2, total_slides=3, show_question=True))

    return slides


def render_reel_mp4(raw_image: bytes, spec: ViralCardSpec, duration_sec: int = 7) -> bytes | None:
    """Render a 7-second 1080x1920 H.264 MP4 Reel with subtle zoom if ffmpeg is available."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None

    cover_bytes = render_cover_card(raw_image, spec, total_slides=1)
    base = _prepare_rgb_image(raw_image)
    reel_bg = ImageOps.fit(base, (REEL_W, REEL_H), method=Image.LANCZOS, centering=(0.5, 0.3))
    reel_bg = reel_bg.filter(ImageFilter.GaussianBlur(radius=40))
    veil = Image.new("RGBA", (REEL_W, REEL_H), (11, 13, 19, 190))
    frame = Image.alpha_composite(reel_bg.convert("RGBA"), veil).convert("RGB")

    with Image.open(io.BytesIO(cover_bytes)) as card:
        y_offset = (REEL_H - CARD_H) // 2
        frame.paste(card, (0, y_offset))

    with tempfile.TemporaryDirectory() as tmp:
        img_path = Path(tmp) / "frame.jpg"
        mp4_path = Path(tmp) / "reel.mp4"
        frame.save(img_path, "JPEG", quality=92)

        fps = 25
        frames = duration_sec * fps
        vf = (
            f"scale=1166:2074,"
            f"zoompan=z='min(zoom+0.0007,1.08)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={frames}:s={REEL_W}x{REEL_H}:fps={fps}"
        )
        cmd = [
            ffmpeg,
            "-y",
            "-loop",
            "1",
            "-i",
            str(img_path),
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-t",
            str(duration_sec),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(mp4_path),
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, check=False)
        if res.returncode == 0 and mp4_path.exists() and mp4_path.stat().st_size > 10_000:
            return mp4_path.read_bytes()
    return None
