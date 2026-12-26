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

export type AdCampaignRow = {
  id: number;
  advertiser: string;
  format_type: string;
  price_uah: number;
  scheduled_at: string;
  top_hold_minutes: number;
  delete_after_hours: number | null;
  status: string;
  published_at: string | null;
  delete_at: string | null;
  cta_url: string | null;
  text_html: string;
  mirror_to_instagram?: boolean;
};

export type CpaOffer = {
  id: string;
  title: string;
  text_html: string;
  cta_label: string;
  cta_url: string;
  image_url?: string;
  active: boolean;
};

export type CpaOffersConfig = {
  enabled: boolean;
  daily_cap: number;
  min_interval_hours: number;
  last_index?: number;
  offers: CpaOffer[];
};

export type PerformanceSummary = {
  updated_at?: string;
  account?: { username?: string; followers?: number; media_count?: number };
  totals?: { analyzed_posts?: number; likes?: number; shares?: number; saved?: number; reach?: number };
  boost_entities?: string[];
  insights_status?: string;
  insights_error?: string;
};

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

  const [settingsRows, perfRows, cpaRows, sources, metrics, posts, today, adsRows, organicTotalRows] = await Promise.all([
    sql<{ value: string; updated_at: string }[]>`SELECT value, updated_at FROM channel_settings WHERE key = 'config'`,
    sql<{ value: string }[]>`SELECT value FROM channel_settings WHERE key = 'performance_context'`.catch(() => []),
    sql<{ value: string }[]>`SELECT value FROM channel_settings WHERE key = 'cpa_offers'`.catch(() => []),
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
    sql<AdCampaignRow[]>`
      SELECT id, advertiser, format_type, price_uah, scheduled_at, top_hold_minutes,
             delete_after_hours, status, published_at, delete_at, cta_url, text_html
      FROM ad_campaigns
      WHERE channel_profile = ${channel}
      ORDER BY id DESC
      LIMIT 15`.catch(() => []),
    sql<{ n: number }[]>`
      SELECT COUNT(*)::int AS n FROM published_posts WHERE post_type = 'organic'`.catch(() => [{ n: 0 }]),
  ]);

  let saved: Partial<ChannelConfig> | null = null;
  try {
    saved = settingsRows[0] ? JSON.parse(settingsRows[0].value) : null;
  } catch {
    saved = null;
  }
  let performance: PerformanceSummary | null = null;
  try {
    performance = perfRows[0] ? JSON.parse(perfRows[0].value) : null;
  } catch {
    performance = null;
  }
  let cpaOffers: CpaOffersConfig = { enabled: false, daily_cap: 1, min_interval_hours: 10, offers: [] };
  try {
    if (cpaRows[0]) {
      const parsed = JSON.parse(cpaRows[0].value);
      cpaOffers = {
        enabled: Boolean(parsed.enabled),
        daily_cap: Number(parsed.daily_cap) || 1,
        min_interval_hours: Number(parsed.min_interval_hours) || 10,
        last_index: typeof parsed.last_index === "number" ? parsed.last_index : undefined,
        offers: Array.isArray(parsed.offers) ? parsed.offers : [],
      };
    }
  } catch {
    // keep default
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
    organicTotal: organicTotalRows[0]?.n ?? 0,
    ads: adsRows,
    performance,
    cpaOffers,
  };
}

export type NewAdInput = {
  advertiser: string;
  format_type: "1/24" | "2/48" | "permanent";
  price_uah: number;
  scheduled_at: string;
  text_html: string;
  cta_label?: string;
  cta_url?: string;
  image_url?: string;
  mirror_to_instagram?: boolean;
};

export async function createAdCampaign(channel: ChannelId, input: NewAdInput) {
  const sql = sqlFor(channel);
  const topHold = input.format_type === "2/48" ? 120 : 60;
  const deleteAfter = input.format_type === "1/24" ? 24 : input.format_type === "2/48" ? 48 : null;
  const now = new Date().toISOString();
  await sql`ALTER TABLE ad_campaigns ADD COLUMN IF NOT EXISTS mirror_to_instagram BOOLEAN NOT NULL DEFAULT FALSE`.catch(
    () => {},
  );
  await sql`
    INSERT INTO ad_campaigns (
      channel_profile, advertiser, format_type, text_html, image_url,
      cta_label, cta_url, price_uah, scheduled_at, top_hold_minutes,
      delete_after_hours, status, mirror_to_instagram, created_at
    ) VALUES (
      ${channel}, ${input.advertiser}, ${input.format_type}, ${input.text_html},
      ${input.image_url || null}, ${input.cta_label || null}, ${input.cta_url || null},
      ${input.price_uah}, ${input.scheduled_at}, ${topHold}, ${deleteAfter},
      'scheduled', ${Boolean(input.mirror_to_instagram)}, ${now}
    )`;
}

export async function saveCpaOffers(channel: ChannelId, cfg: CpaOffersConfig) {
  const sql = sqlFor(channel);
  await ensureSettingsTable(sql);
  const value = JSON.stringify(cfg);
  const now = new Date().toISOString();
  await sql`
    INSERT INTO channel_settings (key, value, updated_at) VALUES ('cpa_offers', ${value}, ${now})
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at`;
}

export async function cancelAdCampaign(channel: ChannelId, id: number) {
  const sql = sqlFor(channel);
  await sql`
    UPDATE ad_campaigns
    SET status = 'cancelled'
    WHERE id = ${id} AND channel_profile = ${channel} AND status = 'scheduled'`;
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
