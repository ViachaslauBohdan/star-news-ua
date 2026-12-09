"use server";

import { cookies } from "next/headers";
import { revalidatePath } from "next/cache";
import { SESSION_COOKIE, isValidSession } from "@/lib/auth";
import { CHANNELS, isChannelId, mergeConfig, type ChannelConfig } from "@/lib/channels";
import { saveChannelConfig } from "@/lib/db";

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
