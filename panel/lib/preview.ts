import type { ChannelId, PostFormat } from "./channels";

// Sample post per channel, laid out the way the bot's TelegramFormatter does it
// (app/services/formatter.py): headline, body blocks, footer, category hashtag.
type Sample = { icon: string; headline: string; body: string[][]; footer: string; hashtag: string };

const SAMPLES: Record<ChannelId, Sample> = {
  stars: {
    icon: "💔",
    headline: "Оля Полякова розповіла, як познайомилася з новим коханим",
    body: [
      ["Співачка зізналася, що роман почався на зйомках кліпу.", "Пара вже кілька місяців разом."],
      ["«Я не планувала нічого публічно розповідати»"],
    ],
    footer: "Більше в джерелі: TSN Glamur · UA Stars News",
    hashtag: "#стосунки",
  },
  news: {
    icon: "🇺🇦",
    headline: "Кабмін ухвалив рішення про підвищення мінімальної зарплати з 1 січня",
    body: [["▪️ Мінімальна зарплата зросте до 8500 грн.", "▪️ Рішення ухвалили на засіданні уряду в середу."]],
    footer: "Більше в джерелі: Liga News · TOPNEWS UA",
    hashtag: "#економіка",
  },
};

const EMOJI_RE = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{2190}-\u{21FF}\u{25A0}-\u{25FF}\u{2300}-\u{23FF}\u{FE0F}\u{200D}]+/gu;

export function renderPreview(
  channel: ChannelId,
  opts: { format: PostFormat; emojis: boolean; hashtags: boolean },
): string {
  const s = SAMPLES[channel];
  let body = s.body;
  if (opts.format === "standard") body = body.length ? [[body[0][0]]] : [];
  if (opts.format === "short") body = [];
  const blocks = [`${s.icon} ${s.headline}`, ...body.map((lines) => lines.join("\n")), s.footer];
  if (opts.hashtags) blocks.push(s.hashtag);
  let text = blocks.join("\n\n");
  if (!opts.emojis) {
    text = text
      .split("\n")
      .map((line) => line.replace(EMOJI_RE, "").replace(/\s{2,}/g, " ").trim())
      .join("\n");
  }
  return text;
}
