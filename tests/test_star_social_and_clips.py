from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image

from app.config import Settings
from app.constants import DEFAULT_TRACKED_ENTITIES
from app.db import Database
from app.models import ItemStatus, TrackedEntity
from app.services.extractor import Extractor
from app.services.instagram import InstagramMirror, STAR_INSTAGRAM_HANDLES, extract_item_video_url
from app.services.instagram_cards import ViralCardSpec
from app.services.relevance import RelevanceEngine
from app.services.rewrite import RewriteService
from app.services.video_clipper import TranscriptClip, _render_reel_overlay_png
from app.sources.base import SourceConfig
from app.sources.instagram_discovery import InstagramBusinessDiscoverySource, select_round_robin_handles
from app.sources.telegram_public import TelegramPublicSource


def _tracked_entities() -> list[TrackedEntity]:
    return [
        TrackedEntity(
            name=e["name"],
            aliases=list(e["aliases"]),
            category=e.get("category", "other"),
            priority=e.get("priority", "P2"),
        )
        for e in DEFAULT_TRACKED_ENTITIES
    ]


def test_round_robin_batches_cover_all_45_stars() -> None:
    seen: set[str] = set()
    for slot in range(7):
        batch = select_round_robin_handles(STAR_INSTAGRAM_HANDLES, batch_size=8, slot_seconds=300, now_ts=slot * 300)
        assert len(batch) == 8
        seen.update(ent for ent, _ in batch)
    assert seen == set(STAR_INSTAGRAM_HANDLES.keys())


def test_instagram_business_discovery_parses_reels_and_transcribes_short_caption(monkeypatch) -> None:
    from app.sources import instagram_discovery as disc_mod

    monkeypatch.setattr(
        disc_mod,
        "transcribe_short_video_url",
        lambda url, **kw: TranscriptClip(
            full_text="Я вперше кажу правду про сварку за лаштунками концерту",
            quote="Я вперше кажу правду про сварку за лаштунками",
            start_sec=1.5,
            duration_sec=8.5,
        ),
    )

    src = InstagramBusinessDiscoverySource(
        SourceConfig(name="Instagram Stars Discovery", base_url="https://www.instagram.com/", type="instagram_business_discovery"),
        ig_user_id="1784140000",
        access_token="EAAvalid_fb_graph_token",
        handles_by_entity={"DOROFEEVA": "nadyadorofeeva"},
        batch_size=5,
        openai_api_key="sk-test",
    )

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+0000")

    class FakeResp:
        status_code = 200
        content = b"{}"

        @staticmethod
        def json():
            return {
                "business_discovery": {
                    "username": "nadyadorofeeva",
                    "media": {
                        "data": [
                            {
                                "id": "9001",
                                "caption": "💔",
                                "media_type": "VIDEO",
                                "media_product_type": "REELS",
                                "media_url": "https://scontent.cdninstagram.com/reel9001.mp4",
                                "thumbnail_url": "https://scontent.cdninstagram.com/reel9001.jpg",
                                "timestamp": now_iso,
                                "permalink": "https://www.instagram.com/reel/ABC9001/",
                            }
                        ]
                    },
                }
            }

    src.session.get = lambda *a, **kw: FakeResp()
    items = src.fetch_items()
    assert len(items) == 1
    raw = items[0]
    assert "Надя Дорофєєва в Instagram" in raw.title
    assert "сварку за лаштунками" in raw.snippet
    assert raw.metadata["video_url"] == "https://scontent.cdninstagram.com/reel9001.mp4"
    assert raw.metadata["image_url"] == "https://scontent.cdninstagram.com/reel9001.jpg"

    rel = RelevanceEngine(_tracked_entities(), content_scope="stars").analyze(raw)
    assert rel.is_relevant and rel.main_entity == "DOROFEEVA"


def test_star_telegram_round_video_note_is_transcribed_attributed_and_clean_of_markers(tmp_path: Path, monkeypatch) -> None:
    from app.sources import telegram_public as tg_mod

    db = Database(tmp_path / "stars.db")
    db.migrate()
    db.seed_defaults("stars", enable_telegram_public_sources=True)
    enabled_names = {row["name"] for row in db.get_enabled_sources()}
    assert {"Muzvar Telegram", "DOROFEEVA Telegram", "Tina Karol Telegram", "Jerry Heil Telegram"} <= enabled_names

    monkeypatch.setattr(
        tg_mod,
        "transcribe_short_video_url",
        lambda url, **kw: TranscriptClip(
            full_text="Друзі, ми переносимо виступ через серйозний конфлікт з організаторами",
            quote="Ми переносимо виступ через конфлікт з організаторами",
            start_sec=0.5,
            duration_sec=9.0,
        ),
    )

    source = TelegramPublicSource(
        SourceConfig(name="DOROFEEVA Telegram", base_url="https://t.me/s/thisisdorofeeva", type="telegram_public"),
        openai_api_key="sk-test",
    )
    now_iso = datetime.now(UTC).isoformat()
    html = f"""
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message_roundvideo_player">
        <i class="tgme_widget_message_roundvideo_thumb" style="background-image:url('https://cdn4.telesco.pe/file/thumb.jpg')"></i>
        <video src="https://cdn4.telesco.pe/file/round_note.mp4"></video>
      </div>
      <a class="tgme_widget_message_date" href="https://t.me/thisisdorofeeva/777">
        <time datetime="{now_iso}"></time>
      </a>
    </div>
    """
    source.soup = lambda: source.soup_from_html(html)
    items = source.fetch_items()
    assert len(items) == 1
    raw = items[0]
    assert raw.title.startswith("Надя Дорофєєва у відеозверненні:")
    assert raw.metadata["video_url"] == "https://cdn4.telesco.pe/file/round_note.mp4"

    rel = RelevanceEngine(_tracked_entities(), content_scope="stars").analyze(raw)
    assert rel.is_relevant and rel.main_entity == "DOROFEEVA"

    norm = Extractor().normalize(raw, source_id=1, relevance=rel)
    assert extract_item_video_url(norm) == "https://cdn4.telesco.pe/file/round_note.mp4"
    rendered_tg = RewriteService(content_scope="stars").rewrite(norm).text
    assert "video_url=" not in rendered_tg


def test_video_item_clips_into_branded_reel_in_auto_mode(tmp_path: Path, monkeypatch) -> None:
    from app.services import instagram as ig_mod

    overlay_png = _render_reel_overlay_png(
        ViralCardSpec(
            headline="Надя Дорофєєва про конфлікт з організаторами туру",
            body="Співачка записала термінове відеозвернення.",
            question="Підтримуєте рішення артистки?",
            category="scandal",
            entity_label="Надя Дорофєєва",
        ),
        quote="Ми переносимо виступ через серйозний конфлікт з організаторами",
    )
    im = Image.open(io.BytesIO(overlay_png))
    assert im.size == (1080, 1920) and im.mode == "RGBA"

    db = Database(tmp_path / "ig.db")
    db.migrate()

    monkeypatch.setattr(ig_mod, "download_video_bounded", lambda url, **kw: b"FAKE_MP4_SOURCE" * 600)
    monkeypatch.setattr(ig_mod, "render_clipped_star_reel_mp4", lambda raw, spec, **kw: b"CLIPPED_REEL_MP4" * 1500)

    class ReelSession:
        def __init__(self):
            self.uploads = []

        def get(self, url, **kw):
            raise AssertionError("Should not need image download when pure video_url is clipped")

        def put(self, url, **kw):
            self.uploads.append(url)

            class R:
                status_code = 201
                text = ""

            return R()

        def request(self, method, url, **kw):
            class R:
                status_code = 200
                content = b"{}"
                text = "{}"

                @staticmethod
                def json():
                    if url.endswith("/media"):
                        return {"id": "REEL_C1"}
                    if url.endswith("/REEL_C1"):
                        return {"status_code": "FINISHED"}
                    return {"id": "REEL_M1"}

            return R()

    from app.models import NormalizedItem

    video_only_item = NormalizedItem(
        source_name="DOROFEEVA Telegram",
        title="Надя Дорофєєва у відеозверненні: переносимо виступ через конфлікт",
        url="https://t.me/thisisdorofeeva/777",
        canonical_url="https://t.me/thisisdorofeeva/777",
        raw_body="video_url=https://cdn4.telesco.pe/file/round_note.mp4",
        matched_entities=["DOROFEEVA"],
        primary_entity="DOROFEEVA",
        category="scandal",
        fingerprint="vid777",
        similarity_key="dorofeeva video",
    )
    item_id = db.insert_discovered_item(video_only_item, status=ItemStatus.READY)
    settings = Settings(
        instagram_enabled=True,
        instagram_user_id="123",
        instagram_access_token="EAAtest",
        github_token="gh",
        github_repository="o/r",
        instagram_format="auto",
        dry_run=False,
    )
    sess = ReelSession()
    mirror = InstagramMirror(settings, db, session=sess)
    assert mirror.mirror(item_id, video_only_item, "<b>Надя Дорофєєва</b>\n\n#скандал", image_url=None) == "REEL_M1"
    assert len(sess.uploads) == 1 and sess.uploads[0].endswith("-mp4")


def test_aistudio_api_key_resolution():
    from app.config import AISTUDIO_OPENAI_BASE_URL, Settings

    s_gemini = Settings(openai_api_key="", aistudio_api_key="AIza_test_key", openai_base_url="")
    key, base_url, model = s_gemini.resolve_llm_config()
    assert key == "AIza_test_key"
    assert base_url == AISTUDIO_OPENAI_BASE_URL
    assert model == "gemini-3.5-flash-lite"

    s_openai = Settings(openai_api_key="sk-test", aistudio_api_key="AIza_test_key", openai_base_url="")
    key2, base_url2, model2 = s_openai.resolve_llm_config()
    assert key2 == "sk-test"
    assert base_url2 == ""
    assert model2 == "gpt-4o-mini"

    s_forced = Settings(
        openai_api_key="sk-test",
        aistudio_api_key="AIza_test_key",
        llm_provider="aistudio",
        openai_base_url="",
    )
    key3, base_url3, model3 = s_forced.resolve_llm_config()
    assert key3 == "AIza_test_key"
    assert base_url3 == AISTUDIO_OPENAI_BASE_URL
    assert model3 == "gemini-3.5-flash-lite"
