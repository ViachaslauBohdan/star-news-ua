from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from app.constants import DEFAULT_SOURCES, DEFAULT_TRACKED_ENTITIES, RETIRED_TRACKED_ENTITIES
from app.models import ItemStatus, NormalizedItem, TrackedEntity

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Json
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None
    Json = None


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class Database:
    def __init__(self, path: Path | str, database_url: str = ""):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.database_url = database_url.strip()
        self.is_postgres = bool(self.database_url)
        self._lock = threading.RLock()
        self._pg_conn: Any = None
        if self.is_postgres and psycopg is None:
            raise RuntimeError("DATABASE_URL is set but psycopg is not installed")

    def close(self) -> None:
        with self._lock:
            if self._pg_conn is not None:
                try:
                    self._pg_conn.close()
                except Exception:
                    pass
                self._pg_conn = None

    def _get_pg_connection(self) -> Any:
        if self._pg_conn is None or getattr(self._pg_conn, "closed", True):
            self._pg_conn = psycopg.connect(self.database_url, row_factory=dict_row)
        return self._pg_conn

    @contextmanager
    def connect(self) -> Iterator[Any]:
        if self.is_postgres:
            with self._lock:
                conn = self._get_pg_connection()
                try:
                    yield conn
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        try:
                            conn.close()
                        except Exception:
                            pass
                        self._pg_conn = None
                    raise
            return

        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def migrate(self) -> None:
        if self.is_postgres:
            self._migrate_postgres()
            self._ensure_channel_settings_table()
            return
        self._ensure_channel_settings_table()
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    base_url TEXT NOT NULL,
                    type TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    priority INTEGER NOT NULL DEFAULT 50,
                    credibility_score INTEGER NOT NULL DEFAULT 70,
                    entertainment_bias_score INTEGER NOT NULL DEFAULT 70,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tracked_entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    entity_type TEXT NOT NULL DEFAULT 'person',
                    aliases_json TEXT NOT NULL DEFAULT '[]',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS discovered_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    published_at TEXT,
                    raw_snippet TEXT,
                    raw_body TEXT,
                    matched_entities_json TEXT NOT NULL DEFAULT '[]',
                    category TEXT NOT NULL DEFAULT 'other',
                    fingerprint TEXT NOT NULL UNIQUE,
                    similarity_key TEXT NOT NULL,
                    primary_entity TEXT,
                    relevance_score INTEGER NOT NULL DEFAULT 0,
                    relevance_explanation TEXT,
                    is_primary_story INTEGER NOT NULL DEFAULT 1,
                    duplicate_group_id INTEGER,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (source_id) REFERENCES sources(id)
                );

                CREATE INDEX IF NOT EXISTS idx_discovered_status ON discovered_items(status);
                CREATE INDEX IF NOT EXISTS idx_discovered_similarity ON discovered_items(similarity_key);
                CREATE INDEX IF NOT EXISTS idx_discovered_canonical ON discovered_items(canonical_url);

                CREATE TABLE IF NOT EXISTS published_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discovered_item_id INTEGER UNIQUE,
                    telegram_message_id INTEGER,
                    telegram_chat_id TEXT,
                    published_text TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    category TEXT,
                    post_type TEXT NOT NULL DEFAULT 'organic',
                    artist_main TEXT,
                    source_name TEXT,
                    views INTEGER,
                    forwards INTEGER,
                    reactions INTEGER,
                    ad_slots_sold INTEGER DEFAULT 0,
                    affiliate_clicks INTEGER DEFAULT 0,
                    FOREIGN KEY (discovered_item_id) REFERENCES discovered_items(id)
                );

                CREATE TABLE IF NOT EXISTS system_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    scanned_sources INTEGER NOT NULL DEFAULT 0,
                    discovered_count INTEGER NOT NULL DEFAULT 0,
                    relevant_count INTEGER NOT NULL DEFAULT 0,
                    published_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT
                );

                CREATE TABLE IF NOT EXISTS source_run_metrics (
                    run_id INTEGER NOT NULL REFERENCES system_runs(id),
                    source_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    fetched INTEGER NOT NULL DEFAULT 0,
                    relevant INTEGER NOT NULL DEFAULT 0,
                    irrelevant INTEGER NOT NULL DEFAULT 0,
                    too_old INTEGER NOT NULL DEFAULT 0,
                    duplicate INTEGER NOT NULL DEFAULT 0,
                    queued INTEGER NOT NULL DEFAULT 0,
                    retry INTEGER NOT NULL DEFAULT 0,
                    published INTEGER NOT NULL DEFAULT 0,
                    fetch_error TEXT NOT NULL DEFAULT '',
                    metadata_fetch_failures INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, source_name)
                );
                CREATE INDEX IF NOT EXISTS idx_source_run_metrics_recent
                    ON source_run_metrics(source_name, run_id DESC);

                CREATE TABLE IF NOT EXISTS ad_campaigns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_profile TEXT NOT NULL,
                    advertiser TEXT NOT NULL,
                    format_type TEXT NOT NULL DEFAULT '1/24',
                    text_html TEXT NOT NULL,
                    image_url TEXT,
                    cta_label TEXT,
                    cta_url TEXT,
                    price_uah INTEGER NOT NULL DEFAULT 0,
                    scheduled_at TEXT NOT NULL,
                    top_hold_minutes INTEGER NOT NULL DEFAULT 60,
                    delete_after_hours INTEGER,
                    status TEXT NOT NULL DEFAULT 'scheduled',
                    telegram_message_id INTEGER,
                    telegram_chat_id TEXT,
                    published_at TEXT,
                    delete_at TEXT,
                    deleted_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ad_campaigns_profile_status
                    ON ad_campaigns(channel_profile, status);
                """
            )
            self._ensure_column(conn, "published_posts", "post_type", "TEXT NOT NULL DEFAULT 'organic'")
            self._ensure_column(conn, "sources", "priority", "INTEGER NOT NULL DEFAULT 50")
            self._ensure_column(conn, "tracked_entities", "category", "TEXT NOT NULL DEFAULT 'other'")
            self._ensure_column(conn, "tracked_entities", "priority", "TEXT NOT NULL DEFAULT 'P2'")
            self._ensure_column(conn, "sources", "credibility_score", "INTEGER NOT NULL DEFAULT 70")
            self._ensure_column(conn, "sources", "entertainment_bias_score", "INTEGER NOT NULL DEFAULT 70")
            self._ensure_column(conn, "discovered_items", "primary_entity", "TEXT")
            self._ensure_column(conn, "discovered_items", "relevance_score", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "discovered_items", "relevance_explanation", "TEXT")
            self._ensure_column(conn, "discovered_items", "is_primary_story", "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column(conn, "discovered_items", "duplicate_group_id", "INTEGER")
            self._ensure_column(conn, "ad_campaigns", "mirror_to_instagram", "INTEGER NOT NULL DEFAULT 0")

    def _migrate_postgres(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    base_url TEXT NOT NULL,
                    type TEXT NOT NULL,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    priority INTEGER NOT NULL DEFAULT 50,
                    credibility_score INTEGER NOT NULL DEFAULT 70,
                    entertainment_bias_score INTEGER NOT NULL DEFAULT 70,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tracked_entities (
                    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    entity_type TEXT NOT NULL DEFAULT 'person',
                    aliases_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS discovered_items (
                    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    source_id BIGINT REFERENCES sources(id),
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    published_at TEXT,
                    raw_snippet TEXT,
                    raw_body TEXT,
                    matched_entities_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    category TEXT NOT NULL DEFAULT 'other',
                    fingerprint TEXT NOT NULL UNIQUE,
                    similarity_key TEXT NOT NULL,
                    primary_entity TEXT,
                    relevance_score INTEGER NOT NULL DEFAULT 0,
                    relevance_explanation TEXT,
                    is_primary_story BOOLEAN NOT NULL DEFAULT TRUE,
                    duplicate_group_id BIGINT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute("ALTER TABLE tracked_entities ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'other'")
            conn.execute("ALTER TABLE tracked_entities ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'P2'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_discovered_status ON discovered_items(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_discovered_similarity ON discovered_items(similarity_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_discovered_canonical ON discovered_items(canonical_url)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS published_posts (
                    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    discovered_item_id BIGINT UNIQUE REFERENCES discovered_items(id),
                    telegram_message_id BIGINT,
                    telegram_chat_id TEXT,
                    published_text TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    category TEXT,
                    post_type TEXT NOT NULL DEFAULT 'organic',
                    artist_main TEXT,
                    source_name TEXT,
                    views INTEGER,
                    forwards INTEGER,
                    reactions INTEGER,
                    ad_slots_sold INTEGER DEFAULT 0,
                    affiliate_clicks INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS system_runs (
                    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    scanned_sources INTEGER NOT NULL DEFAULT 0,
                    discovered_count INTEGER NOT NULL DEFAULT 0,
                    relevant_count INTEGER NOT NULL DEFAULT 0,
                    published_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS source_run_metrics (
                    run_id BIGINT NOT NULL REFERENCES system_runs(id),
                    source_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    fetched INTEGER NOT NULL DEFAULT 0,
                    relevant INTEGER NOT NULL DEFAULT 0,
                    irrelevant INTEGER NOT NULL DEFAULT 0,
                    too_old INTEGER NOT NULL DEFAULT 0,
                    duplicate INTEGER NOT NULL DEFAULT 0,
                    queued INTEGER NOT NULL DEFAULT 0,
                    retry INTEGER NOT NULL DEFAULT 0,
                    published INTEGER NOT NULL DEFAULT 0,
                    fetch_error TEXT NOT NULL DEFAULT '',
                    metadata_fetch_failures INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, source_name)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_run_metrics_recent ON source_run_metrics(source_name, run_id DESC)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ad_campaigns (
                    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    channel_profile TEXT NOT NULL,
                    advertiser TEXT NOT NULL,
                    format_type TEXT NOT NULL DEFAULT '1/24',
                    text_html TEXT NOT NULL,
                    image_url TEXT,
                    cta_label TEXT,
                    cta_url TEXT,
                    price_uah INTEGER NOT NULL DEFAULT 0,
                    scheduled_at TEXT NOT NULL,
                    top_hold_minutes INTEGER NOT NULL DEFAULT 60,
                    delete_after_hours INTEGER,
                    status TEXT NOT NULL DEFAULT 'scheduled',
                    telegram_message_id BIGINT,
                    telegram_chat_id TEXT,
                    published_at TEXT,
                    delete_at TEXT,
                    deleted_at TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ad_campaigns_profile_status ON ad_campaigns(channel_profile, status)"
            )
            conn.execute(
                "ALTER TABLE ad_campaigns ADD COLUMN IF NOT EXISTS mirror_to_instagram BOOLEAN NOT NULL DEFAULT FALSE"
            )

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def seed_defaults(
        self,
        app_profile: str = "stars",
        *,
        enable_telethon_sources: bool = False,
        enable_telegram_public_sources: bool = False,
    ) -> None:
        profile = app_profile.strip().lower()
        now_iso = utc_now_iso()
        source_rows_pg: list[tuple[Any, ...]] = []
        source_insert_sqlite: list[tuple[Any, ...]] = []
        source_update_sqlite: list[tuple[Any, ...]] = []
        for source in DEFAULT_SOURCES:
            default_enabled = source.get("enabled", 1)
            if profile == "news":
                if source.get("group") == "news":
                    default_enabled = 1
                elif source.get("group") == "news_telethon":
                    default_enabled = 1 if enable_telethon_sources else 0
                elif source.get("group") == "news_telegram":
                    default_enabled = 1 if enable_telegram_public_sources else 0
                else:
                    default_enabled = 0
            elif profile == "stars":
                if source.get("group") == "stars_telegram":
                    default_enabled = 1 if enable_telegram_public_sources else 0
            source_rows_pg.append(
                (
                    source["name"],
                    source["base_url"],
                    source["type"],
                    bool(default_enabled),
                    source.get("priority", 50),
                    source.get("credibility_score", 70),
                    source.get("entertainment_bias_score", 70),
                    now_iso,
                )
            )
            source_insert_sqlite.append(
                (
                    source["name"],
                    source["base_url"],
                    source["type"],
                    default_enabled,
                    source.get("priority", 50),
                    source.get("credibility_score", 70),
                    source.get("entertainment_bias_score", 70),
                    now_iso,
                )
            )
            source_update_sqlite.append(
                (
                    source["base_url"],
                    source["type"],
                    default_enabled,
                    source.get("priority", 50),
                    source.get("credibility_score", 70),
                    source.get("entertainment_bias_score", 70),
                    source["name"],
                )
            )

        with self.connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO sources (
                            name, base_url, type, enabled, priority, credibility_score,
                            entertainment_bias_score, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (name) DO UPDATE
                        SET base_url = EXCLUDED.base_url,
                            type = EXCLUDED.type,
                            enabled = EXCLUDED.enabled,
                            priority = EXCLUDED.priority,
                            credibility_score = EXCLUDED.credibility_score,
                            entertainment_bias_score = EXCLUDED.entertainment_bias_score
                        """,
                        source_rows_pg,
                    )
                    cur.executemany(
                        """
                        INSERT INTO tracked_entities
                        (name, entity_type, aliases_json, is_active, created_at, category, priority)
                        VALUES (%s, 'person', %s, TRUE, %s, %s, %s)
                        ON CONFLICT (name) DO UPDATE SET
                            aliases_json = EXCLUDED.aliases_json,
                            category = EXCLUDED.category,
                            priority = EXCLUDED.priority
                        """,
                        [
                            (e["name"], Json(e["aliases"]), now_iso, e.get("category", "other"), e.get("priority", "P2"))
                            for e in DEFAULT_TRACKED_ENTITIES
                        ],
                    )
                    cur.execute(
                        "UPDATE tracked_entities SET is_active = FALSE WHERE name = ANY(%s)",
                        (list(RETIRED_TRACKED_ENTITIES),),
                    )
            else:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO sources (
                        name, base_url, type, enabled, priority, credibility_score,
                        entertainment_bias_score, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    source_insert_sqlite,
                )
                conn.executemany(
                    """
                    UPDATE sources
                    SET base_url = ?, type = ?, enabled = ?, priority = ?, credibility_score = ?,
                        entertainment_bias_score = ?
                    WHERE name = ?
                    """,
                    source_update_sqlite,
                )
                conn.executemany(
                    """
                    INSERT INTO tracked_entities
                    (name, entity_type, aliases_json, is_active, created_at, category, priority)
                    VALUES (?, 'person', ?, 1, ?, ?, ?)
                    ON CONFLICT (name) DO UPDATE SET
                        aliases_json = excluded.aliases_json,
                        category = excluded.category,
                        priority = excluded.priority
                    """,
                    [
                        (
                            e["name"], json.dumps(e["aliases"], ensure_ascii=False), now_iso,
                            e.get("category", "other"), e.get("priority", "P2"),
                        )
                        for e in DEFAULT_TRACKED_ENTITIES
                    ],
                )
                conn.executemany(
                    "UPDATE tracked_entities SET is_active = 0 WHERE name = ?",
                    [(name,) for name in RETIRED_TRACKED_ENTITIES],
                )

    def _ensure_channel_settings_table(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _ensure_instagram_table(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS instagram_posts (
                    discovered_item_id BIGINT PRIMARY KEY,
                    media_id TEXT NOT NULL,
                    published_at TEXT NOT NULL
                )
                """
            )

    def record_instagram_post(self, item_id: int, media_id: str) -> None:
        self._ensure_instagram_table()
        with self.connect() as conn:
            if self.is_postgres:
                conn.execute(
                    "INSERT INTO instagram_posts (discovered_item_id, media_id, published_at) VALUES (%s, %s, %s) "
                    "ON CONFLICT (discovered_item_id) DO NOTHING",
                    (item_id, media_id, utc_now_iso()),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO instagram_posts (discovered_item_id, media_id, published_at) VALUES (?, ?, ?)",
                    (item_id, media_id, utc_now_iso()),
                )

    def last_instagram_post_at(self) -> datetime | None:
        self._ensure_instagram_table()
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(published_at) AS last_at FROM instagram_posts").fetchone()
        raw = row["last_at"] if row else None
        if not raw:
            return None
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

    def instagram_posted(self, item_id: int) -> bool:
        self._ensure_instagram_table()
        placeholder = "%s" if self.is_postgres else "?"
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT 1 AS hit FROM instagram_posts WHERE discovered_item_id = {placeholder}", (item_id,)
            ).fetchone()
        return row is not None

    def recent_instagram_items(self, limit: int = 100) -> list[dict[str, Any]]:
        self._ensure_instagram_table()
        placeholder = "%s" if self.is_postgres else "?"
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT ip.discovered_item_id AS id, ip.published_at AS ig_published_at,
                       di.canonical_url, di.similarity_key, di.primary_entity, di.category
                FROM instagram_posts ip
                LEFT JOIN discovered_items di ON di.id = ip.discovered_item_id
                ORDER BY ip.published_at DESC
                LIMIT {placeholder}
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def instagram_posts_since(self, since: datetime) -> int:
        self._ensure_instagram_table()
        placeholder = "%s" if self.is_postgres else "?"
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM instagram_posts WHERE published_at >= {placeholder}",
                (since.astimezone(UTC).isoformat(),),
            ).fetchone()
        return int(row["n"]) if row else 0

    def get_channel_settings(self, key: str = "config") -> dict[str, Any]:
        """Settings saved by the web control panel; {} when none or unreadable."""
        try:
            with self.connect() as conn:
                placeholder = "%s" if self.is_postgres else "?"
                row = conn.execute(
                    f"SELECT value FROM channel_settings WHERE key = {placeholder}", (key,)
                ).fetchone()
        except Exception:
            return {}
        if not row:
            return {}
        try:
            value = json.loads(row["value"])
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def save_channel_settings(self, value: dict[str, Any], key: str = "config") -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self.connect() as conn:
            if self.is_postgres:
                conn.execute(
                    """
                    INSERT INTO channel_settings (key, value, updated_at) VALUES (%s, %s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
                    """,
                    (key, payload, utc_now_iso()),
                )
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO channel_settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, payload, utc_now_iso()),
                )

    def get_enabled_sources(self) -> list[Any]:
        from app.panel_settings import source_overrides

        overrides = source_overrides(self.get_channel_settings())
        with self.connect() as conn:
            rows = list(conn.execute("SELECT * FROM sources ORDER BY priority DESC, id"))
        enabled: list[Any] = []
        for row in rows:
            is_enabled = overrides.get(row["name"], bool(row["enabled"]))
            if is_enabled:
                enabled.append(row)
        return enabled

    def get_tracked_entities(self) -> list[TrackedEntity]:
        with self.connect() as conn:
            if self.is_postgres:
                rows = conn.execute("SELECT * FROM tracked_entities WHERE is_active = TRUE ORDER BY name").fetchall()
            else:
                rows = conn.execute("SELECT * FROM tracked_entities WHERE is_active = 1 ORDER BY name").fetchall()
        return [
            TrackedEntity(
                id=int(row["id"]),
                name=row["name"],
                entity_type=row["entity_type"],
                aliases=row["aliases_json"] if isinstance(row["aliases_json"], list) else json.loads(row["aliases_json"]),
                is_active=bool(row["is_active"]),
                category=(row["category"] if "category" in row.keys() else None) or "other",
                priority=(row["priority"] if "priority" in row.keys() else None) or "P2",
            )
            for row in rows
        ]

    def source_id_by_name(self, name: str) -> int | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT id FROM sources WHERE name = %s", (name,)).fetchone()
            else:
                row = conn.execute("SELECT id FROM sources WHERE name = ?", (name,)).fetchone()
        return int(row["id"]) if row else None

    def source_metadata_by_name(self, name: str) -> dict | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute(
                    """
                    SELECT id, name, base_url, type, priority, credibility_score, entertainment_bias_score
                    FROM sources
                    WHERE name = %s
                    """,
                    (name,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT id, name, base_url, type, priority, credibility_score, entertainment_bias_score
                    FROM sources
                    WHERE name = ?
                    """,
                    (name,),
                ).fetchone()
        return dict(row) if row else None

    def insert_discovered_item(self, item: NormalizedItem, status: ItemStatus = ItemStatus.READY) -> int | None:
        with self.connect() as conn:
            try:
                if self.is_postgres:
                    cur = conn.execute(
                        """
                        INSERT INTO discovered_items (
                            source_id, title, url, canonical_url, published_at, raw_snippet, raw_body,
                            matched_entities_json, category, fingerprint, similarity_key, primary_entity,
                            relevance_score, relevance_explanation, is_primary_story, duplicate_group_id,
                            status, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (fingerprint) DO NOTHING
                        RETURNING id
                        """,
                        (
                            item.source_id,
                            item.title,
                            item.url,
                            item.canonical_url,
                            item.published_at.isoformat() if item.published_at else None,
                            item.raw_snippet,
                            item.raw_body,
                            Json(item.matched_entities),
                            item.category,
                            item.fingerprint,
                            item.similarity_key,
                            item.primary_entity,
                            item.relevance_score,
                            item.relevance_explanation,
                            item.is_primary_story,
                            item.duplicate_group_id,
                            status.value,
                            utc_now_iso(),
                        ),
                    )
                    row = cur.fetchone()
                    return int(row["id"]) if row else None

                cur = conn.execute(
                    """
                    INSERT INTO discovered_items (
                        source_id, title, url, canonical_url, published_at, raw_snippet, raw_body,
                        matched_entities_json, category, fingerprint, similarity_key, primary_entity,
                        relevance_score, relevance_explanation, is_primary_story, duplicate_group_id,
                        status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.source_id,
                        item.title,
                        item.url,
                        item.canonical_url,
                        item.published_at.isoformat() if item.published_at else None,
                        item.raw_snippet,
                        item.raw_body,
                        json.dumps(item.matched_entities, ensure_ascii=False),
                        item.category,
                        item.fingerprint,
                        item.similarity_key,
                        item.primary_entity,
                        item.relevance_score,
                        item.relevance_explanation,
                        1 if item.is_primary_story else 0,
                        item.duplicate_group_id,
                        status.value,
                        utc_now_iso(),
                    ),
                )
                return int(cur.lastrowid)
            except Exception:
                return None

    def reactivate_irrelevant_item(self, item: NormalizedItem, status: ItemStatus = ItemStatus.READY) -> int | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute(
                    """
                    SELECT id FROM discovered_items
                    WHERE (fingerprint = %s OR canonical_url = %s) AND status = %s
                    ORDER BY CASE WHEN fingerprint = %s THEN 0 ELSE 1 END, id ASC
                    LIMIT 1
                    """,
                    (item.fingerprint, item.canonical_url, ItemStatus.IRRELEVANT.value, item.fingerprint),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT id FROM discovered_items
                    WHERE (fingerprint = ? OR canonical_url = ?) AND status = ?
                    ORDER BY CASE WHEN fingerprint = ? THEN 0 ELSE 1 END, id ASC
                    LIMIT 1
                    """,
                    (item.fingerprint, item.canonical_url, ItemStatus.IRRELEVANT.value, item.fingerprint),
                ).fetchone()
            if not row:
                return None
            item_id = int(row["id"])
            if self.is_postgres:
                conn.execute(
                    """
                    UPDATE discovered_items
                    SET source_id = %s, title = %s, url = %s, canonical_url = %s, published_at = %s,
                        raw_snippet = %s, raw_body = %s, matched_entities_json = %s, category = %s,
                        fingerprint = CASE WHEN EXISTS (SELECT 1 FROM discovered_items o WHERE o.fingerprint = %s AND o.id <> %s) THEN discovered_items.fingerprint ELSE %s END, similarity_key = %s, primary_entity = %s, relevance_score = %s,
                        relevance_explanation = %s, is_primary_story = %s, duplicate_group_id = NULL,
                        status = %s
                    WHERE id = %s
                    """,
                    (
                        item.source_id,
                        item.title,
                        item.url,
                        item.canonical_url,
                        item.published_at.isoformat() if item.published_at else None,
                        item.raw_snippet,
                        item.raw_body,
                        Json(item.matched_entities),
                        item.category,
                        item.fingerprint,
                        item_id,
                        item.fingerprint,
                        item.similarity_key,
                        item.primary_entity,
                        item.relevance_score,
                        item.relevance_explanation,
                        item.is_primary_story,
                        status.value,
                        item_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE discovered_items
                    SET source_id = ?, title = ?, url = ?, canonical_url = ?, published_at = ?,
                        raw_snippet = ?, raw_body = ?, matched_entities_json = ?, category = ?,
                        fingerprint = CASE WHEN EXISTS (SELECT 1 FROM discovered_items o WHERE o.fingerprint = ? AND o.id <> ?) THEN discovered_items.fingerprint ELSE ? END, similarity_key = ?, primary_entity = ?, relevance_score = ?,
                        relevance_explanation = ?, is_primary_story = ?, duplicate_group_id = NULL,
                        status = ?
                    WHERE id = ?
                    """,
                    (
                        item.source_id,
                        item.title,
                        item.url,
                        item.canonical_url,
                        item.published_at.isoformat() if item.published_at else None,
                        item.raw_snippet,
                        item.raw_body,
                        json.dumps(item.matched_entities, ensure_ascii=False),
                        item.category,
                        item.fingerprint,
                        item_id,
                        item.fingerprint,
                        item.similarity_key,
                        item.primary_entity,
                        item.relevance_score,
                        item.relevance_explanation,
                        1 if item.is_primary_story else 0,
                        status.value,
                        item_id,
                    ),
                )
            return item_id

    def mark_item_status(self, item_id: int, status: ItemStatus) -> None:
        with self.connect() as conn:
            if self.is_postgres:
                conn.execute("UPDATE discovered_items SET status = %s WHERE id = %s", (status.value, item_id))
            else:
                conn.execute("UPDATE discovered_items SET status = ? WHERE id = ?", (status.value, item_id))

    def requeue_failed_items(self) -> int:
        with self.connect() as conn:
            if self.is_postgres:
                cur = conn.execute(
                    "UPDATE discovered_items SET status = %s WHERE status = %s",
                    (ItemStatus.READY.value, ItemStatus.FAILED.value),
                )
                return int(cur.rowcount or 0)
            cur = conn.execute(
                "UPDATE discovered_items SET status = ? WHERE status = ?",
                (ItemStatus.READY.value, ItemStatus.FAILED.value),
            )
            return int(cur.rowcount or 0)

    def expire_stale_ready_items(
        self,
        max_age_hours: float,
        *,
        require_published_at: bool = False,
        now: datetime | None = None,
    ) -> int:
        if max_age_hours <= 0:
            return 0
        reference_now = (now or datetime.now(UTC)).astimezone(UTC)
        cutoff = reference_now - timedelta(hours=max_age_hours)
        with self.connect() as conn:
            if self.is_postgres:
                rows = conn.execute(
                    """
                    SELECT id, published_at, created_at, category, raw_body
                    FROM discovered_items
                    WHERE status IN (%s, %s)
                    """,
                    (ItemStatus.READY.value, ItemStatus.FAILED.value),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, published_at, created_at, category, raw_body
                    FROM discovered_items
                    WHERE status IN (?, ?)
                    """,
                    (ItemStatus.READY.value, ItemStatus.FAILED.value),
                ).fetchall()

            stale_ids: list[int] = []
            for row in rows:
                # Only actual upcoming ticket-marketplace listings bypass article age checks;
                # news/showbiz articles that merely mention a concert MUST obey strict freshness.
                if "source_kind=ticket" in (row["raw_body"] or ""):
                    continue
                raw_pub = row["published_at"]
                raw_created = row["created_at"]
                if not raw_pub:
                    if require_published_at:
                        stale_ids.append(int(row["id"]))
                        continue
                    timestamp_raw = raw_created
                else:
                    timestamp_raw = raw_pub
                if not timestamp_raw:
                    stale_ids.append(int(row["id"]))
                    continue
                try:
                    parsed = datetime.fromisoformat(str(timestamp_raw).replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    else:
                        parsed = parsed.astimezone(UTC)
                except ValueError:
                    stale_ids.append(int(row["id"]))
                    continue
                if parsed < cutoff:
                    stale_ids.append(int(row["id"]))

            if not stale_ids:
                return 0

            if self.is_postgres:
                cur = conn.execute(
                    "UPDATE discovered_items SET status = %s WHERE id = ANY(%s)",
                    (ItemStatus.IRRELEVANT.value, stale_ids),
                )
                return int(cur.rowcount or len(stale_ids))
            placeholders = ", ".join(["?"] * len(stale_ids))
            cur = conn.execute(
                f"UPDATE discovered_items SET status = ? WHERE id IN ({placeholders})",
                [ItemStatus.IRRELEVANT.value, *stale_ids],
            )
            return int(cur.rowcount or len(stale_ids))

    def deduplicate_ready_queue(self) -> int:
        """Mark duplicate READY rows (same canonical_url or already published URL) as DUPLICATE."""
        with self.connect() as conn:
            if self.is_postgres:
                published_urls = {
                    row["canonical_url"]
                    for row in conn.execute(
                        """
                        SELECT DISTINCT di.canonical_url
                        FROM discovered_items di
                        INNER JOIN published_posts pp ON pp.discovered_item_id = di.id
                        WHERE di.canonical_url IS NOT NULL
                        """
                    ).fetchall()
                }
                ready_rows = conn.execute(
                    """
                    SELECT di.id, di.canonical_url
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.status = %s AND pp.id IS NULL
                    ORDER BY COALESCE(di.published_at, di.created_at) DESC, di.id DESC
                    """,
                    (ItemStatus.READY.value,),
                ).fetchall()
            else:
                published_urls = {
                    row["canonical_url"]
                    for row in conn.execute(
                        """
                        SELECT DISTINCT di.canonical_url
                        FROM discovered_items di
                        INNER JOIN published_posts pp ON pp.discovered_item_id = di.id
                        WHERE di.canonical_url IS NOT NULL
                        """
                    ).fetchall()
                }
                ready_rows = conn.execute(
                    """
                    SELECT di.id, di.canonical_url
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.status = ? AND pp.id IS NULL
                    ORDER BY COALESCE(di.published_at, di.created_at) DESC, di.id DESC
                    """,
                    (ItemStatus.READY.value,),
                ).fetchall()

            seen_urls: set[str] = set(published_urls)
            dup_ids: list[int] = []
            for row in ready_rows:
                canon = row["canonical_url"]
                if canon in seen_urls:
                    dup_ids.append(int(row["id"]))
                elif canon:
                    seen_urls.add(canon)

            if not dup_ids:
                return 0
            if self.is_postgres:
                cur = conn.execute(
                    "UPDATE discovered_items SET status = %s WHERE id = ANY(%s)",
                    (ItemStatus.DUPLICATE.value, dup_ids),
                )
                return int(cur.rowcount or len(dup_ids))
            placeholders = ", ".join(["?"] * len(dup_ids))
            cur = conn.execute(
                f"UPDATE discovered_items SET status = ? WHERE id IN ({placeholders})",
                [ItemStatus.DUPLICATE.value, *dup_ids],
            )
            return int(cur.rowcount or len(dup_ids))

    def recent_published_texts(self, limit: int = 6) -> list[str]:
        placeholder = "%s" if self.is_postgres else "?"
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT published_text FROM published_posts "
                f"WHERE post_type = 'organic' AND published_text IS NOT NULL "
                f"ORDER BY id DESC LIMIT {placeholder}",
                (limit,),
            ).fetchall()
        return [str(row["published_text"]) for row in rows]

    def recent_published_items(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if self.is_postgres:
                rows = conn.execute(
                    """
                    SELECT di.canonical_url, di.title, di.similarity_key, di.raw_body, di.raw_snippet,
                           di.primary_entity, pp.artist_main, pp.published_at
                    FROM published_posts pp
                    INNER JOIN discovered_items di ON di.id = pp.discovered_item_id
                    ORDER BY pp.id DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT di.canonical_url, di.title, di.similarity_key, di.raw_body, di.raw_snippet,
                           di.primary_entity, pp.artist_main, pp.published_at
                    FROM published_posts pp
                    INNER JOIN discovered_items di ON di.id = pp.discovered_item_id
                    ORDER BY pp.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def ready_items_for_publish(self, limit: int = 50) -> list[tuple[int, NormalizedItem]]:
        with self.connect() as conn:
            if self.is_postgres:
                rows = conn.execute(
                    """
                    SELECT di.*, s.name AS source_name
                    FROM discovered_items di
                    LEFT JOIN sources s ON s.id = di.source_id
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.status = %s AND pp.id IS NULL
                    ORDER BY COALESCE(di.published_at, di.created_at) DESC, di.id DESC
                    LIMIT %s
                    """,
                    (ItemStatus.READY.value, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT di.*, s.name AS source_name
                    FROM discovered_items di
                    LEFT JOIN sources s ON s.id = di.source_id
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.status = ? AND pp.id IS NULL
                    ORDER BY COALESCE(di.published_at, di.created_at) DESC, di.id DESC
                    LIMIT ?
                    """,
                    (ItemStatus.READY.value, limit),
                ).fetchall()
        out: list[tuple[int, NormalizedItem]] = []
        for row in rows:
            matched = row["matched_entities_json"]
            if isinstance(matched, str):
                matched_entities = json.loads(matched or "[]")
            else:
                matched_entities = matched or []
            published_raw = row["published_at"]
            published_at = None
            if published_raw:
                try:
                    published_at = datetime.fromisoformat(str(published_raw).replace("Z", "+00:00"))
                except ValueError:
                    published_at = None
            item = NormalizedItem(
                source_id=int(row["source_id"]) if row["source_id"] is not None else None,
                source_name=row["source_name"] or "Unknown Source",
                title=row["title"],
                url=row["url"],
                canonical_url=row["canonical_url"],
                published_at=published_at,
                raw_snippet=row["raw_snippet"] or "",
                raw_body=row["raw_body"] or "",
                matched_entities=list(matched_entities),
                category=row["category"],
                fingerprint=row["fingerprint"],
                similarity_key=row["similarity_key"],
                primary_entity=row["primary_entity"],
                relevance_score=int(row["relevance_score"] or 0),
                relevance_explanation=row["relevance_explanation"] or "",
                is_primary_story=bool(row["is_primary_story"]),
                duplicate_group_id=int(row["duplicate_group_id"]) if row["duplicate_group_id"] is not None else None,
            )
            out.append((int(row["id"]), item))
        return out

    def preload_dedup_index(self, limit: int = 5000) -> dict[str, Any]:
        with self.connect() as conn:
            if self.is_postgres:
                rows = conn.execute(
                    """
                    SELECT di.id, di.fingerprint, di.canonical_url, di.status,
                           di.title, di.similarity_key, (pp.id IS NOT NULL) AS already_published
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    ORDER BY di.id DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT di.id, di.fingerprint, di.canonical_url, di.status,
                           di.title, di.similarity_key, (pp.id IS NOT NULL) AS already_published
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    ORDER BY di.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        by_fingerprint: dict[str, dict[str, Any]] = {}
        by_canonical_url: dict[str, dict[str, Any]] = {}
        similarity_keys: list[tuple[int, str, str]] = []
        for idx, row in enumerate(rows):
            entry = {
                "id": int(row["id"]),
                "status": str(row["status"]),
                "already_published": bool(row["already_published"]),
            }
            fp = row["fingerprint"]
            if fp and fp not in by_fingerprint:
                by_fingerprint[fp] = entry
            canon = row["canonical_url"]
            if canon and canon not in by_canonical_url:
                by_canonical_url[canon] = entry
            if idx < 500 and row["similarity_key"]:
                similarity_keys.append((int(row["id"]), row["title"], row["similarity_key"]))
        return {
            "by_fingerprint": by_fingerprint,
            "by_canonical_url": by_canonical_url,
            "similarity_keys": similarity_keys,
        }

    def lookup_item_by_fingerprint(self, fingerprint: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute(
                    """
                    SELECT di.id, di.status, (pp.id IS NOT NULL) AS already_published
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.fingerprint = %s
                    LIMIT 1
                    """,
                    (fingerprint,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT di.id, di.status, (pp.id IS NOT NULL) AS already_published
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.fingerprint = ?
                    LIMIT 1
                    """,
                    (fingerprint,),
                ).fetchone()
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "status": str(row["status"]),
            "already_published": bool(row["already_published"]),
        }

    def lookup_item_by_canonical_url(self, canonical_url: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute(
                    """
                    SELECT di.id, di.status, (pp.id IS NOT NULL) AS already_published
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.canonical_url = %s
                    ORDER BY di.id DESC
                    LIMIT 1
                    """,
                    (canonical_url,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT di.id, di.status, (pp.id IS NOT NULL) AS already_published
                    FROM discovered_items di
                    LEFT JOIN published_posts pp ON pp.discovered_item_id = di.id
                    WHERE di.canonical_url = ?
                    ORDER BY di.id DESC
                    LIMIT 1
                    """,
                    (canonical_url,),
                ).fetchone()
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "status": str(row["status"]),
            "already_published": bool(row["already_published"]),
        }

    def fingerprint_exists(self, fingerprint: str) -> bool:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT 1 FROM discovered_items WHERE fingerprint = %s", (fingerprint,)).fetchone()
            else:
                row = conn.execute("SELECT 1 FROM discovered_items WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return row is not None

    def item_id_by_fingerprint(self, fingerprint: str) -> int | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT id FROM discovered_items WHERE fingerprint = %s", (fingerprint,)).fetchone()
            else:
                row = conn.execute("SELECT id FROM discovered_items WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return int(row["id"]) if row else None

    def item_status_by_fingerprint(self, fingerprint: str) -> str | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT status FROM discovered_items WHERE fingerprint = %s", (fingerprint,)).fetchone()
            else:
                row = conn.execute("SELECT status FROM discovered_items WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return str(row["status"]) if row else None

    def canonical_url_exists(self, canonical_url: str) -> bool:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT 1 FROM discovered_items WHERE canonical_url = %s", (canonical_url,)).fetchone()
            else:
                row = conn.execute("SELECT 1 FROM discovered_items WHERE canonical_url = ?", (canonical_url,)).fetchone()
        return row is not None

    def item_id_by_canonical_url(self, canonical_url: str) -> int | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT id FROM discovered_items WHERE canonical_url = %s", (canonical_url,)).fetchone()
            else:
                row = conn.execute("SELECT id FROM discovered_items WHERE canonical_url = ?", (canonical_url,)).fetchone()
        return int(row["id"]) if row else None

    def item_status_by_canonical_url(self, canonical_url: str) -> str | None:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("SELECT status FROM discovered_items WHERE canonical_url = %s", (canonical_url,)).fetchone()
            else:
                row = conn.execute("SELECT status FROM discovered_items WHERE canonical_url = ?", (canonical_url,)).fetchone()
        return str(row["status"]) if row else None

    def recent_similarity_keys(self, limit: int = 500) -> list[tuple[int, str, str]]:
        with self.connect() as conn:
            if self.is_postgres:
                rows = conn.execute(
                    "SELECT id, title, similarity_key FROM discovered_items ORDER BY id DESC LIMIT %s",
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, similarity_key FROM discovered_items ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [(int(row["id"]), row["title"], row["similarity_key"]) for row in rows]

    def create_run(self) -> int:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute("INSERT INTO system_runs (started_at) VALUES (%s) RETURNING id", (utc_now_iso(),)).fetchone()
                return int(row["id"])
            cur = conn.execute("INSERT INTO system_runs (started_at) VALUES (?)", (utc_now_iso(),))
            return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        scanned_sources: int,
        discovered_count: int,
        relevant_count: int,
        published_count: int,
        error_count: int,
        notes: str = "",
    ) -> None:
        with self.connect() as conn:
            if self.is_postgres:
                conn.execute(
                    """
                    UPDATE system_runs
                    SET finished_at = %s, scanned_sources = %s, discovered_count = %s, relevant_count = %s,
                        published_count = %s, error_count = %s, notes = %s
                    WHERE id = %s
                    """,
                    (
                        utc_now_iso(),
                        scanned_sources,
                        discovered_count,
                        relevant_count,
                        published_count,
                        error_count,
                        notes,
                        run_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE system_runs
                    SET finished_at = ?, scanned_sources = ?, discovered_count = ?, relevant_count = ?,
                        published_count = ?, error_count = ?, notes = ?
                    WHERE id = ?
                    """,
                    (
                        utc_now_iso(),
                        scanned_sources,
                        discovered_count,
                        relevant_count,
                        published_count,
                        error_count,
                        notes,
                        run_id,
                    ),
                )

    def record_source_health(self, run_id: int, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        recorded_at = utc_now_iso()
        values = [
            (
                run_id,
                record["source_name"],
                record["status"],
                record["fetched"],
                record["relevant"],
                record["irrelevant"],
                record["too_old"],
                record["duplicate"],
                record["queued"],
                record["retry"],
                record["published"],
                record["fetch_error"],
                record["metadata_fetch_failures"],
                record["duration_ms"],
                recorded_at,
            )
            for record in records
        ]
        placeholders = "%s" if self.is_postgres else "?"
        placeholders = ", ".join([placeholders] * 15)
        conflict = "ON CONFLICT (run_id, source_name) DO UPDATE SET " + ", ".join(
            f"{column} = EXCLUDED.{column}"
            for column in (
                "status", "fetched", "relevant", "irrelevant", "too_old", "duplicate",
                "queued", "retry", "published", "fetch_error", "metadata_fetch_failures",
                "duration_ms", "recorded_at",
            )
        )
        if not self.is_postgres:
            conflict = conflict.replace("EXCLUDED.", "excluded.")
        sql = f"""
            INSERT INTO source_run_metrics (
                run_id, source_name, status, fetched, relevant, irrelevant, too_old,
                duplicate, queued, retry, published, fetch_error, metadata_fetch_failures,
                duration_ms, recorded_at
            ) VALUES ({placeholders}) {conflict}
        """
        with self.connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.executemany(sql, values)
            else:
                conn.executemany(sql, values)

    def recent_source_health(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM source_run_metrics ORDER BY run_id DESC, source_name LIMIT "
                + ("%s" if self.is_postgres else "?"),
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]
    def insert_published_post(
        self,
        discovered_item_id: int,
        telegram_message_id: int | None,
        telegram_chat_id: str | None,
        published_text: str,
        category: str,
        artist_main: str | None,
        source_name: str,
        post_type: str = "organic",
    ) -> None:
        with self.connect() as conn:
            if self.is_postgres:
                conn.execute(
                    """
                    INSERT INTO published_posts (
                        discovered_item_id, telegram_message_id, telegram_chat_id, published_text,
                        published_at, category, post_type, artist_main, source_name
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (discovered_item_id) DO NOTHING
                    """,
                    (
                        discovered_item_id,
                        telegram_message_id,
                        telegram_chat_id,
                        published_text,
                        utc_now_iso(),
                        category,
                        post_type,
                        artist_main,
                        source_name,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO published_posts (
                        discovered_item_id, telegram_message_id, telegram_chat_id, published_text,
                        published_at, category, post_type, artist_main, source_name
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        discovered_item_id,
                        telegram_message_id,
                        telegram_chat_id,
                        published_text,
                        utc_now_iso(),
                        category,
                        post_type,
                        artist_main,
                        source_name,
                    ),
                )

    def item_already_published(self, discovered_item_id: int) -> bool:
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute(
                    "SELECT 1 FROM published_posts WHERE discovered_item_id = %s",
                    (discovered_item_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM published_posts WHERE discovered_item_id = ?",
                    (discovered_item_id,),
                ).fetchone()
        return row is not None

    def insert_ad_slot_post(
        self,
        telegram_message_id: int | None,
        telegram_chat_id: str | None,
        published_text: str,
    ) -> None:
        with self.connect() as conn:
            if self.is_postgres:
                conn.execute(
                    """
                    INSERT INTO published_posts (
                        discovered_item_id, telegram_message_id, telegram_chat_id, published_text,
                        published_at, category, post_type, artist_main, source_name
                    ) VALUES (NULL, %s, %s, %s, %s, 'money', 'ad_slot', NULL, 'UA Stars Money Bot')
                    """,
                    (telegram_message_id, telegram_chat_id, published_text, utc_now_iso()),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO published_posts (
                        discovered_item_id, telegram_message_id, telegram_chat_id, published_text,
                        published_at, category, post_type, artist_main, source_name
                    ) VALUES (NULL, ?, ?, ?, ?, 'money', 'ad_slot', NULL, 'UA Stars Money Bot')
                    """,
                    (telegram_message_id, telegram_chat_id, published_text, utc_now_iso()),
                )

    def last_published_post_at(self) -> datetime | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(published_at) AS last_at FROM published_posts WHERE post_type = 'organic'"
            ).fetchone()
        raw = row["last_at"] if row else None
        if not raw:
            return None
        if isinstance(raw, datetime):
            return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None

    def published_post_count(self, post_type: str | None = "organic") -> int:
        with self.connect() as conn:
            if post_type is None:
                row = conn.execute("SELECT COUNT(*) AS count FROM published_posts").fetchone()
            else:
                if self.is_postgres:
                    row = conn.execute(
                        "SELECT COUNT(*) AS count FROM published_posts WHERE post_type = %s",
                        (post_type,),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT COUNT(*) AS count FROM published_posts WHERE post_type = ?",
                        (post_type,),
                    ).fetchone()
        return int(row["count"])

    def record_special_post(
        self,
        *,
        telegram_message_id: int | None,
        telegram_chat_id: str | None,
        published_text: str,
        post_type: str,
        category: str = "other",
        source_name: str = "UA Stars Money Bot",
    ) -> None:
        with self.connect() as conn:
            ph = "%s" if self.is_postgres else "?"
            conn.execute(
                f"""
                INSERT INTO published_posts (
                    discovered_item_id, telegram_message_id, telegram_chat_id, published_text,
                    published_at, category, post_type, artist_main, source_name
                ) VALUES (NULL, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, NULL, {ph})
                """,
                (
                    telegram_message_id,
                    telegram_chat_id,
                    published_text,
                    utc_now_iso(),
                    category,
                    post_type,
                    source_name,
                ),
            )

    def digest_already_published_today(self, post_type: str, kyiv_date_prefix: str) -> bool:
        return self.special_post_count_today(post_type, kyiv_date_prefix) > 0

    def special_post_count_today(self, post_type: str, kyiv_date_prefix: str) -> int:
        with self.connect() as conn:
            ph = "%s" if self.is_postgres else "?"
            rows = conn.execute(
                f"SELECT published_at FROM published_posts WHERE post_type = {ph} ORDER BY id DESC LIMIT 20",
                (post_type,),
            ).fetchall()
        from app.utils.dates import KYIV_TZ

        count = 0
        for row in rows:
            raw = row["published_at"]
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt.astimezone(KYIV_TZ).strftime("%Y-%m-%d") == kyiv_date_prefix:
                    count += 1
            except ValueError:
                continue
        return count

    def last_special_post_at(self, post_type: str) -> datetime | None:
        with self.connect() as conn:
            ph = "%s" if self.is_postgres else "?"
            row = conn.execute(
                f"SELECT MAX(published_at) AS last_at FROM published_posts WHERE post_type = {ph}",
                (post_type,),
            ).fetchone()
        raw = row["last_at"] if row else None
        if not raw:
            return None
        if isinstance(raw, datetime):
            return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
        try:
            parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return None

    def recent_concert_items_for_afisha(self, *, days: int = 14, limit: int = 10) -> list[dict[str, Any]]:
        cutoff = datetime.now(UTC) - timedelta(days=max(days, 1))
        with self.connect() as conn:
            ph = "%s" if self.is_postgres else "?"
            rows = conn.execute(
                f"""
                SELECT id, title, url, canonical_url, raw_snippet, raw_body,
                       category, matched_entities_json, relevance_score, created_at
                FROM discovered_items
                WHERE (category = 'concerts' OR raw_body LIKE {ph})
                  AND status IN ('ready', 'published')
                ORDER BY id DESC
                LIMIT {ph}
                """,
                ("%source_kind=ticket%", max(limit * 6, 60)),
            ).fetchall()
        out: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for row in rows:
            item = dict(row)
            raw_created = item.get("created_at")
            if raw_created:
                try:
                    dt = datetime.fromisoformat(str(raw_created).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=UTC)
                    if dt < cutoff:
                        continue
                except ValueError:
                    pass
            key = str(item.get("canonical_url") or item.get("url") or item.get("title") or "").strip().casefold()
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def recent_published_for_digest(self, *, hours: int = 12, limit: int = 8) -> list[dict[str, Any]]:
        cutoff = datetime.now(UTC) - timedelta(hours=hours)
        with self.connect() as conn:
            ph = "%s" if self.is_postgres else "?"
            rows = conn.execute(
                f"""
                SELECT pp.id, pp.published_at, pp.category, pp.source_name,
                       pp.telegram_message_id, pp.telegram_chat_id, pp.artist_main,
                       di.title, di.url, di.canonical_url, di.relevance_score
                FROM published_posts pp
                INNER JOIN discovered_items di ON di.id = pp.discovered_item_id
                WHERE pp.post_type = 'organic'
                ORDER BY pp.id DESC
                LIMIT {ph}
                """,
                (max(limit * 5, 40),),
            ).fetchall()
        fresh: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for row in rows:
            raw = row["published_at"]
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt.astimezone(UTC) < cutoff:
                    continue
            except ValueError:
                continue
            canon = row["canonical_url"] or row["url"]
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            fresh.append(dict(row))
        fresh.sort(key=lambda r: (int(r.get("relevance_score") or 0), int(r["id"])), reverse=True)
        return fresh[:limit]

    def create_ad_campaign(
        self,
        *,
        channel_profile: str,
        advertiser: str,
        format_type: str,
        text_html: str,
        price_uah: int = 0,
        scheduled_at: str | None = None,
        image_url: str | None = None,
        cta_label: str | None = None,
        cta_url: str | None = None,
        top_hold_minutes: int | None = None,
        delete_after_hours: int | None = None,
    ) -> int:
        fmt = format_type.strip().lower()
        default_hold, default_delete = {
            "1/24": (60, 24),
            "2/48": (120, 48),
            "permanent": (60, None),
        }.get(fmt, (60, 24))
        hold = default_hold if top_hold_minutes is None else top_hold_minutes
        delete_hrs = default_delete if delete_after_hours is None and fmt in {"1/24", "2/48", "permanent"} else delete_after_hours
        sched = scheduled_at or utc_now_iso()
        with self.connect() as conn:
            if self.is_postgres:
                row = conn.execute(
                    """
                    INSERT INTO ad_campaigns (
                        channel_profile, advertiser, format_type, text_html, image_url,
                        cta_label, cta_url, price_uah, scheduled_at, top_hold_minutes,
                        delete_after_hours, status, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'scheduled', %s)
                    RETURNING id
                    """,
                    (
                        channel_profile,
                        advertiser,
                        fmt,
                        text_html,
                        image_url,
                        cta_label,
                        cta_url,
                        int(price_uah),
                        sched,
                        int(hold),
                        delete_hrs,
                        utc_now_iso(),
                    ),
                ).fetchone()
                return int(row["id"])
            cur = conn.execute(
                """
                INSERT INTO ad_campaigns (
                    channel_profile, advertiser, format_type, text_html, image_url,
                    cta_label, cta_url, price_uah, scheduled_at, top_hold_minutes,
                    delete_after_hours, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
                """,
                (
                    channel_profile,
                    advertiser,
                    fmt,
                    text_html,
                    image_url,
                    cta_label,
                    cta_url,
                    int(price_uah),
                    sched,
                    int(hold),
                    delete_hrs,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def list_ad_campaigns(self, channel_profile: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        ph = "%s" if self.is_postgres else "?"
        if channel_profile:
            clauses.append(f"channel_profile = {ph}")
            params.append(channel_profile)
        if status:
            clauses.append(f"status = {ph}")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM ad_campaigns {where} ORDER BY id DESC LIMIT 100",
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def due_ad_campaigns(self, channel_profile: str, now: datetime | None = None) -> list[dict[str, Any]]:
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        rows = self.list_ad_campaigns(channel_profile=channel_profile, status="scheduled")
        due: list[dict[str, Any]] = []
        for row in rows:
            try:
                sched = datetime.fromisoformat(str(row["scheduled_at"]).replace("Z", "+00:00"))
                if sched.tzinfo is None:
                    sched = sched.replace(tzinfo=UTC)
                if sched.astimezone(UTC) <= ref:
                    due.append(row)
            except ValueError:
                continue
        due.sort(key=lambda r: int(r["id"]))
        return due

    def active_top_hold_campaign(self, channel_profile: str, now: datetime | None = None) -> dict[str, Any] | None:
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        rows = self.list_ad_campaigns(channel_profile=channel_profile, status="published")
        for row in rows:
            hold_mins = int(row.get("top_hold_minutes") or 0)
            pub_raw = row.get("published_at")
            if hold_mins <= 0 or not pub_raw:
                continue
            try:
                pub = datetime.fromisoformat(str(pub_raw).replace("Z", "+00:00"))
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=UTC)
                if pub.astimezone(UTC) + timedelta(minutes=hold_mins) > ref:
                    return row
            except ValueError:
                continue
        return None

    def expired_ad_campaigns_to_delete(self, channel_profile: str, now: datetime | None = None) -> list[dict[str, Any]]:
        ref = (now or datetime.now(UTC)).astimezone(UTC)
        rows = self.list_ad_campaigns(channel_profile=channel_profile, status="published")
        expired: list[dict[str, Any]] = []
        for row in rows:
            del_raw = row.get("delete_at")
            if not del_raw or not row.get("telegram_message_id"):
                continue
            try:
                del_at = datetime.fromisoformat(str(del_raw).replace("Z", "+00:00"))
                if del_at.tzinfo is None:
                    del_at = del_at.replace(tzinfo=UTC)
                if del_at.astimezone(UTC) <= ref:
                    expired.append(row)
            except ValueError:
                continue
        return expired

    def mark_ad_campaign_published(
        self,
        campaign_id: int,
        *,
        telegram_message_id: int | None,
        telegram_chat_id: str | None,
        published_at: str,
        delete_at: str | None,
    ) -> None:
        ph = "%s" if self.is_postgres else "?"
        with self.connect() as conn:
            conn.execute(
                f"""
                UPDATE ad_campaigns
                SET status = 'published', telegram_message_id = {ph}, telegram_chat_id = {ph},
                    published_at = {ph}, delete_at = {ph}
                WHERE id = {ph}
                """,
                (telegram_message_id, telegram_chat_id, published_at, delete_at, campaign_id),
            )

    def mark_ad_campaign_deleted(self, campaign_id: int) -> None:
        ph = "%s" if self.is_postgres else "?"
        with self.connect() as conn:
            conn.execute(
                f"UPDATE ad_campaigns SET status = 'deleted', deleted_at = {ph} WHERE id = {ph}",
                (utc_now_iso(), campaign_id),
            )

    def ad_revenue_summary(self, channel_profile: str | None = None) -> dict[str, Any]:
        rows = self.list_ad_campaigns(channel_profile=channel_profile)
        sold = [r for r in rows if r["status"] in {"published", "deleted"}]
        scheduled = [r for r in rows if r["status"] == "scheduled"]
        earned = sum(int(r.get("price_uah") or 0) for r in sold)
        pipeline = sum(int(r.get("price_uah") or 0) for r in scheduled)
        avg_check = round(earned / len(sold)) if sold else 0
        return {
            "channel_profile": channel_profile or "all",
            "completed_campaigns": len(sold),
            "scheduled_campaigns": len(scheduled),
            "earned_uah": earned,
            "pipeline_uah": pipeline,
            "avg_check_uah": avg_check,
        }
