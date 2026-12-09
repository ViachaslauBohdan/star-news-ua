// Single-password auth: the session cookie holds HMAC(PANEL_PASSWORD, "panel-session-v1").
// Changing PANEL_PASSWORD in Vercel logs every browser out. Uses Web Crypto so it runs in middleware.

export const SESSION_COOKIE = "panel_session";

async function hmacHex(secret: string, message: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message));
  return Array.from(new Uint8Array(sig), (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function expectedSessionToken(): Promise<string | null> {
  const password = process.env.PANEL_PASSWORD;
  if (!password) return null;
  return hmacHex(password, "panel-session-v1");
}

export function safeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export async function isValidSession(token: string | undefined): Promise<boolean> {
  const expected = await expectedSessionToken();
  return Boolean(token && expected && safeEqual(token, expected));
}
