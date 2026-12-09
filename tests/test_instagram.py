import io
from pathlib import Path

from PIL import Image

from app.config import Settings
from app.db import Database
from app.models import NormalizedItem
from app.services.instagram import InstagramMirror, instagram_caption, to_instagram_jpeg

TG_TEXT = (
    "💔 <b>Оля Полякова розповіла, як познайомилася з новим коханим</b>\n\n"
    "Співачка зізналася, що роман почався на зйомках &amp; кліпу.\n\n"
    'Більше в джерелі: <a href="https://tsn.ua/x">TSN Glamur</a> · <b><a href="https://t.me/uastarsnews">UA Stars News</a></b>\n\n'
    "#стосунки"
)


def _item() -> NormalizedItem:
    return NormalizedItem(
        source_name="TSN Glamur", title="t", url="https://tsn.ua/x", canonical_url="https://tsn.ua/x",
        fingerprint="f", similarity_key="t", category="relationships",
    )


def _jpeg(w: int, h: int, mode: str = "RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, (w, h), "red").save(out, "PNG")
    return out.getvalue()


def test_caption_is_plain_text_with_source_and_hashtags_last() -> None:
    caption = instagram_caption(TG_TEXT, _item())
    assert caption == (
        "Оля Полякова розповіла, як познайомилася з новим коханим\n\n"
        "Співачка зізналася, що роман почався на зйомках & кліпу.\n\n"
        "Джерело: TSN Glamur\n\n#стосунки"
    )


def test_image_is_converted_to_instagram_safe_jpeg() -> None:
    for w, h in ((600, 2000), (3000, 600), (800, 800)):
        out = Image.open(io.BytesIO(to_instagram_jpeg(_jpeg(w, h, "RGBA"))))
        assert out.format == "JPEG" and out.width == 1080
        assert 0.8 - 0.01 <= out.width / out.height <= 1.91 + 0.01


class FakeResponse:
    def __init__(self, status: int, payload=None, content: bytes | None = None):
        self.status_code = status
        self._payload = payload or {}
        self.content = content if content is not None else b"{}"
        self.text = str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        return FakeResponse(200, content=_jpeg(1200, 900))

    def put(self, url, **kw):
        self.calls.append(("PUT", url))
        return FakeResponse(201, {"content": {}})

    def request(self, method, url, **kw):
        self.calls.append((method, url))
        if url.endswith("/media"):
            return FakeResponse(200, {"id": "C1"})
        if url.endswith("/C1"):
            return FakeResponse(200, {"status_code": "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResponse(200, {"id": "M1"})
        return FakeResponse(404, {"error": {"message": "nope"}})


def _settings(**kw) -> Settings:
    base = dict(
        instagram_enabled=True, instagram_user_id="123", instagram_access_token="EAAtest",
        github_token="gh", github_repository="o/r", app_profile="stars", dry_run=False,
    )
    base.update(kw)
    return Settings(**base)


def test_mirror_publishes_then_respects_interval(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    session = FakeSession()
    mirror = InstagramMirror(_settings(), db, session=session)
    assert mirror.mirror(1, _item(), TG_TEXT, "https://img/x.webp") == "M1"
    assert any(m == "PUT" and "api.github.com/repos/o/r/contents/stars/" in u for m, u in session.calls)
    assert db.instagram_posts_since(__import__("datetime").datetime(2000, 1, 1, tzinfo=__import__("datetime").UTC)) == 1
    # second post inside the 30-minute window is skipped
    assert mirror.mirror(2, _item(), TG_TEXT, "https://img/y.jpg") is None


def test_mirror_disabled_or_without_image_does_nothing(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    session = FakeSession()
    assert InstagramMirror(_settings(instagram_enabled=False), db, session=session).mirror(1, _item(), TG_TEXT, "https://i") is None
    assert InstagramMirror(_settings(), db, session=session).mirror(1, _item(), TG_TEXT, None) is None
    assert session.calls == []


class AccountSession(FakeSession):
    def request(self, method, url, **kw):
        self.calls.append((method, url))
        if url.endswith("/123"):
            return FakeResponse(200, {"username": "zirkiua", "id": "123"})
        return FakeResponse(400, {"error": {"message": "Invalid OAuth access token"}})


def test_check_account_logs_username_once_then_waits(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    session = AccountSession()
    assert InstagramMirror(_settings(), db, session=session).check_account() == "zirkiua"
    assert db.get_channel_settings("instagram_check")["username"] == "zirkiua"
    # next run within the window makes no request
    assert InstagramMirror(_settings(), db, session=session).check_account() is None
    assert len(session.calls) == 1
    # a new token is checked right away
    assert InstagramMirror(_settings(instagram_access_token="EAAnewtoken"), db, session=session).check_account() == "zirkiua"


def test_check_account_survives_bad_token(tmp_path: Path) -> None:
    db = Database(tmp_path / "app.db")
    db.migrate()
    bad = _settings(instagram_user_id="999")
    assert InstagramMirror(bad, db, session=AccountSession()).check_account() is None
    assert db.get_channel_settings("instagram_check") == {}


def test_quiet_hours_posts_to_instagram_only_once_per_item(tmp_path: Path) -> None:
    import asyncio
    from datetime import UTC, datetime

    from app.models import ItemStatus
    from app.services.source_runner import RunStats, SourceRunner

    db = Database(tmp_path / "app.db")
    db.migrate()
    db.seed_defaults("stars")
    settings = _settings(content_scope="stars", db_path=tmp_path / "app.db", instagram_min_interval_minutes=0)
    item = _item().model_copy(update={
        "published_at": datetime.now(UTC),
        "raw_body": "image_url=https://img/x.jpg",
        "fingerprint": "night-1",
        "matched_entities": ["Jerry Heil"],
    })
    item_id = db.insert_discovered_item(item, status=ItemStatus.READY)
    runner = SourceRunner(settings, db)
    session = FakeSession()
    runner.publisher.instagram.http = session

    asyncio.run(runner._instagram_quiet_hours_post(RunStats(), set(), [], 84))
    assert db.instagram_posted(item_id)
    # Telegram got nothing and the item is still waiting for the morning
    assert not db.item_already_published(item_id)
    assert [i for i, _ in db.ready_items_for_publish(limit=10)] == [item_id]
    # next quiet-hours run does not repeat it on Instagram
    calls = len(session.calls)
    asyncio.run(runner._instagram_quiet_hours_post(RunStats(), set(), [], 84))
    assert len(session.calls) == calls
