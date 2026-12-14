"""Render viral branded 1080x1350 (4:5) Instagram cards, 2-slide carousels, and 9:16 MP4 Reels."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

CARD_W, CARD_H = 1080, 1350
REEL_W, REEL_H = 1080, 1920

ACCENT_LIME = (221, 248, 79)      # #DDF84F
ACCENT_RED = (255, 46, 84)        # #FF2E54
ACCENT_PINK = (255, 71, 133)      # #FF4785
WHITE = (255, 255, 255)
MUTED_WHITE = (205, 210, 220)
DARK_BG = (11, 13, 19)

CATEGORY_BADGES: dict[str, tuple[str, tuple[int, int, int], tuple[int, int, int]]] = {
    "scandal": ("СКАНДАЛ", ACCENT_RED, WHITE),
    "emergency": ("ТЕРМІНОВО", ACCENT_RED, WHITE),
    "relationships": ("СТОСУНКИ", ACCENT_PINK, WHITE),
    "money": ("ГРОШІ", ACCENT_LIME, DARK_BG),
    "concerts": ("ШОУ-БІЗ", ACCENT_LIME, DARK_BG),
    "releases": ("ПРЕМ'ЄРА", ACCENT_LIME, DARK_BG),
    "social": ("ВІРУСНЕ", ACCENT_LIME, DARK_BG),
    "tv": ("ТЕЛЕШОУ", ACCENT_LIME, DARK_BG),
    "interviews": ("ІНТЕРВ'Ю", ACCENT_LIME, DARK_BG),
    "lifestyle": ("ЗІРКИ", ACCENT_LIME, DARK_BG),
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

# Junk teaser sentences scraped from media sites that frustrate Instagram readers (no clickable link in IG).
_TEASER_SENTENCE_RE = re.compile(
    r"^(читайте|дізнайтеся|дивіться|більше\s+про\s+це|детальніше\s+читайте|про\s+це\s+пише)\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ViralCardSpec:
    headline: str
    body: str
    question: str
    category: str = "other"
    entity_label: str = ""
    brand_label: str = "ЗІРКИ UA"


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


def clean_card_headline(raw: str, max_words: int = 14) -> str:
    """Clean truncated or noisy RSS titles into a crisp, complete cover headline."""
    text = re.sub(r"<[^>]+>", "", raw or "").strip()
    text = re.sub(r"\s+", " ", text)
    # Remove trailing ellipsis or dangling half-clauses after ' – як відреагували...'
    text = re.sub(r"\s*[—–-]\s*(як\s+відреагували.*|що\s+відомо.*|фото|відео)\s*$", "", text, flags=re.IGNORECASE)
    text = text.rstrip(" .…,:;-–—")

    dangling = {
        "що", "як", "та", "і", "й", "або", "але", "про", "на", "у", "в", "з", "із", "зі", "до", "від", "за", "таке",
        "чи", "хто", "де", "коли", "чому", "який", "яка", "яке", "які", "несподіване",
    }
    truncated_verbs = {
        "розкрив", "розкрила", "розповів", "розповіла", "пояснив", "пояснила",
        "зізнався", "зізналася", "заявив", "заявила", "показав", "показала",
    }

    words = text.split()
    was_truncated = False

    if len(words) > max_words:
        # Prefer keeping a complete clause before ':' or ' — ' rather than chopping mid-second-clause.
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
    while len(words) > 4 and words[-1].casefold().strip("«»\"':;,.") in allowed_dangling:
        words.pop()
    cleaned = " ".join(words).strip().rstrip(" ,:;-–—")
    # Balance quotes if truncation cut inside a quote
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
        if len(" ".join(kept)) >= 320:
            break
    result = " ".join(kept).strip()
    if len(result) > 360:
        result = result[:357].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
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


def _draw_progress_bars(overlay: ImageDraw.ImageDraw, active_index: int, total: int = 2) -> None:
    if total < 2:
        return
    margin_x = 64
    gap = 14
    avail_w = CARD_W - margin_x * 2 - gap * (total - 1)
    bar_w = avail_w // total
    y = 36
    for i in range(total):
        x0 = margin_x + i * (bar_w + gap)
        color = (*ACCENT_LIME, 245) if i == active_index else (255, 255, 255, 78)
        overlay.rounded_rectangle((x0, y, x0 + bar_w, y + 7), radius=4, fill=color)


def _draw_brand_chip(overlay: ImageDraw.ImageDraw, label: str, y: int = 66) -> None:
    font = _load_font(23, bold=True)
    bbox = overlay.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 20, 11
    chip_w = tw + pad_x * 2 + 20
    chip_h = th + pad_y * 2 + 4
    x0 = 64
    overlay.rounded_rectangle(
        (x0, y, x0 + chip_w, y + chip_h),
        radius=chip_h // 2,
        fill=(11, 13, 19, 175),
        outline=(255, 255, 255, 55),
        width=1,
    )
    dot_r = 5
    cy = y + chip_h // 2
    overlay.ellipse((x0 + 18 - dot_r, cy - dot_r, x0 + 18 + dot_r, cy + dot_r), fill=(*ACCENT_LIME, 255))
    overlay.text((x0 + 34, y + pad_y - bbox[1] + 2), label, font=font, fill=(*WHITE, 255))


def _has_center_vertical_seam(img: Image.Image) -> bool:
    """Detect 2-person side-by-side split collages common in Ukrainian tabloid thumbnails."""
    w, h = img.size
    if w / max(h, 1) < 1.25:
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


def _compose_cover_backdrop(base: Image.Image, *, total_slides: int) -> Image.Image:
    """Fit portrait/square photos full-bleed, while preserving full width on wide 16:9 & split-collage photos."""
    w, h = base.size
    ratio = w / max(h, 1)
    is_wide_or_split = ratio >= 1.52 or _has_center_vertical_seam(base)

    if not is_wide_or_split:
        fitted = ImageOps.fit(base, (CARD_W, CARD_H), method=Image.LANCZOS, centering=(0.5, 0.24))
        fitted = ImageEnhance.Contrast(fitted).enhance(1.06)
        fitted = ImageEnhance.Color(fitted).enhance(1.05)
        canvas = fitted.convert("RGBA")

        alpha_col = Image.new("L", (1, CARD_H), 0)
        px = alpha_col.load()
        for y in range(CARD_H):
            if y < 190:
                px[0, y] = int(125 * (1 - y / 190) ** 1.4)
            elif y > 500:
                t = (y - 500) / (CARD_H - 500)
                px[0, y] = min(248, int(252 * (t**1.35)))
        grad_mask = alpha_col.resize((CARD_W, CARD_H), Image.BILINEAR)
        dark_layer = Image.new("RGBA", (CARD_W, CARD_H), (*DARK_BG, 255))
        canvas.paste(dark_layer, (0, 0), mask=grad_mask)
        return canvas

    # Wide 16:9 / 2-face split collage: preserve full horizontal width so both faces stay intact.
    ambient = ImageOps.fit(base, (CARD_W, CARD_H), method=Image.LANCZOS, centering=(0.5, 0.35))
    ambient = ambient.filter(ImageFilter.GaussianBlur(radius=36))
    canvas = Image.alpha_composite(
        ambient.convert("RGBA"),
        Image.new("RGBA", (CARD_W, CARD_H), (*DARK_BG, 212)),
    )

    hero_top = 114 if total_slides >= 2 else 98
    hero_h = min(max(round(CARD_W * h / max(w, 1)), 540), 760)
    hero = ImageOps.fit(base, (CARD_W, hero_h), method=Image.LANCZOS, centering=(0.5, 0.22))
    hero = ImageEnhance.Contrast(hero).enhance(1.06)
    hero = ImageEnhance.Color(hero).enhance(1.05)

    # Smooth feather at top (28px) and bottom (170px) so hero blends into the ambient dark card.
    mask_col = Image.new("L", (1, hero_h), 255)
    mpx = mask_col.load()
    top_fade = 28
    bot_fade = 175
    for y in range(hero_h):
        if y < top_fade:
            mpx[0, y] = int(255 * (y / top_fade) ** 0.8)
        elif y > hero_h - bot_fade:
            t = (hero_h - y) / bot_fade
            mpx[0, y] = int(255 * (t**1.15))
    hero_rgba = hero.convert("RGBA")
    hero_rgba.putalpha(mask_col.resize((CARD_W, hero_h), Image.BILINEAR))
    canvas.alpha_composite(hero_rgba, (0, hero_top))

    # Ensure bottom headline region has deep contrast.
    bot_col = Image.new("L", (1, CARD_H), 0)
    bpx = bot_col.load()
    fade_start = hero_top + hero_h - 150
    for y in range(max(fade_start, 0), CARD_H):
        t = (y - fade_start) / max(CARD_H - fade_start, 1)
        bpx[0, y] = min(246, int(250 * (t**1.2)))
    canvas.paste(
        Image.new("RGBA", (CARD_W, CARD_H), (*DARK_BG, 255)),
        (0, 0),
        mask=bot_col.resize((CARD_W, CARD_H), Image.BILINEAR),
    )
    return canvas


def render_cover_card(raw_image: bytes, spec: ViralCardSpec, *, total_slides: int = 2) -> bytes:
    """Render Slide 1: 1080x1350 photo + dark gradient + badge + bold 2-tone headline."""
    base = _prepare_rgb_image(raw_image)
    canvas = _compose_cover_backdrop(base, total_slides=total_slides)

    ui = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ui)

    _draw_progress_bars(draw, active_index=0, total=total_slides)
    _draw_brand_chip(draw, spec.brand_label, y=64 if total_slides >= 2 else 48)

    headline = clean_card_headline(spec.headline)
    max_text_w = CARD_W - 128

    chosen_font = _load_font(58, bold=True)
    lines: list[str] = []
    chosen_size = 58
    for size in (62, 58, 54, 50, 46):
        font = _load_font(size, bold=True)
        wrapped = _wrap_lines(draw, headline, font, max_text_w)
        if len(wrapped) <= 4:
            chosen_font = font
            chosen_size = size
            lines = wrapped
            break
    if not lines:
        chosen_font = _load_font(44, bold=True)
        chosen_size = 44
        lines = _wrap_lines(draw, headline, chosen_font, max_text_w)[:5]

    line_step = int(chosen_size * 1.22)
    footer_space = 135 if total_slides >= 2 else 75
    text_block_h = len(lines) * line_step
    text_top = CARD_H - footer_space - text_block_h - 18

    # Category pill badge (+ optional celebrity tag) right above the headline.
    badge_text, badge_bg, badge_fg = CATEGORY_BADGES.get(spec.category, ("ІНСАЙД", ACCENT_LIME, DARK_BG))
    badge_font = _load_font(24, bold=True)
    bb = draw.textbbox((0, 0), badge_text, font=badge_font)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    bx, by = 64, text_top - bh - 46
    pill_w, pill_h = bw + 38, bh + 22
    draw.rounded_rectangle((bx, by, bx + pill_w, by + pill_h), radius=pill_h // 2, fill=(*badge_bg, 255))
    draw.text((bx + 19, by + 11 - bb[1]), badge_text, font=badge_font, fill=(*badge_fg, 255))

    if spec.entity_label:
        ent_text = spec.entity_label.upper()
        eb = draw.textbbox((0, 0), ent_text, font=badge_font)
        ew = eb[2] - eb[0]
        ex = bx + pill_w + 14
        if ex + ew + 38 < CARD_W - 64:
            draw.rounded_rectangle(
                (ex, by, ex + ew + 36, by + pill_h),
                radius=pill_h // 2,
                fill=(255, 255, 255, 34),
                outline=(255, 255, 255, 70),
                width=1,
            )
            draw.text((ex + 18, by + 11 - eb[1]), ent_text, font=badge_font, fill=(*WHITE, 255))

    # Draw headline lines: crisp white + final punchline highlighted in electric lime.
    highlight_idx = len(lines) - 1 if len(lines) >= 2 else 0
    for idx, line in enumerate(lines):
        y = text_top + idx * line_step
        color = ACCENT_LIME if idx == highlight_idx else WHITE
        draw.text((64, y + 3), line, font=chosen_font, fill=(0, 0, 0, 150))
        draw.text((64, y), line, font=chosen_font, fill=(*color, 255))

    if total_slides >= 2:
        cta_font = _load_font(28, bold=False)
        cta_y = CARD_H - 96
        draw.text((64, cta_y), "Гортай подробиці →", font=cta_font, fill=(*MUTED_WHITE, 235))
        # Circular lime arrow button on bottom right
        btn_r = 33
        cx, cy = CARD_W - 64 - btn_r, cta_y + 14
        draw.ellipse((cx - btn_r, cy - btn_r, cx + btn_r, cy + btn_r), fill=(*ACCENT_LIME, 255))
        # Vector arrow ->
        draw.line((cx - 13, cy, cx + 12, cy), fill=(*DARK_BG, 255), width=4)
        draw.line((cx + 3, cy - 10, cx + 13, cy), fill=(*DARK_BG, 255), width=4)
        draw.line((cx + 3, cy + 10, cx + 13, cy), fill=(*DARK_BG, 255), width=4)

    out_img = Image.alpha_composite(canvas, ui).convert("RGB")
    buf = io.BytesIO()
    out_img.save(buf, "JPEG", quality=91, optimize=True, progressive=True)
    return buf.getvalue()


def render_details_card(raw_image: bytes, spec: ViralCardSpec) -> bytes:
    """Render Slide 2: cohesive blurred dark backdrop + full story facts + polarizing comment question."""
    base = _prepare_rgb_image(raw_image)
    bg = ImageOps.fit(base, (CARD_W, CARD_H), method=Image.LANCZOS, centering=(0.5, 0.3))
    bg = bg.filter(ImageFilter.GaussianBlur(radius=34))

    canvas = bg.convert("RGBA")
    dark_veil = Image.new("RGBA", (CARD_W, CARD_H), (11, 13, 19, 218))
    canvas = Image.alpha_composite(canvas, dark_veil)

    ui = Image.new("RGBA", (CARD_W, CARD_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ui)

    _draw_progress_bars(draw, active_index=1, total=2)
    _draw_brand_chip(draw, f"{spec.brand_label} · ПОДРОБИЦІ", y=64)

    card_x0, card_x1 = 64, CARD_W - 64
    inner_w = card_x1 - card_x0 - 88

    headline = clean_card_headline(spec.headline, max_words=13)
    body_text = clean_card_body(spec.body, headline=headline) or headline
    question_text = (spec.question or "А що ви думаєте про цю історію?").strip()

    title_font = _load_font(38, bold=True)
    body_font = _load_font(34, bold=False)
    q_label_font = _load_font(22, bold=True)
    q_font = _load_font(33, bold=True)
    footer_font = _load_font(23, bold=False)

    title_lines = _wrap_lines(draw, headline, title_font, inner_w)[:3]
    body_lines = _wrap_lines(draw, body_text, body_font, inner_w)[:7]
    q_lines = _wrap_lines(draw, question_text, q_font, inner_w)[:3]

    # Main story glass card
    card_top = 168
    title_h = len(title_lines) * 48
    body_h = len(body_lines) * 48
    card_h = 56 + title_h + 28 + body_h + 56
    draw.rounded_rectangle(
        (card_x0, card_top, card_x1, card_top + card_h),
        radius=32,
        fill=(255, 255, 255, 18),
        outline=(255, 255, 255, 42),
        width=2,
    )
    # Accent vertical bar inside top of card
    draw.rounded_rectangle((card_x0 + 36, card_top + 44, card_x0 + 44, card_top + 44 + title_h - 8), radius=4, fill=(*ACCENT_LIME, 255))

    cy = card_top + 42
    for line in title_lines:
        draw.text((card_x0 + 62, cy), line, font=title_font, fill=(*WHITE, 255))
        cy += 48

    cy += 22
    for line in body_lines:
        draw.text((card_x0 + 44, cy), line, font=body_font, fill=(*MUTED_WHITE, 245))
        cy += 48

    # Debate / Comment-bait box
    q_top = card_top + card_h + 36
    q_box_h = 46 + 34 + len(q_lines) * 44 + 42
    draw.rounded_rectangle(
        (card_x0, q_top, card_x1, q_top + q_box_h),
        radius=28,
        fill=(221, 248, 79, 22),
        outline=(*ACCENT_LIME, 190),
        width=2,
    )
    draw.text((card_x0 + 44, q_top + 32), "ОБГОВОРЕННЯ В КОМЕНТАРЯХ", font=q_label_font, fill=(*ACCENT_LIME, 255))
    qy = q_top + 74
    for line in q_lines:
        draw.text((card_x0 + 44, qy), line, font=q_font, fill=(*WHITE, 255))
        qy += 44

    # Telegram funnel footer at bottom
    footer = "Більше інсайдів першими — у нашому Telegram (посилання в біо)"
    draw.text((64, CARD_H - 86), footer, font=footer_font, fill=(*MUTED_WHITE, 195))

    out_img = Image.alpha_composite(canvas, ui).convert("RGB")
    buf = io.BytesIO()
    out_img.save(buf, "JPEG", quality=91, optimize=True, progressive=True)
    return buf.getvalue()


def render_carousel_slides(raw_image: bytes, spec: ViralCardSpec) -> list[bytes]:
    """Return [slide1_cover_jpeg, slide2_details_jpeg]."""
    return [
        render_cover_card(raw_image, spec, total_slides=2),
        render_details_card(raw_image, spec),
    ]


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
