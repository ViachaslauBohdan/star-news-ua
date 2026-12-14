"""Transcribe celebrity videos/video-notes with Whisper and clip 7-12s branded 9:16 Reels via ffmpeg."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import structlog
from PIL import Image, ImageDraw

from app.services.instagram_cards import (
    ACCENT_LIME,
    CATEGORY_BADGES,
    DARK_BG,
    MUTED_WHITE,
    REEL_H,
    REEL_W,
    WHITE,
    ViralCardSpec,
    _load_font,
    _wrap_lines,
    clean_card_headline,
)

log = structlog.get_logger()

MAX_VIDEO_DOWNLOAD_BYTES = 25 * 1024 * 1024  # 25 MB safety cap for CI runners


@dataclass(slots=True)
class TranscriptClip:
    full_text: str
    quote: str
    start_sec: float
    duration_sec: float


def download_video_bounded(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: int = 25,
    max_bytes: int = MAX_VIDEO_DOWNLOAD_BYTES,
) -> bytes | None:
    if not url or not url.startswith("http"):
        return None
    http = session or requests.Session()
    try:
        with http.get(
            url,
            stream=True,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; UAStarsBot/1.0)"},
        ) as resp:
            resp.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    log.info("video_download_too_large", url=url[:120], bytes=total)
                    return None
                chunks.append(chunk)
            raw = b"".join(chunks)
            return raw if len(raw) >= 4096 else None
    except Exception as exc:
        log.warning("video_download_failed", url=url[:120], error=str(exc)[:200])
        return None


def _probe_duration_sec(video_path: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 12.0
    try:
        res = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return max(float((res.stdout or "0").strip() or 0.0), 0.0)
    except Exception:
        return 12.0


def _has_audio_stream(video_path: Path) -> bool:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return False
    try:
        res = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return bool((res.stdout or "").strip())
    except Exception:
        return False


def transcribe_and_pick_window(
    video_bytes: bytes,
    *,
    api_key: str,
    base_url: str = "",
    chat_model: str = "gpt-4o-mini",
    min_clip_sec: float = 7.0,
    max_clip_sec: float = 12.0,
) -> TranscriptClip | None:
    """Extract light MP3 track, run Whisper verbose_json, and pick the sharpest 7-12s quote window."""
    if not api_key or not video_bytes:
        return None
    ffmpeg = shutil.which("ffmpeg")
    try:
        from openai import OpenAI

        kwargs: dict[str, Any] = {"api_key": api_key}
        if (base_url or "").strip():
            kwargs["base_url"] = base_url.strip()
        client = OpenAI(**kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            vid_path = Path(tmp) / "input.mp4"
            vid_path.write_bytes(video_bytes)
            upload_path = vid_path

            if ffmpeg:
                mp3_path = Path(tmp) / "audio.mp3"
                res = subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-i",
                        str(vid_path),
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-b:a",
                        "32k",
                        "-t",
                        "120",
                        str(mp3_path),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=25,
                    check=False,
                )
                if res.returncode == 0 and mp3_path.exists() and mp3_path.stat().st_size > 1024:
                    upload_path = mp3_path

            with upload_path.open("rb") as audio_fh:
                tr = client.audio.transcriptions.create(
                    model="whisper-1",
                    file=audio_fh,
                    response_format="verbose_json",
                )

            full_text = re.sub(r"\s+", " ", str(getattr(tr, "text", "") or "")).strip()
            raw_segments = getattr(tr, "segments", None) or []
            segments: list[dict[str, Any]] = []
            for seg in raw_segments:
                s_start = float(seg.get("start", 0.0) if isinstance(seg, dict) else getattr(seg, "start", 0.0))
                s_end = float(seg.get("end", s_start + 4.0) if isinstance(seg, dict) else getattr(seg, "end", s_start + 4.0))
                s_text = str(seg.get("text", "") if isinstance(seg, dict) else getattr(seg, "text", "")).strip()
                if s_text:
                    segments.append({"start": round(s_start, 2), "end": round(s_end, 2), "text": s_text})

            if not full_text:
                return None

            start_sec = 0.0
            duration_sec = 9.0
            quote = full_text[:130]

            if segments:
                start_sec = float(segments[0]["start"])
                end_sec = min(start_sec + max_clip_sec, float(segments[-1]["end"]))
                duration_sec = max(min_clip_sec, min(max_clip_sec, end_sec - start_sec))
                quote = " ".join(s["text"] for s in segments[:2]).strip()[:130]

                if len(segments) >= 2:
                    try:
                        pick_resp = client.chat.completions.create(
                            model=chat_model or "gpt-4o-mini",
                            temperature=0.2,
                            response_format={"type": "json_object"},
                            messages=[
                                {
                                    "role": "system",
                                    "content": (
                                        "Обери найгостріший 7–12 секундний фрагмент із транскрипту відео української зірки. "
                                        "Поверни JSON: {\"start_sec\": число, \"duration_sec\": число від 7 до 12, "
                                        "\"quote_uk\": \"коротка точна цитата українською до 115 символів\"}."
                                    ),
                                },
                                {"role": "user", "content": json.dumps(segments[:25], ensure_ascii=False)},
                            ],
                        )
                        picked = json.loads(pick_resp.choices[0].message.content or "{}")
                        p_start = max(0.0, float(picked.get("start_sec", start_sec)))
                        p_dur = max(min_clip_sec, min(max_clip_sec, float(picked.get("duration_sec", duration_sec))))
                        p_quote = str(picked.get("quote_uk") or quote).strip()
                        start_sec, duration_sec, quote = p_start, p_dur, p_quote[:125]
                    except Exception:
                        pass

            return TranscriptClip(
                full_text=full_text,
                quote=quote,
                start_sec=start_sec,
                duration_sec=duration_sec,
            )
    except Exception as exc:
        log.warning("whisper_transcription_failed", error=str(exc)[:240])
        return None


def transcribe_short_video_url(
    video_url: str,
    *,
    api_key: str,
    base_url: str = "",
    session: requests.Session | None = None,
) -> TranscriptClip | None:
    if not api_key or not video_url:
        return None
    raw = download_video_bounded(video_url, session=session)
    if not raw:
        return None
    return transcribe_and_pick_window(raw, api_key=api_key, base_url=base_url)


def _render_reel_overlay_png(spec: ViralCardSpec, quote: str = "") -> bytes:
    """Build a 1080x1920 transparent RGBA PNG overlay with ЗІРКИ UA header, headline, and quote box."""
    overlay = Image.new("RGBA", (REEL_W, REEL_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Top + bottom dark gradients so text reads cleanly over any video
    alpha_col = Image.new("L", (1, REEL_H), 0)
    px = alpha_col.load()
    for y in range(REEL_H):
        if y < 230:
            px[0, y] = int(195 * (1 - y / 230) ** 1.15)
        elif y > 1180:
            t = (y - 1180) / (REEL_H - 1180)
            px[0, y] = min(244, int(248 * (t**1.2)))
    overlay.paste(
        Image.new("RGBA", (REEL_W, REEL_H), (*DARK_BG, 255)),
        (0, 0),
        mask=alpha_col.resize((REEL_W, REEL_H), Image.BILINEAR),
    )

    ui = Image.new("RGBA", (REEL_W, REEL_H), (0, 0, 0, 0))
    udraw = ImageDraw.Draw(ui)

    # Top brand pill
    brand_font = _load_font(25, bold=True)
    brand_label = f"{spec.brand_label} · ВІДЕО"
    bb = udraw.textbbox((0, 0), brand_label, font=brand_font)
    chip_w = (bb[2] - bb[0]) + 64
    chip_h = (bb[3] - bb[1]) + 26
    x0, y0 = 64, 96
    udraw.rounded_rectangle(
        (x0, y0, x0 + chip_w, y0 + chip_h),
        radius=chip_h // 2,
        fill=(11, 13, 19, 190),
        outline=(255, 255, 255, 65),
        width=1,
    )
    cy = y0 + chip_h // 2
    udraw.ellipse((x0 + 20 - 5, cy - 5, x0 + 20 + 5, cy + 5), fill=(*ACCENT_LIME, 255))
    udraw.text((x0 + 36, y0 + 13 - bb[1]), brand_label, font=brand_font, fill=(*WHITE, 255))

    # Bottom headline + optional spoken quote subtitle
    max_w = REEL_W - 128
    headline = clean_card_headline(spec.headline, max_words=13)
    head_font = _load_font(50, bold=True)
    head_lines = _wrap_lines(udraw, headline, head_font, max_w)[:4]

    quote_clean = re.sub(r"\s+", " ", (quote or "").strip()).strip("«»\"'")
    quote_font = _load_font(32, bold=False)
    quote_lines = _wrap_lines(udraw, f"«{quote_clean}»", quote_font, max_w - 48)[:3] if quote_clean else []

    bottom_cursor = REEL_H - 185
    if quote_lines:
        q_box_h = len(quote_lines) * 42 + 36
        q_top = bottom_cursor - q_box_h
        udraw.rounded_rectangle(
            (64, q_top, REEL_W - 64, q_top + q_box_h),
            radius=22,
            fill=(255, 255, 255, 24),
            outline=(*ACCENT_LIME, 190),
            width=2,
        )
        qy = q_top + 18
        for ql in quote_lines:
            udraw.text((88, qy), ql, font=quote_font, fill=(*MUTED_WHITE, 248))
            qy += 42
        bottom_cursor = q_top - 28

    line_step = 62
    text_top = bottom_cursor - len(head_lines) * line_step
    badge_text, badge_bg, badge_fg = CATEGORY_BADGES.get(spec.category, ("ІНСАЙД", ACCENT_LIME, DARK_BG))
    badge_font = _load_font(24, bold=True)
    bbb = udraw.textbbox((0, 0), badge_text, font=badge_font)
    bw, bh = bbb[2] - bbb[0], bbb[3] - bbb[1]
    by = text_top - bh - 44
    pill_w, pill_h = bw + 38, bh + 22
    udraw.rounded_rectangle((64, by, 64 + pill_w, by + pill_h), radius=pill_h // 2, fill=(*badge_bg, 255))
    udraw.text((64 + 19, by + 11 - bbb[1]), badge_text, font=badge_font, fill=(*badge_fg, 255))

    if spec.entity_label:
        ent = spec.entity_label.upper()
        eb = udraw.textbbox((0, 0), ent, font=badge_font)
        ew = eb[2] - eb[0]
        ex = 64 + pill_w + 14
        if ex + ew + 38 < REEL_W - 64:
            udraw.rounded_rectangle(
                (ex, by, ex + ew + 36, by + pill_h),
                radius=pill_h // 2,
                fill=(255, 255, 255, 38),
                outline=(255, 255, 255, 75),
                width=1,
            )
            udraw.text((ex + 18, by + 11 - eb[1]), ent, font=badge_font, fill=(*WHITE, 255))

    hi_idx = len(head_lines) - 1 if len(head_lines) >= 2 else 0
    for idx, line in enumerate(head_lines):
        y = text_top + idx * line_step
        color = ACCENT_LIME if idx == hi_idx else WHITE
        udraw.text((64, y + 3), line, font=head_font, fill=(0, 0, 0, 165))
        udraw.text((64, y), line, font=head_font, fill=(*color, 255))

    out = Image.alpha_composite(overlay, ui)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def render_clipped_star_reel_mp4(
    video_bytes: bytes,
    spec: ViralCardSpec,
    *,
    api_key: str = "",
    base_url: str = "",
    chat_model: str = "gpt-4o-mini",
) -> bytes | None:
    """Cut a 7-12s highlight from a star's video/video-note and composite branded 9:16 editorial overlay."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not video_bytes:
        return None

    clip_info = transcribe_and_pick_window(
        video_bytes, api_key=api_key, base_url=base_url, chat_model=chat_model
    ) if api_key else None

    with tempfile.TemporaryDirectory() as tmp:
        in_path = Path(tmp) / "source.mp4"
        overlay_path = Path(tmp) / "overlay.png"
        out_path = Path(tmp) / "reel.mp4"
        in_path.write_bytes(video_bytes)

        total_dur = _probe_duration_sec(in_path)
        if clip_info:
            start_sec = min(clip_info.start_sec, max(0.0, total_dur - 5.0)) if total_dur > 5 else 0.0
            duration_sec = clip_info.duration_sec
            quote = clip_info.quote
        else:
            start_sec = 0.8 if total_dur > 11.0 else 0.0
            duration_sec = min(max(total_dur - start_sec, 5.0), 10.0) if total_dur > 0 else 9.0
            quote = ""

        overlay_path.write_bytes(_render_reel_overlay_png(spec, quote=quote))
        has_audio = _has_audio_stream(in_path)

        # Blurred 1080x1920 background + sharp foreground video fitted inside 1080x1320 + RGBA PNG overlay
        filter_complex = (
            f"[0:v]scale={REEL_W}:{REEL_H}:force_original_aspect_ratio=increase,"
            f"crop={REEL_W}:{REEL_H},boxblur=24:4,eq=brightness=-0.28[bg];"
            f"[0:v]scale={REEL_W}:1240:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2-90[stage];"
            f"[stage][1:v]overlay=0:0,format=yuv420p[vout]"
        )

        cmd = [
            ffmpeg,
            "-y",
            "-ss",
            f"{start_sec:.2f}",
            "-t",
            f"{duration_sec:.2f}",
            "-i",
            str(in_path),
            "-i",
            str(overlay_path),
        ]
        if not has_audio:
            cmd.extend(["-f", "lavfi", "-t", f"{duration_sec:.2f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])

        cmd.extend(["-filter_complex", filter_complex, "-map", "[vout]"])
        if has_audio:
            cmd.extend(["-map", "0:a:0?"])
        else:
            cmd.extend(["-map", "2:a:0"])

        cmd.extend(
            [
                "-t",
                f"{duration_sec:.2f}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-shortest",
                "-movflags",
                "+faststart",
                str(out_path),
            ]
        )

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=55, check=False)
        if res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 15_000:
            return out_path.read_bytes()
    return None
