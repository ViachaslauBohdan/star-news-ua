export type ChannelId = "stars" | "news";
export type PostFormat = "detailed" | "standard" | "short";

export type ChannelConfig = {
  paused: boolean;
  post_format: PostFormat;
  post_emojis: boolean;
  category_hashtags: boolean;
  min_post_interval_minutes: number;
  urgent_post_interval_minutes: number;
  max_item_age_hours: number;
  quiet_hours_enabled: boolean;
  stars_require_tracked_entity: boolean;
  instagram_enabled: boolean;
  instagram_min_interval_minutes: number;
  sources: Record<string, boolean>;
};

export type Channel = {
  id: ChannelId;
  title: string;
  handle: string;
  envVar: string;
  // Mirrors the workflow env in .github/workflows/cron.yml: what the bot does with no panel overrides.
  defaults: ChannelConfig;
};

const base = {
  paused: false,
  post_format: "detailed" as PostFormat,
  post_emojis: false,
  category_hashtags: true,
  quiet_hours_enabled: true,
  sources: {},
};

export const CHANNELS: Record<ChannelId, Channel> = {
  stars: {
    id: "stars",
    title: "UA Stars",
    handle: "@uastarsnews",
    envVar: "DATABASE_URL_STARS",
    defaults: {
      ...base,
      min_post_interval_minutes: 20,
      urgent_post_interval_minutes: 10,
      max_item_age_hours: 8,
      stars_require_tracked_entity: false,
      instagram_enabled: true,
      instagram_min_interval_minutes: 30,
    },
  },
  news: {
    id: "news",
    title: "TOPNEWS UA",
    handle: "@topnewsuaUKR",
    envVar: "DATABASE_URL_NEWS",
    defaults: {
      ...base,
      min_post_interval_minutes: 10,
      urgent_post_interval_minutes: 2,
      max_item_age_hours: 2,
      stars_require_tracked_entity: true,
      instagram_enabled: false,
      instagram_min_interval_minutes: 30,
    },
  },
};

export function isChannelId(value: string): value is ChannelId {
  return value === "stars" || value === "news";
}

export const FORMAT_LABELS: Record<PostFormat, { title: string; hint: string }> = {
  detailed: { title: "Повний", hint: "Заголовок, факти, цитата, джерело" },
  standard: { title: "Стандартний", hint: "Заголовок і один головний факт" },
  short: { title: "Короткий", hint: "Тільки заголовок і джерело" },
};

const clampInt = (value: unknown, fallback: number, low: number, high: number) => {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isInteger(n) && n >= low && n <= high ? n : fallback;
};

export function mergeConfig(channel: Channel, saved: Partial<ChannelConfig> | null): ChannelConfig {
  const d = channel.defaults;
  const s = saved ?? {};
  const bool = (v: unknown, fb: boolean) => (typeof v === "boolean" ? v : fb);
  const format = s.post_format && s.post_format in FORMAT_LABELS ? s.post_format : d.post_format;
  return {
    paused: bool(s.paused, d.paused),
    post_format: format,
    post_emojis: bool(s.post_emojis, d.post_emojis),
    category_hashtags: bool(s.category_hashtags, d.category_hashtags),
    min_post_interval_minutes: clampInt(s.min_post_interval_minutes, d.min_post_interval_minutes, 0, 1440),
    urgent_post_interval_minutes: clampInt(s.urgent_post_interval_minutes, d.urgent_post_interval_minutes, 0, 1440),
    max_item_age_hours: clampInt(s.max_item_age_hours, d.max_item_age_hours, 1, 72),
    quiet_hours_enabled: bool(s.quiet_hours_enabled, d.quiet_hours_enabled),
    stars_require_tracked_entity: bool(s.stars_require_tracked_entity, d.stars_require_tracked_entity),
    instagram_enabled: bool(s.instagram_enabled, d.instagram_enabled),
    instagram_min_interval_minutes: clampInt(s.instagram_min_interval_minutes, d.instagram_min_interval_minutes, 0, 1440),
    sources: s.sources && typeof s.sources === "object" ? { ...s.sources } : {},
  };
}
