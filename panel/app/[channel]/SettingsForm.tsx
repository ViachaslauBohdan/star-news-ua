"use client";

import { useMemo, useState, useTransition } from "react";
import {
  FORMAT_LABELS,
  INSTAGRAM_FORMAT_LABELS,
  TELEGRAM_MEDIA_LABELS,
  type ChannelConfig,
  type ChannelId,
  type InstagramFormat,
  type PostFormat,
  type TelegramMediaMode,
} from "@/lib/channels";
import type { RecentPost, SourceRow } from "@/lib/db";
import { SAMPLES, renderPreview } from "@/lib/preview";
import { saveSettings, type SaveResult } from "./actions";

type Props = {
  channelId: ChannelId;
  initial: ChannelConfig;
  defaults: ChannelConfig;
  sources: SourceRow[];
  savedAt: string | null;
  recentPosts: RecentPost[];
};

const SOURCE_TYPE_LABELS: Record<string, string> = {
  rss: "RSS",
  html: "Сайт",
  news_html: "Сайт",
  ticket_html: "Афіша",
  telegram_public: "Telegram",
  social_instagram: "Instagram",
  social_tiktok: "TikTok",
  social_youtube: "YouTube",
};

function formatTime(iso: string | null) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("uk-UA", { timeZone: "Europe/Kyiv", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function stripHtml(text: string) {
  return text.replace(/<[^>]+>/g, "").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"');
}

export default function SettingsForm({ channelId, initial, defaults, sources, savedAt, recentPosts }: Props) {
  const [config, setConfig] = useState<ChannelConfig>(initial);
  const [baseline, setBaseline] = useState(JSON.stringify(initial));
  const [result, setResult] = useState<SaveResult | null>(null);
  const [filter, setFilter] = useState("");
  const [pending, startTransition] = useTransition();

  const dirty = JSON.stringify(config) !== baseline;
  const set = <K extends keyof ChannelConfig>(key: K, value: ChannelConfig[K]) => {
    setConfig((c) => ({ ...c, [key]: value }));
    setResult(null);
  };

  const isSourceOn = (s: SourceRow) => config.sources[s.name] ?? s.default_enabled;
  const toggleSource = (s: SourceRow) => {
    const next = { ...config.sources };
    const value = !isSourceOn(s);
    if (value === s.default_enabled) delete next[s.name];
    else next[s.name] = value;
    set("sources", next);
  };

  const visibleSources = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return q ? sources.filter((s) => s.name.toLowerCase().includes(q) || s.base_url.toLowerCase().includes(q)) : sources;
  }, [filter, sources]);
  const enabledCount = sources.filter(isSourceOn).length;
  // Group by the bot's own default (not the live toggle) so rows don't jump while clicking.
  const mainSources = visibleSources.filter((s) => s.default_enabled);
  const otherSources = visibleSources.filter((s) => !s.default_enabled);

  const renderSource = (s: SourceRow) => {
    const on = isSourceOn(s);
    const overridden = s.name in config.sources;
    return (
      <li key={s.name} className={on ? "" : "off"}>
        <label className="source">
          <input type="checkbox" checked={on} onChange={() => toggleSource(s)} />
          <span className="source-main">
            <span className="source-name">
              {s.name}
              {overridden && <em className="badge">змінено</em>}
            </span>
            <span className="muted small">
              {SOURCE_TYPE_LABELS[s.type] ?? s.type} · {s.base_url.replace(/^https?:\/\//, "")}
            </span>
          </span>
          <SourceHealth s={s} />
        </label>
      </li>
    );
  };

  const preview = renderPreview(channelId, {
    format: config.post_format,
    emojis: config.post_emojis,
    hashtags: config.category_hashtags,
    showQuestion: config.show_engagement_question,
    showFomoFooter: config.show_fomo_footer,
    showExternalSource: config.show_external_source_link,
  });
  const sample = SAMPLES[channelId];

  const save = () =>
    startTransition(async () => {
      const r = await saveSettings(channelId, config);
      setResult(r);
      if (r.ok) setBaseline(JSON.stringify(config));
    });

  return (
    <div className="layout">
      <div className="col">
        <section className="card">
          <div className="row between">
            <div>
              <h2>Публікація</h2>
              <p className="muted">{config.paused ? "Бот збирає новини, але не публікує." : "Бот публікує автоматично."}</p>
            </div>
            <Switch checked={!config.paused} onChange={(v) => set("paused", !v)} label="Публікувати" />
          </div>
        </section>

        <section className="card">
          <h2>Картинка і візуал поста</h2>
          <div className="formats formats-2" role="radiogroup" aria-label="Режим картинки в Telegram">
            {(Object.keys(TELEGRAM_MEDIA_LABELS) as TelegramMediaMode[]).map((m) => (
              <button
                key={m}
                type="button"
                role="radio"
                aria-checked={config.telegram_media_mode === m}
                className={config.telegram_media_mode === m ? "format active" : "format"}
                onClick={() => set("telegram_media_mode", m)}
              >
                <strong>{TELEGRAM_MEDIA_LABELS[m].title}</strong>
                <span>{TELEGRAM_MEDIA_LABELS[m].hint}</span>
              </button>
            ))}
          </div>
          {(config.telegram_media_mode === "album" || config.telegram_media_mode === "cover") && (
            <div className="grid2" style={{ marginTop: 12 }}>
              <label className="field">
                <span>Верхній бренд на обложці</span>
                <input
                  type="text"
                  maxLength={32}
                  value={config.cover_brand_label}
                  onChange={(e) => set("cover_brand_label", e.target.value)}
                />
                <span className="muted small">за замовчуванням {defaults.cover_brand_label}</span>
              </label>
              {config.telegram_media_mode === "album" && (
                <NumberField
                  label="Макс. фото в альбомі"
                  value={config.telegram_album_max_photos}
                  def={defaults.telegram_album_max_photos}
                  min={2}
                  max={5}
                  onChange={(v) => set("telegram_album_max_photos", v)}
                />
              )}
            </div>
          )}
          <div className="toggles">
            {(config.telegram_media_mode === "album" || config.telegram_media_mode === "cover") && (
              <Switch
                checked={config.cover_show_badges}
                onChange={(v) => set("cover_show_badges", v)}
                label="Показувати бейджи категорії та зірки на обложці"
              />
            )}
            <Switch
              checked={config.require_proof_photo_for_visual_posts}
              onChange={(v) => set("require_proof_photo_for_visual_posts", v)}
              label="Анти-пустушка: вимагати реальне фото суті для постів «показала / кадри»"
            />
          </div>
        </section>

        <section className="card">
          <h2>Що відображається в пості</h2>
          <div className="formats" role="radiogroup" aria-label="Формат поста">
            {(Object.keys(FORMAT_LABELS) as PostFormat[]).map((f) => (
              <button
                key={f}
                type="button"
                role="radio"
                aria-checked={config.post_format === f}
                className={config.post_format === f ? "format active" : "format"}
                onClick={() => set("post_format", f)}
              >
                <strong>{FORMAT_LABELS[f].title}</strong>
                <span>{FORMAT_LABELS[f].hint}</span>
              </button>
            ))}
          </div>
          <div className="toggles">
            <Switch checked={config.category_hashtags} onChange={(v) => set("category_hashtags", v)} label="Хештеги категорії та зірки" />
            <Switch checked={config.post_emojis} onChange={(v) => set("post_emojis", v)} label="Іконки (емодзі)" />
            <Switch checked={config.show_engagement_question} onChange={(v) => set("show_engagement_question", v)} label="Дискусійне питання в кінці поста" />
            <Switch checked={config.show_fomo_footer} onChange={(v) => set("show_fomo_footer", v)} label="FOMO-підпис («підпишись, щоб дізнаватися першим»)" />
            <Switch checked={config.show_external_source_link} onChange={(v) => set("show_external_source_link", v)} label="Показувати посилання на зовнішній сайт-джерело" />
          </div>
          <div className="grid2" style={{ marginTop: 12 }}>
            <NumberField
              label="Мін. довжина тексту (анти-пустушка)"
              value={config.min_body_chars}
              def={defaults.min_body_chars}
              min={0}
              max={300}
              onChange={(v) => set("min_body_chars", v)}
            />
            {channelId === "stars" && (
              <NumberField
                label="Нативних опитувань / день"
                value={config.daily_polls_cap}
                def={defaults.daily_polls_cap}
                min={0}
                max={5}
                onChange={(v) => set("daily_polls_cap", v)}
              />
            )}
          </div>
          <div className="preview-wrap">
            <span className="muted small">Живий попередній перегляд поста</span>
            <div className="tg-mockup">
              {config.telegram_media_mode !== "none" && (
                <div className={config.telegram_media_mode === "album" ? "mockup-album" : "mockup-single"}>
                  <div className={config.telegram_media_mode === "raw" ? "mockup-cover raw" : "mockup-cover"}>
                    {(config.telegram_media_mode === "album" || config.telegram_media_mode === "cover") && (
                      <>
                        <div className="mockup-chip">🇺🇦 {config.cover_brand_label || "@zirki_ua"}</div>
                        <div className="mockup-bottom">
                          {config.cover_show_badges && (
                            <div className="mockup-pills">
                              <span className="pill-gold">{sample.badge}</span>
                              <span className="pill-blue">{sample.entity}</span>
                            </div>
                          )}
                          <div className="mockup-headline">{sample.headline}</div>
                        </div>
                      </>
                    )}
                    {config.telegram_media_mode === "raw" && <div className="mockup-raw-label">Оригінальне фото без тексту</div>}
                  </div>
                  {config.telegram_media_mode === "album" && (
                    <div className="mockup-extras">
                      {Array.from({ length: Math.max(1, config.telegram_album_max_photos - 1) }).map((_, idx) => (
                        <div key={idx} className="mockup-extra-tile">
                          <span>Фото {idx + 2}</span>
                          <small>Реальний кадр / скрін сторіс зі статті</small>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
              <pre className="preview">{preview}</pre>
            </div>
          </div>
        </section>

        <section className="card">
          <h2>Темп і свіжість</h2>
          <div className="grid2">
            <NumberField
              label="Пауза між постами, хв"
              value={config.min_post_interval_minutes}
              def={defaults.min_post_interval_minutes}
              min={0}
              max={1440}
              onChange={(v) => set("min_post_interval_minutes", v)}
            />
            <NumberField
              label="Пауза для термінових, хв"
              value={config.urgent_post_interval_minutes}
              def={defaults.urgent_post_interval_minutes}
              min={0}
              max={1440}
              onChange={(v) => set("urgent_post_interval_minutes", v)}
            />
            <NumberField
              label="Новини не старші за, год"
              value={config.max_item_age_hours}
              def={defaults.max_item_age_hours}
              min={1}
              max={72}
              onChange={(v) => set("max_item_age_hours", v)}
            />
          </div>
          <div className="toggles">
            <Switch
              checked={config.quiet_hours_enabled}
              onChange={(v) => set("quiet_hours_enabled", v)}
              label="Тихі години 23:00–07:00 (лише екстрені)"
            />
            {channelId === "stars" && (
              <Switch
                checked={!config.stars_require_tracked_entity}
                onChange={(v) => set("stars_require_tracked_entity", !v)}
                label="Усі зірки, не лише зі списку 80 артистів"
              />
            )}
          </div>
        </section>

        {channelId === "stars" && (
          <section className="card">
            <div className="row between">
              <div>
                <h2>Instagram (@zirkiua)</h2>
                <p className="muted">Автоматичний репост найкращих постів з обложкою, фото суті та FOMO-переливом у Telegram.</p>
              </div>
              <Switch checked={config.instagram_enabled} onChange={(v) => set("instagram_enabled", v)} label="Дублювати" />
            </div>
            <div className="formats formats-2" role="radiogroup" aria-label="Формат Instagram" style={{ marginTop: 12 }}>
              {(Object.keys(INSTAGRAM_FORMAT_LABELS) as InstagramFormat[]).map((f) => (
                <button
                  key={f}
                  type="button"
                  role="radio"
                  aria-checked={config.instagram_format === f}
                  className={config.instagram_format === f ? "format active" : "format"}
                  onClick={() => set("instagram_format", f)}
                >
                  <strong>{INSTAGRAM_FORMAT_LABELS[f].title}</strong>
                  <span>{INSTAGRAM_FORMAT_LABELS[f].hint}</span>
                </button>
              ))}
            </div>
            <div className="grid2" style={{ marginTop: 12 }}>
              <NumberField
                label="Макс. постів / день"
                value={config.instagram_daily_cap}
                def={defaults.instagram_daily_cap}
                min={0}
                max={20}
                onChange={(v) => set("instagram_daily_cap", v)}
              />
              <NumberField
                label="Не частіше ніж раз на, хв"
                value={config.instagram_min_interval_minutes}
                def={defaults.instagram_min_interval_minutes}
                min={0}
                max={1440}
                onChange={(v) => set("instagram_min_interval_minutes", v)}
              />
            </div>
            <div className="toggles" style={{ marginTop: 14 }}>
              <Switch
                checked={config.youtube_shorts_enabled}
                onChange={(v) => set("youtube_shorts_enabled", v)}
                label="Дублювати 9:16 відео у YouTube Shorts (потрібні YOUTUBE_* секрети)"
              />
              <Switch
                checked={config.tiktok_mirror_enabled}
                onChange={(v) => set("tiktok_mirror_enabled", v)}
                label="Відправляти 9:16 відео в TikTok через webhook (n8n / Blotato / Upload-Post)"
              />
            </div>
            {(config.youtube_shorts_enabled || config.tiktok_mirror_enabled) && (
              <div className="grid2" style={{ marginTop: 12 }}>
                <NumberField
                  label="Макс. Shorts / TikTok на день"
                  value={config.short_video_daily_cap}
                  def={defaults.short_video_daily_cap}
                  min={0}
                  max={20}
                  onChange={(v) => set("short_video_daily_cap", v)}
                />
              </div>
            )}
          </section>
        )}

        {recentPosts.length > 0 && (
          <section className="card">
            <h2>Останні пости</h2>
            <ul className="posts">
              {recentPosts.map((p, i) => (
                <li key={i}>
                  <span className="muted small">
                    {formatTime(p.published_at)} · {p.category ?? "—"}
                  </span>
                  <p>{stripHtml(p.published_text).split("\n")[0]}</p>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <div className="col">
        <section className="card">
          <div className="row between">
            <h2>Сайти-джерела</h2>
            <span className="muted">
              {enabledCount} з {sources.length} увімкнено
            </span>
          </div>
          <input
            className="search"
            placeholder="Пошук джерела…"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            aria-label="Пошук джерела"
          />
          <ul className="sources">{mainSources.map(renderSource)}</ul>
          {otherSources.length > 0 && (
            <details className="more-sources" open={filter.trim().length > 0}>
              <summary>Інші джерела, вимкнені за замовчуванням ({otherSources.length})</summary>
              <ul className="sources">{otherSources.map(renderSource)}</ul>
            </details>
          )}
        </section>
      </div>

      <div className={dirty || result ? "savebar show" : "savebar"}>
        <span className={result ? (result.ok ? "ok" : "error") : "muted"}>
          {result ? result.message : dirty ? "Є незбережені зміни" : `Збережено: ${formatTime(savedAt)}`}
        </span>
        <div className="row">
          {dirty && (
            <button
              type="button"
              className="btn ghost"
              onClick={() => {
                setConfig(JSON.parse(baseline));
                setResult(null);
              }}
            >
              Скасувати
            </button>
          )}
          <button type="button" className="btn primary" onClick={save} disabled={!dirty || pending}>
            {pending ? "Збереження…" : "Зберегти"}
          </button>
        </div>
      </div>
    </div>
  );
}

// Access status from the bot's last fetch of this source (source_run_metrics.fetch_error).
function accessStatus(s: SourceRow): { code: string; text: string; tone: "ok" | "bad" | "warn" | "muted" } {
  if (!s.last_checked) return { code: "—", text: "ще не перевірено", tone: "muted" };
  const err = (s.last_error || "").trim();
  if (!err) return { code: "200", text: "пропускає", tone: "ok" };
  const code = err.match(/\b([1-5]\d\d)\b/)?.[1];
  if (code === "401" || code === "403" || code === "429" || code === "451")
    return { code, text: code === "429" ? "обмежує (забагато запитів)" : "блокує", tone: "bad" };
  if (code === "404" || code === "410") return { code, text: "сторінку не знайдено", tone: "warn" };
  if (code && code.startsWith("5")) return { code, text: "помилка сайту", tone: "warn" };
  if (/timed? ?out|timeout/i.test(err)) return { code: "—", text: "не відповідає", tone: "warn" };
  if (/ssl|certificate/i.test(err)) return { code: "—", text: "помилка SSL", tone: "warn" };
  if (/resolve|name or service|nodename|connection/i.test(err)) return { code: "—", text: "недоступний", tone: "warn" };
  return { code: code ?? "—", text: "помилка", tone: "warn" };
}

function SourceHealth({ s }: { s: SourceRow }) {
  const a = accessStatus(s);
  const title = [s.last_error, s.last_checked ? `Перевірено ${formatTime(s.last_checked)}` : ""].filter(Boolean).join("\n");
  return (
    <span className="health small" title={title}>
      <span className={`status ${a.tone}`}>
        {a.code !== "—" && <b>{a.code}</b>} {a.text}
      </span>
      {a.tone === "ok" && (
        <span className="muted">
          {s.last_fetched ?? 0} знайдено · {s.last_relevant ?? 0} по темі
        </span>
      )}
    </span>
  );
}

function Switch({ checked, onChange, label }: { checked: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <label className="switch">
      <input type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="track" aria-hidden />
      <span>{label}</span>
    </label>
  );
}

function NumberField(props: {
  label: string;
  value: number;
  def: number;
  min: number;
  max: number;
  onChange: (v: number) => void;
}) {
  return (
    <label className="field">
      <span>{props.label}</span>
      <input
        type="number"
        inputMode="numeric"
        min={props.min}
        max={props.max}
        value={props.value}
        onChange={(e) => {
          const n = Math.round(Number(e.target.value));
          if (Number.isFinite(n)) props.onChange(Math.min(props.max, Math.max(props.min, n)));
        }}
      />
      <span className="muted small">за замовчуванням {props.def}</span>
    </label>
  );
}
