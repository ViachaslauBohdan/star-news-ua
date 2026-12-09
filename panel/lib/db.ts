import "server-only";
import postgres from "postgres";
import { CHANNELS, type ChannelConfig, type ChannelId } from "./channels";

const clients = new Map<ChannelId, postgres.Sql>();

export function sqlFor(channel: ChannelId): postgres.Sql {
  const existing = clients.get(channel);
  if (existing) return existing;
  const url = process.env[CHANNELS[channel].envVar];
  if (!url) throw new Error(`${CHANNELS[channel].envVar} is not set`);
  // prepare:false keeps it compatible with Supabase/pgbouncer transaction pooling.
  const sql = postgres(url, { max: 2, prepare: false, idle_timeout: 20, connect_timeout: 10 });
  clients.set(channel, sql);
  return sql;
}

export type SourceRow = {
  name: string;
  base_url: string;
  type: string;
  default_enabled: boolean;
  priority: number;
  last_status: string | null;
  last_fetched: number | null;
  last_relevant: number | null;
  last_queued: number | null;
  last_error: string | null;
  last_checked: string | null;
};

export type RecentPost = { published_at: string; category: string | null; published_text: string };

async function ensureSettingsTable(sql: postgres.Sql) {
  await sql`
    CREATE TABLE IF NOT EXISTS channel_settings (
      key TEXT PRIMARY KEY,
      value TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )`;
}

export async function loadChannel(channel: ChannelId) {
  const sql = sqlFor(channel);
  await ensureSettingsTable(sql);

  const [settingsRows, sources, metrics, posts, today] = await Promise.all([
    sql<{ value: string; updated_at: string }[]>`SELECT value, updated_at FROM channel_settings WHERE key = 'config'`,
    sql<{ name: string; base_url: string; type: string; enabled: boolean; priority: number }[]>`
      SELECT name, base_url, type, enabled, priority FROM sources ORDER BY priority DESC, name`,
    sql<{ source_name: string; status: string; fetched: number; relevant: number; queued: number; fetch_error: string; recorded_at: string }[]>`
      SELECT DISTINCT ON (source_name) source_name, status, fetched, relevant, queued, fetch_error, recorded_at
      FROM source_run_metrics
      ORDER BY source_name, recorded_at DESC`.catch(() => []),
    sql<RecentPost[]>`
      SELECT published_at, category, published_text FROM published_posts
      WHERE post_type = 'organic' ORDER BY id DESC LIMIT 5`.catch(() => []),
    sql<{ n: number }[]>`
      SELECT COUNT(*)::int AS n FROM published_posts
      WHERE post_type = 'organic' AND published_at >= ${new Date(Date.now() - 24 * 3600 * 1000).toISOString()}`.catch(
      () => [{ n: 0 }],
    ),
  ]);

  let saved: Partial<ChannelConfig> | null = null;
  try {
    saved = settingsRows[0] ? JSON.parse(settingsRows[0].value) : null;
  } catch {
    saved = null;
  }

  const byName = new Map(metrics.map((m) => [m.source_name, m]));
  const sourceRows: SourceRow[] = sources.map((s) => {
    const m = byName.get(s.name);
    return {
      name: s.name,
      base_url: s.base_url,
      type: s.type,
      default_enabled: s.enabled,
      priority: s.priority,
      last_status: m?.status ?? null,
      last_fetched: m?.fetched ?? null,
      last_relevant: m?.relevant ?? null,
      last_queued: m?.queued ?? null,
      last_error: m?.fetch_error || null,
      last_checked: m?.recorded_at ?? null,
    };
  });

  return {
    saved,
    savedAt: settingsRows[0]?.updated_at ?? null,
    sources: sourceRows,
    recentPosts: posts,
    postsLast24h: today[0]?.n ?? 0,
  };
}

export async function saveChannelConfig(channel: ChannelId, config: ChannelConfig) {
  const sql = sqlFor(channel);
  await ensureSettingsTable(sql);
  const value = JSON.stringify(config);
  const now = new Date().toISOString();
  await sql`
    INSERT INTO channel_settings (key, value, updated_at) VALUES ('config', ${value}, ${now})
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at`;
}
