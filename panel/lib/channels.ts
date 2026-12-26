export type ChannelId = "stars" | "news";
export type PostFormat = "detailed" | "standard" | "short";
export type TelegramMediaMode = "album" | "cover" | "raw" | "none";
export type InstagramFormat = "carousel" | "card_reels" | "card" | "reels";

export type ChannelConfig = {
  paused: boolean;
  post_format: PostFormat;
  post_emojis: boolean;
  category_hashtags: boolean;
  show_engagement_question: boolean;
  show_fomo_footer: boolean;
  show_external_source_link: boolean;
  telegram_media_mode: TelegramMediaMode;
  telegram_album_max_photos: number;
  cover_brand_label: string;
  cover_show_badges: boolean;
  require_proof_photo_for_visual_posts: boolean;
  min_body_chars: number;
  daily_polls_cap: number;
  min_post_interval_minutes: number;
  urgent_post_interval_minutes: number;
  max_item_age_hours: number;
  quiet_hours_enabled: boolean;
  stars_require_tracked_entity: boolean;
  instagram_enabled: boolean;
  instagram_format: InstagramFormat;
  instagram_daily_cap: number;
  instagram_min_interval_minutes: number;
  youtube_shorts_enabled: boolean;
  tiktok_mirror_enabled: boolean;
  short_video_daily_cap: number;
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
  show_engagement_question: true,
  show_fomo_footer: true,
  show_external_source_link: false,
  telegram_media_mode: "album" as TelegramMediaMode,
  telegram_album_max_photos: 3,
  cover_brand_label: "@zirki_ua",
  cover_show_badges: false,
  require_proof_photo_for_visual_posts: true,
  min_body_chars: 60,
  daily_polls_cap: 2,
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
      min_post_interval_minutes: 40,
      urgent_post_interval_minutes: 10,
      max_item_age_hours: 8,
      stars_require_tracked_entity: true,
      instagram_enabled: true,
      instagram_format: "carousel",
      instagram_daily_cap: 3,
      instagram_min_interval_minutes: 180,
      youtube_shorts_enabled: false,
      tiktok_mirror_enabled: false,
      short_video_daily_cap: 3,
    },
  },
  news: {
    id: "news",
    title: "TOPNEWS UA",
    handle: "@topnewsuaUKR",
    envVar: "DATABASE_URL_NEWS",
    defaults: {
      ...base,
      cover_brand_label: "@topnewsuaUKR",
      show_external_source_link: true,
      show_engagement_question: false,
      show_fomo_footer: false,
      telegram_media_mode: "raw",
      require_proof_photo_for_visual_posts: false,
      min_body_chars: 0,
      daily_polls_cap: 0,
      min_post_interval_minutes: 10,
      urgent_post_interval_minutes: 2,
      max_item_age_hours: 2,
      stars_require_tracked_entity: true,
      instagram_enabled: false,
      instagram_format: "card",
      instagram_daily_cap: 0,
      instagram_min_interval_minutes: 30,
      youtube_shorts_enabled: false,
      tiktok_mirror_enabled: false,
      short_video_daily_cap: 0,
    },
  },
};

export function isChannelId(value: string): value is ChannelId {
  return value === "stars" || value === "news";
}

export const FORMAT_LABELS: Record<PostFormat, { title: string; hint: string }> = {
  detailed: { title: "Повний", hint: "Заголовок, факти, цитата, підпис" },
  standard: { title: "Стандартний", hint: "Заголовок і один головний факт" },
  short: { title: "Короткий", hint: "Тільки заголовок і підпис" },
};

export const TELEGRAM_MEDIA_LABELS: Record<TelegramMediaMode, { title: string; hint: string }> = {
  album: { title: "Альбом (Варіант 2)", hint: "Обложка + 1–2 фото суті зі статті" },
  cover: { title: "1 обложка", hint: "Фірмова картка із заголовком" },
  raw: { title: "Оригінал фото", hint: "Чисте фото без тексту зверху" },
  none: { title: "Без фото", hint: "Тільки текст" },
};

export const INSTAGRAM_FORMAT_LABELS: Record<InstagramFormat, { title: string; hint: string }> = {
  carousel: { title: "Карусель (Варіант 2)", hint: "Обложка + реальні фото суті" },
  card_reels: { title: "Розумний (Reels + 1 фото)", hint: "Reels на хіти, інакше 1 обложка" },
  card: { title: "1 обложка", hint: "Тільки одна фірмова картка" },
  reels: { title: "Тільки Reels", hint: "Відео-ролики 7–12 сек" },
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
  const tgMedia = s.telegram_media_mode && s.telegram_media_mode in TELEGRAM_MEDIA_LABELS ? s.telegram_media_mode : d.telegram_media_mode;
  const igFormat = s.instagram_format && s.instagram_format in INSTAGRAM_FORMAT_LABELS ? s.instagram_format : d.instagram_format;
  const brand = typeof s.cover_brand_label === "string" && s.cover_brand_label.trim() ? s.cover_brand_label.trim().slice(0, 32) : d.cover_brand_label;
  return {
    paused: bool(s.paused, d.paused),
    post_format: format,
    post_emojis: bool(s.post_emojis, d.post_emojis),
    category_hashtags: bool(s.category_hashtags, d.category_hashtags),
    show_engagement_question: bool(s.show_engagement_question, d.show_engagement_question),
    show_fomo_footer: bool(s.show_fomo_footer, d.show_fomo_footer),
    show_external_source_link: bool(s.show_external_source_link, d.show_external_source_link),
    telegram_media_mode: tgMedia,
    telegram_album_max_photos: clampInt(s.telegram_album_max_photos, d.telegram_album_max_photos, 1, 5),
    cover_brand_label: brand,
    cover_show_badges: bool(s.cover_show_badges, d.cover_show_badges),
    require_proof_photo_for_visual_posts: bool(s.require_proof_photo_for_visual_posts, d.require_proof_photo_for_visual_posts),
    min_body_chars: clampInt(s.min_body_chars, d.min_body_chars, 0, 300),
    daily_polls_cap: clampInt(s.daily_polls_cap, d.daily_polls_cap, 0, 5),
    min_post_interval_minutes: clampInt(s.min_post_interval_minutes, d.min_post_interval_minutes, 0, 1440),
    urgent_post_interval_minutes: clampInt(s.urgent_post_interval_minutes, d.urgent_post_interval_minutes, 0, 1440),
    max_item_age_hours: clampInt(s.max_item_age_hours, d.max_item_age_hours, 1, 72),
    quiet_hours_enabled: bool(s.quiet_hours_enabled, d.quiet_hours_enabled),
    stars_require_tracked_entity: bool(s.stars_require_tracked_entity, d.stars_require_tracked_entity),
    instagram_enabled: bool(s.instagram_enabled, d.instagram_enabled),
    instagram_format: igFormat,
    instagram_daily_cap: clampInt(s.instagram_daily_cap, d.instagram_daily_cap, 0, 20),
    instagram_min_interval_minutes: clampInt(s.instagram_min_interval_minutes, d.instagram_min_interval_minutes, 0, 1440),
    youtube_shorts_enabled: bool(s.youtube_shorts_enabled, d.youtube_shorts_enabled),
    tiktok_mirror_enabled: bool(s.tiktok_mirror_enabled, d.tiktok_mirror_enabled),
    short_video_daily_cap: clampInt(s.short_video_daily_cap, d.short_video_daily_cap, 0, 20),
    sources: s.sources && typeof s.sources === "object" ? { ...s.sources } : {},
  };
}
