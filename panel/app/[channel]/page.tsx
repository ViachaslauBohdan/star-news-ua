import Link from "next/link";
import { notFound } from "next/navigation";
import { CHANNELS, isChannelId, mergeConfig } from "@/lib/channels";
import { loadChannel } from "@/lib/db";
import { logout } from "../login/actions";
import AdManager from "./AdManager";
import SettingsForm from "./SettingsForm";

export const dynamic = "force-dynamic";

export default async function ChannelPage({ params }: { params: Promise<{ channel: string }> }) {
  const { channel: id } = await params;
  if (!isChannelId(id)) notFound();
  const channel = CHANNELS[id];

  let data: Awaited<ReturnType<typeof loadChannel>> | null = null;
  let loadError: string | null = null;
  try {
    data = await loadChannel(id);
  } catch (error) {
    loadError = (error as Error).message;
  }

  return (
    <main className="page">
      <header className="topbar">
        <nav className="tabs" aria-label="Канали">
          {Object.values(CHANNELS).map((c) => (
            <Link key={c.id} href={`/${c.id}`} className={c.id === id ? "tab active" : "tab"}>
              {c.title}
            </Link>
          ))}
        </nav>
        <form action={logout}>
          <button className="btn ghost" type="submit">
            Вийти
          </button>
        </form>
      </header>

      <section className="heading">
        <h1>{channel.title}</h1>
        <a className="muted" href={`https://t.me/${channel.handle.slice(1)}`} target="_blank" rel="noreferrer">
          {channel.handle}
        </a>
        {data && <span className="muted">· постів за 24 год: {data.postsLast24h}</span>}
      </section>

      {loadError || !data ? (
        <div className="card error-card">
          <h2>Немає з’єднання з базою каналу</h2>
          <p className="muted">
            Перевірте змінну <code>{channel.envVar}</code> у налаштуваннях проєкту Vercel.
          </p>
          <pre>{loadError}</pre>
        </div>
      ) : (
        <>
          <AdManager
            channelId={id}
            channelTitle={channel.title}
            channelHandle={channel.handle}
            organicTotal={data.organicTotal}
            ads={data.ads}
            performance={data.performance}
            initialCpa={data.cpaOffers}
          />
          <SettingsForm
            channelId={id}
            initial={mergeConfig(channel, data.saved)}
            defaults={channel.defaults}
            sources={data.sources}
            savedAt={data.savedAt}
            recentPosts={data.recentPosts}
          />
        </>
      )}
    </main>
  );
}
