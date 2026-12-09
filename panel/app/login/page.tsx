"use client";

import { useActionState } from "react";
import { login } from "./actions";

export default function LoginPage() {
  const [error, action, pending] = useActionState(login, null);
  return (
    <main className="login">
      <form action={action} className="card login-card">
        <h1>Панель каналів</h1>
        <p className="muted">UA Stars · TOPNEWS UA</p>
        <label className="field">
          <span>Пароль</span>
          <input type="password" name="password" autoFocus required autoComplete="current-password" />
        </label>
        {error && <p className="error">{error}</p>}
        <button type="submit" className="btn primary" disabled={pending}>
          {pending ? "Вхід…" : "Увійти"}
        </button>
      </form>
    </main>
  );
}
