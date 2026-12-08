# Monetization & 24/7 EU VPS Playbook (`TOPNEWS UA` + `UA Stars News`)

## 1. Quick 24/7 Launch on EU VPS (Hetzner / Contabo — €4–5/mo)

Why move off GitHub Actions cron once you start buying ads:
- **60-second polling** (vs 5–25 min GitHub Actions cron jitter) = genuinely **first** on breaking news.
- **EU IP address** = eliminates most `403` blocks from Ukrainian media & ticket sites.
- **Zero missed scheduled ads / 1/24 / 2/48 auto-deletions**.

```bash
git clone git@github.com:ViachaslauBohdan/star-news-ua.git
cd star-news-ua
cp .env.example .env
# Fill TELEGRAM_BOT_TOKEN, DATABASE_URL_STARS, SUPABASE_NEWS_DATABASE_URL,
# AD_CONTACT_HANDLE, AFFILIATE_PARAMS_JSON, and optional OPENAI_API_KEY
docker compose up -d --build
docker compose logs -f
```

## 2. Managing Paid Ads (`1/24`, `2/48`, `permanent`)

Schedule a paid sponsored post (automatically enforces 1h/2h top-hold and auto-deletes after 24h/48h):

```bash
python -m app.main ad-add \
  --advertiser "Concert Promo" \
  --format 1/24 \
  --price 2500 \
  --text "🔥 <b>Великий сольний концерт у Києві!</b>\n\nЗнижка 15% за промокодом UASTARS." \
  --cta-label "🎟 Купити квитки ↗️" \
  --cta-url "https://concert.ua/..." \
  --scheduled-at "2026-12-09T10:00:00+02:00"
```

Check active campaigns, total revenue, and ready-to-paste media kit:

```bash
python -m app.main ad-list
python -m app.main ad-revenue
python -m app.main media-kit
```

## 3. Affiliate & Partner Links (Passive Income From Day 1)

Set `AFFILIATE_PARAMS_JSON` in GitHub Repository Variables (or `.env`) with your real partner IDs:

```json
{
  "concert.ua": {"utm_source": "uastarsnews", "partner": "YOUR_ID"},
  "karabas.com": {"utm_source": "uastarsnews", "partner": "YOUR_ID"},
  "mticket.ua": {"utm_source": "uastarsnews", "ref": "YOUR_ID"}
}
```

Every concert post automatically attaches your affiliate params + a high-converting `🎟 Купити квитки ↗️` button.

## 4. Enable Cheap AI Editor Polish (~\$1–3/month)

Add `OPENAI_API_KEY` to GitHub Secrets (or `.env`) and set GitHub Variable `ENABLE_OPENAI=true`.
To use **Google Gemini Flash** via OpenAI-compatible API instead of OpenAI:
- `OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`
- `OPENAI_MODEL=gemini-2.5-flash`
- `OPENAI_API_KEY=<your Gemini API key>`

## 5. Monetization Setup Checklist
1. Set GitHub Variable `AD_CONTACT_HANDLE=@your_telegram_username`.
2. Copy the bio from `python -m app.main media-kit` into both channels.
3. Add `@topnewsuaUKR` and `@uastarsnews` to **TGStat.com**, **Telemetr.io**, **Telega.in**, **Collaborator**, **Adsell**.
4. Enable Telegram channel comments + reactions (boosts ER → higher CPM).
5. Turn on Telegram Official Ad Revenue Share (50% TON) once each channel crosses 1,000 subscribers.
