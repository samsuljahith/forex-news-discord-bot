# Forex News → Discord

Posts forex headlines to a Discord channel every 15 minutes, tagged by expected market impact, plus a daily economic calendar. Runs free on GitHub Actions. No server and no dependencies, only the Python standard library.

## What it posts

- **News** from ForexLive, Investing.com (forex) and ActionForex, de-duplicated.
  - 🔴 **MAJOR · market-moving**: central-bank rate decisions, top-tier data prints (CPI, NFP, GDP, PMI, retail sales…), intervention, shock events.
  - 🟢 **MINOR**: analyst commentary, outlooks, previews, technical pieces, session wraps.
  - **Affects** lists the currencies a headline mentions (USD, EUR, GBP, JPY, XAU…).
- **Economic calendar** once a day, on the first run after 07:00 IST: high- and medium-impact events with times in IST, plus forecast and previous values (from the ForexFactory weekly feed).

The impact tag comes from keyword rules in `bot.py` (`MAJOR_EVENT`, `TOP_TIER_DATA`, `MINOR_HINT`). It's a heuristic, not a prediction. Preview how current headlines would be tagged:

```bash
python3 bot.py classify
```

## Setup

1. In Discord: Channel settings → Integrations → Webhooks → New Webhook → copy URL.
2. In this repo: Settings → Secrets and variables → Actions → New secret `DISCORD_WEBHOOK_URL`.
3. Actions tab → "Post forex news" → Run workflow (or wait for the schedule).

`state.json` stores what's already been posted. The workflow commits it after each run.

Not financial advice. Headlines link to their original publishers.

## Session-open alerts
`python bot.py sessions` posts to a second channel (secret `SESSION_WEBHOOK_URL`) when Tokyo (09:00), London (08:00) and New York (08:00) open in local time, Mon–Fri. Daylight saving is handled with `zoneinfo`. Optional role pings: `SESSION_ROLE_ID`. For 🔴 major news, `NEWS_ROLE_ID` is pinged at most once an hour.
