"use client";

import { useState, useTransition } from "react";
import type { ChannelId } from "@/lib/channels";
import type { AdCampaignRow, PerformanceSummary } from "@/lib/db";
import { cancelAd, scheduleAd } from "./actions";

type Props = {
  channelId: ChannelId;
  channelTitle: string;
  channelHandle: string;
  organicTotal: number;
  ads: AdCampaignRow[];
  performance: PerformanceSummary | null;
};

const FORMAT_INFO = {
  "1/24": "1 год у топі / видалення через 24 год",
  "2/48": "2 год у топі / видалення через 48 год",
  permanent: "1 год у топі / без видалення",
} as const;

export default function AdManager({
  channelId,
  channelTitle,
  channelHandle,
  organicTotal,
  ads,
  performance,
}: Props) {
  const [advertiser, setAdvertiser] = useState("");
  const [formatType, setFormatType] = useState<"1/24" | "2/48" | "permanent">("1/24");
  const [priceUah, setPriceUah] = useState(1500);
  const [scheduledAt, setScheduledAt] = useState(() => {
    const d = new Date(Date.now() + 30 * 60 * 1000);
    d.setMinutes(d.getMinutes() - d.getTimezoneOffset());
    return d.toISOString().slice(0, 16);
  });
  const [textHtml, setTextHtml] = useState("");
  const [ctaLabel, setCtaLabel] = useState("");
  const [ctaUrl, setCtaUrl] = useState("");
  const [imageUrl, setImageUrl] = useState("");
  const [statusMsg, setStatusMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [pending, startTransition] = useTransition();

  const totalRevenue = ads
    .filter((a) => a.status === "published" || a.status === "deleted")
    .reduce((sum, a) => sum + (Number(a.price_uah) || 0), 0);
  const scheduledRevenue = ads
    .filter((a) => a.status === "scheduled")
    .reduce((sum, a) => sum + (Number(a.price_uah) || 0), 0);

  const mediaKitText = [
    `📊 Медіакіт: ${channelTitle} (${channelHandle})`,
    `• Органічних постів у стрічці: ${organicTotal}`,
    performance?.account?.followers
      ? `• Instagram @${performance.account.username || "zirkiua"}: ${performance.account.followers} підписників`
      : null,
    `• Формати розміщення:`,
    `  — 1/24 (1 год у топі, 24 год у стрічці)`,
    `  — 2/48 (2 год у топі, 48 год у стрічці)`,
    `  — Без видалення + крос-пост у Instagram`,
    `  — Пакет UA Stars (@uastarsnews) + TOPNEWS UA (@topnewsuaUKR) зі знижкою 20%`,
  ]
    .filter(Boolean)
    .join("\n");

  function copyMediaKit() {
    navigator.clipboard?.writeText(mediaKitText).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    });
  }

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setStatusMsg(null);
    startTransition(async () => {
      const res = await scheduleAd(channelId, {
        advertiser,
        format_type: formatType,
        price_uah: priceUah,
        scheduled_at: new Date(scheduledAt).toISOString(),
        text_html: textHtml,
        cta_label: ctaLabel,
        cta_url: ctaUrl,
        image_url: imageUrl,
      });
      setStatusMsg({ ok: res.ok, text: res.message });
      if (res.ok) {
        setAdvertiser("");
        setTextHtml("");
        setCtaLabel("");
        setCtaUrl("");
        setImageUrl("");
      }
    });
  }

  function onCancel(id: number) {
    setStatusMsg(null);
    startTransition(async () => {
      const res = await cancelAd(channelId, id);
      setStatusMsg({ ok: res.ok, text: res.message });
    });
  }

  return (
    <section className="card" style={{ marginBottom: 18 }}>
      <div className="row between" style={{ flexWrap: "wrap", gap: 10 }}>
        <div>
          <h2>💰 Монетизація, Реклама та Медіакіт</h2>
          <p className="muted small">
            Зароблено: <strong>{totalRevenue.toLocaleString("uk-UA")} грн</strong> · У черзі:{" "}
            <strong>{scheduledRevenue.toLocaleString("uk-UA")} грн</strong>
            {performance?.account?.followers != null && (
              <>
                {" "}
                · IG @{performance.account.username || "zirkiua"}:{" "}
                <strong>{performance.account.followers}</strong> підп.,{" "}
                <strong>{performance.totals?.likes ?? 0}</strong> лайків
              </>
            )}
          </p>
        </div>
        <button type="button" className="btn ghost" onClick={copyMediaKit}>
          {copied ? "✅ Медіакіт скопійовано" : "📋 Скопіювати медіакіт"}
        </button>
      </div>

      {performance?.insights_status === "missing_permission" && (
        <p className="error small" style={{ marginTop: 8 }}>
          ⚠️ Instagram Insights (shares/saved/reach) повернули 0 через брак права{" "}
          <code>instagram_manage_insights</code> у Meta Developers.
        </p>
      )}

      {performance?.boost_entities && performance.boost_entities.length > 0 && (
        <p className="muted small" style={{ marginTop: 6 }}>
          🔥 Топ-зірки за відгуком аудиторії: {performance.boost_entities.slice(0, 6).join(", ")}
        </p>
      )}

      <details style={{ marginTop: 14 }}>
        <summary style={{ cursor: "pointer", fontWeight: 600 }}>
          + Забронювати рекламний слот (авто-публікація + утримання ТОП + авто-видалення)
        </summary>
        <form onSubmit={onSubmit} style={{ marginTop: 12, display: "grid", gap: 10 }}>
          <div className="grid2">
            <label className="field">
              <span>Рекламодавець / бренд</span>
              <input
                className="search"
                required
                placeholder="Напр. Concert.ua / Revolut / Бренд"
                value={advertiser}
                onChange={(e) => setAdvertiser(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Ціна, грн</span>
              <input
                className="search"
                type="number"
                min={0}
                step={50}
                value={priceUah}
                onChange={(e) => setPriceUah(Number(e.target.value))}
              />
            </label>
            <label className="field">
              <span>Формат</span>
              <select
                className="search"
                value={formatType}
                onChange={(e) => setFormatType(e.target.value as "1/24" | "2/48" | "permanent")}
              >
                {(Object.keys(FORMAT_INFO) as Array<"1/24" | "2/48" | "permanent">).map((fmt) => (
                  <option key={fmt} value={fmt}>
                    {fmt} — {FORMAT_INFO[fmt]}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Дата і час публікації</span>
              <input
                className="search"
                type="datetime-local"
                value={scheduledAt}
                onChange={(e) => setScheduledAt(e.target.value)}
              />
            </label>
          </div>
          <label className="field">
            <span>Текст поста (підтримує HTML: &lt;b&gt;, &lt;a href=&quot;...&quot;&gt;)</span>
            <textarea
              className="search"
              rows={4}
              required
              placeholder="🔥 Текст рекламної інтеграції або афіші..."
              value={textHtml}
              onChange={(e) => setTextHtml(e.target.value)}
              style={{ resize: "vertical" }}
            />
          </label>
          <div className="grid2">
            <label className="field">
              <span>Текст кнопки (необов’язково)</span>
              <input
                className="search"
                placeholder="🎟 Купити квитки ↗️"
                value={ctaLabel}
                onChange={(e) => setCtaLabel(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Посилання кнопки (необов’язково)</span>
              <input
                className="search"
                type="url"
                placeholder="https://..."
                value={ctaUrl}
                onChange={(e) => setCtaUrl(e.target.value)}
              />
            </label>
          </div>
          <label className="field">
            <span>URL картинки (необов’язково)</span>
            <input
              className="search"
              type="url"
              placeholder="https://.../poster.jpg"
              value={imageUrl}
              onChange={(e) => setImageUrl(e.target.value)}
            />
          </label>
          <div className="row" style={{ gap: 10 }}>
            <button type="submit" className="btn" disabled={pending}>
              {pending ? "Бронюємо…" : "Забронювати рекламу"}
            </button>
            {statusMsg && <span className={statusMsg.ok ? "ok small" : "error small"}>{statusMsg.text}</span>}
          </div>
        </form>
      </details>

      {ads.length > 0 && (
        <div style={{ marginTop: 14 }}>
          <span className="muted small">Останні та заплановані кампанії ({ads.length})</span>
          <ul className="posts" style={{ marginTop: 6 }}>
            {ads.slice(0, 6).map((ad) => (
              <li key={ad.id} className="row between" style={{ gap: 8 }}>
                <div>
                  <strong>{ad.advertiser}</strong> · {ad.format_type} ·{" "}
                  <strong>{ad.price_uah} грн</strong>{" "}
                  <span className="muted small">
                    [{ad.status}] · {ad.scheduled_at.slice(0, 16).replace("T", " ")} UTC
                  </span>
                </div>
                {ad.status === "scheduled" && (
                  <button
                    type="button"
                    className="btn ghost"
                    disabled={pending}
                    onClick={() => onCancel(ad.id)}
                  >
                    Скасувати
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
