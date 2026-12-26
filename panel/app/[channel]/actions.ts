"use server";

import { cookies } from "next/headers";
import { revalidatePath } from "next/cache";
import { SESSION_COOKIE, isValidSession } from "@/lib/auth";
import { CHANNELS, isChannelId, mergeConfig, type ChannelConfig } from "@/lib/channels";
import { cancelAdCampaign, createAdCampaign, saveChannelConfig, type NewAdInput } from "@/lib/db";

export type SaveResult = { ok: boolean; message: string; at?: string };

export async function saveSettings(channelId: string, config: ChannelConfig): Promise<SaveResult> {
  // Server actions are public endpoints: re-check the session here, not only in middleware.
  if (!(await isValidSession((await cookies()).get(SESSION_COOKIE)?.value))) {
    return { ok: false, message: "Сесія завершилась, увійдіть знову." };
  }
  if (!isChannelId(channelId)) return { ok: false, message: "Невідомий канал." };
  const channel = CHANNELS[channelId];
  const clean = mergeConfig(channel, config);
  clean.sources = Object.fromEntries(
    Object.entries(config.sources ?? {}).filter(([name, v]) => typeof name === "string" && typeof v === "boolean"),
  );
  try {
    await saveChannelConfig(channelId, clean);
  } catch (error) {
    return { ok: false, message: `Не вдалося зберегти: ${(error as Error).message}` };
  }
  revalidatePath(`/${channelId}`);
  return { ok: true, message: "Збережено. Бот застосує зміни під час наступного запуску (до 5 хв).", at: new Date().toISOString() };
}

export async function scheduleAd(channelId: string, input: NewAdInput): Promise<SaveResult> {
  if (!(await isValidSession((await cookies()).get(SESSION_COOKIE)?.value))) {
    return { ok: false, message: "Сесія завершилась, увійдіть знову." };
  }
  if (!isChannelId(channelId)) return { ok: false, message: "Невідомий канал." };
  const advertiser = (input.advertiser || "").trim();
  const textHtml = (input.text_html || "").trim();
  const price = Number(input.price_uah);
  if (!advertiser || !textHtml) {
    return { ok: false, message: "Вкажіть рекламодавця та текст рекламного поста." };
  }
  if (!Number.isFinite(price) || price < 0) {
    return { ok: false, message: "Некоректна сума в грн." };
  }
  const scheduledDate = input.scheduled_at ? new Date(input.scheduled_at) : new Date();
  if (Number.isNaN(scheduledDate.getTime())) {
    return { ok: false, message: "Некоректна дата публікації." };
  }
  try {
    await createAdCampaign(channelId, {
      advertiser: advertiser.slice(0, 120),
      format_type: input.format_type === "2/48" || input.format_type === "permanent" ? input.format_type : "1/24",
      price_uah: Math.round(price),
      scheduled_at: scheduledDate.toISOString(),
      text_html: textHtml.slice(0, 3800),
      cta_label: input.cta_label?.trim() || undefined,
      cta_url: input.cta_url?.trim() || undefined,
      image_url: input.image_url?.trim() || undefined,
    });
  } catch (error) {
    return { ok: false, message: `Помилка бронювання: ${(error as Error).message}` };
  }
  revalidatePath(`/${channelId}`);
  return { ok: true, message: "Рекламу заброньовано! Бот автоматично опублікує, утримає ТОП і видалить за таймером." };
}

export async function cancelAd(channelId: string, id: number): Promise<SaveResult> {
  if (!(await isValidSession((await cookies()).get(SESSION_COOKIE)?.value))) {
    return { ok: false, message: "Сесія завершилась, увійдіть знову." };
  }
  if (!isChannelId(channelId)) return { ok: false, message: "Невідомий канал." };
  try {
    await cancelAdCampaign(channelId, id);
  } catch (error) {
    return { ok: false, message: `Не вдалося скасувати: ${(error as Error).message}` };
  }
  revalidatePath(`/${channelId}`);
  return { ok: true, message: "Бронювання скасовано." };
}
