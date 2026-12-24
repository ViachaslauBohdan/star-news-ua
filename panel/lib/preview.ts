import type { ChannelId, PostFormat } from "./channels";

type Sample = {
  icon: string;
  headline: string;
  body: string[][];
  question: string;
  sourceFooter: string;
  brandFooter: string;
  fomoSuffix: string;
  hashtag: string;
  badge: string;
  entity: string;
};

export const SAMPLES: Record<ChannelId, Sample> = {
  stars: {
    icon: "🔥",
    headline: "Надя Дорофєєва показала, як проїхалась нічним Києвом після концерту",
    body: [
      ["Співачка поділилася кадрами з авто у своїх сторіс одразу після виступу та показала атмосферу столиці."],
      ["«Київ вночі має свою магію — дякую кожному, хто був сьогодні в залі»"],
    ],
    question: "Як вам такий формат живих сторіс від артистів — ближче до людей чи краще студійні фото?",
    sourceFooter: "Більше в джерелі: TSN Glamur · UA Stars News",
    brandFooter: "UA Stars News",
    fomoSuffix: " · підпишись, щоб дізнаватися першим",
    hashtag: "#соцмережі #DOROFEEVA",
    badge: "ЕКСКЛЮЗИВ",
    entity: "DOROFEEVA",
  },
  news: {
    icon: "🇺🇦",
    headline: "Кабмін ухвалив рішення про підвищення мінімальної зарплати з 1 січня",
    body: [["▪️ Мінімальна зарплата зросте до 8500 грн.", "▪️ Рішення ухвалили на засіданні уряду в середу."]],
    question: "",
    sourceFooter: "Більше в джерелі: Liga News · TOPNEWS UA",
    brandFooter: "TOPNEWS UA",
    fomoSuffix: "",
    hashtag: "#економіка",
    badge: "ЕКОНОМІКА",
    entity: "УКРАЇНА",
  },
};

const EMOJI_RE = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{2190}-\u{21FF}\u{25A0}-\u{25FF}\u{2300}-\u{23FF}\u{FE0F}\u{200D}]+/gu;

export function renderPreview(
  channel: ChannelId,
  opts: {
    format: PostFormat;
    emojis: boolean;
    hashtags: boolean;
    showQuestion: boolean;
    showFomoFooter: boolean;
    showExternalSource: boolean;
  },
): string {
  const s = SAMPLES[channel];
  let body = s.body;
  if (opts.format === "standard") body = body.length ? [[body[0][0]]] : [];
  if (opts.format === "short") body = [];

  const footer = opts.showExternalSource
    ? s.sourceFooter
    : `${s.brandFooter}${opts.showFomoFooter ? s.fomoSuffix : ""}`;

  const blocks = [`${s.icon} ${s.headline}`, ...body.map((lines) => lines.join("\n"))];
  if (opts.showQuestion && s.question) blocks.push(s.question);
  blocks.push(footer);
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
