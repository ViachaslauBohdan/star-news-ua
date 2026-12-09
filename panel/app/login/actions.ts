"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { SESSION_COOKIE, expectedSessionToken, safeEqual } from "@/lib/auth";

export async function login(_prev: string | null, formData: FormData): Promise<string | null> {
  const password = String(formData.get("password") ?? "");
  const expectedPassword = process.env.PANEL_PASSWORD;
  const token = await expectedSessionToken();
  if (!expectedPassword || !token) return "PANEL_PASSWORD не налаштовано у Vercel.";
  if (!safeEqual(password, expectedPassword)) return "Невірний пароль.";
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true,
    secure: true,
    sameSite: "lax",
    path: "/",
    maxAge: 60 * 60 * 24 * 30,
  });
  redirect("/stars");
}

export async function logout() {
  (await cookies()).delete(SESSION_COOKIE);
  redirect("/login");
}
