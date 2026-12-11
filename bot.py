"""Forex news + economic calendar poster for a Discord channel (via webhook).

Usage:
  python bot.py news       # post new headlines since the last run
  python bot.py calendar   # post today's economic calendar (IST)
  python bot.py sessions   # post Tokyo / London / New York session-open alerts (Mon-Fri)
  python bot.py classify   # dry run: print how current headlines would be tagged

Env: DISCORD_WEBHOOK_URL (news/calendar), SESSION_WEBHOOK_URL (sessions),
     NEWS_ROLE_ID / SESSION_ROLE_ID (optional: role to ping for major news / session opens).
Standard library only, so it runs on GitHub Actions without installing anything.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

FEEDS = {
    "ForexLive": "https://www.forexlive.com/feed/news",
    "Investing.com": "https://www.investing.com/rss/news_1.rss",
    "ActionForex": "https://www.actionforex.com/feed/",
}
CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
STATE_FILE = Path(__file__).with_name("state.json")
IST = timezone(timedelta(hours=5, minutes=30))
CALENDAR_HOUR_IST = 7               # post the day's calendar on the first run after 07:00 IST
MAX_AGE = timedelta(hours=6)        # ignore stale items (e.g. after an outage)
MAX_SEEN = 3000
NEWS_PING_GAP = timedelta(minutes=60)   # ping the news role at most once an hour
SESSION_WINDOW = timedelta(minutes=30)  # post a session alert if a run lands within 30 min of the open

# Market opens in each city's local time, so daylight-saving changes are handled automatically.
SESSIONS = [
    ("Tokyo", "Asia/Tokyo", 9, "🗼", 0x9B59B6, "Asian session. Usually quieter; JPY, AUD and NZD pairs move most."),
    ("London", "Europe/London", 8, "🇬🇧", 0x3498DB, "Biggest session of the day. EUR and GBP pairs wake up, breakouts are common."),
    ("New York", "America/New_York", 8, "🗽", 0xE67E22, "US data comes out now. London + New York overlap = highest volume of the day."),
]
UA = "Mozilla/5.0 (compatible; forex-news-discord-bot/1.0)"

RED, GREEN, GOLD = 0xE74C3C, 0x2ECC71, 0xF1C40F

# ---------------------------------------------------------------- impact rules
# A headline is MAJOR when it reports something that typically moves FX prices:
# a central-bank decision, a top-tier data release, intervention, or a shock event.
# Analyst commentary, outlooks and technical pieces are MINOR even if they mention the Fed.
MAJOR_EVENT = [
    r"\bbreaking\b", r"\bflash\b",
    r"\b(raises?|hikes?|cuts?|holds?|keeps?|lifts?|lowers?|leaves?|maintains?)\b.{0,30}\b(rates?|interest rates?|policy rate|cash rate|bank rate)\b",
    r"\brate (decision|hike|cut)s?\b.{0,40}\b(announced|delivers?|delivered|confirms?)\b",
    r"\b(fed|fomc|ecb|boe|boj|snb|rba|rbnz|boc|pboc|central bank)\b.{0,25}\b(hikes?|cuts?|holds?|raises?|lowers?|decision|surprises?)\b",
    r"\b(cpi|inflation|ppi|pce|core prices)\b.{0,60}(\d|\b(rises?|falls?|eases?|jumps?|slows?|accelerates?|climbs?|holds? steady|cools?|heats? up)\b)",
    r"\b(non-?farm|nfp|payrolls|jobs report|employment change)\b",
    r"\bunemployment rate\b.{0,40}\d",
    r"\bgdp\b.{0,60}(\d|\b(grows?|contracts?|shrinks?|expands?|beats?|misses?)\b)",
    r"\bretail sales\b.{0,60}\d",
    r"\b(intervention|intervenes?|intervened|emergency|flash crash|default|bailout)\b",
    r"\b(war|invasion|ceasefire|sanctions|tariffs?|strikes? on|missile)\b",
    r"\b(resigns?|fired|impeach)\b",
    r"\b(vs|versus)\b.{0,15}\bexpected\b",          # actual data print: "193K vs 191K expected"
]
# Only these releases count as market-moving when a data print comes out.
TOP_TIER_DATA = r"\b(cpi|inflation|pce|ppi|non-?farm|nfp|payrolls|employment change|unemployment rate|gdp|retail sales|pmi|rate decision|interest rate)\b"
MINOR_HINT = [
    r"\boutlook\b", r"\bforecasts?\b", r"\bpreview\b", r"\banalysis\b", r"\btechnical\b",
    r"\bprice prediction\b", r"\belliott\b", r"\bwrap\b", r"\bkickstart\b", r"\bmarket news\b", r"\bweekly\b",
    r"\bkey (price )?levels\b", r"\bmain events\b", r"\bwhat to (watch|expect)\b",
    r"\b(looms?|ahead of|awaits?|eyes|braces?|ready for)\b",
    r"\bexpected\b(?!.{0,5}$)", r"\bmay\b", r"\bcould\b", r"\bsees?\b", r"\bsays?\b",
    r"\s[–-]\s[A-Z][\w&. ]{1,25}$",                  # "... – Nomura", "... - Rabobank"
    r"\?$",
]
CURRENCIES = {
    "USD": r"\b(usd|us dollar|dollar|fed|fomc|powell|u\.?s\.?|treasury|nfp|payrolls)\b",
    "EUR": r"\b(eur|euro|ecb|lagarde|eurozone|germany|german)\b",
    "GBP": r"\b(gbp|pound|sterling|boe|bank of england|uk|britain)\b",
    "JPY": r"\b(jpy|yen|boj|bank of japan|japan)\b",
    "CHF": r"\b(chf|franc|snb|swiss)\b",
    "AUD": r"\b(aud|aussie|rba|australia)\b",
    "NZD": r"\b(nzd|kiwi|rbnz|new zealand)\b",
    "CAD": r"\b(cad|loonie|boc|bank of canada|canada|canadian)\b",
    "CNY": r"\b(cny|yuan|renminbi|pboc|china|chinese)\b",
    "XAU": r"\b(xau|gold)\b",
    "OIL": r"\b(oil|crude|wti|brent|opec)\b",
}


def classify(title: str) -> bool:
    """True = MAJOR, False = MINOR."""
    t = title.lower()
    major = any(re.search(p, t) for p in MAJOR_EVENT)
    if not major:
        return False
    if re.search(r"\bbreaking\b", t):
        return True
    # An actual data print ("X vs Y expected") is major even though it says "expected".
    if re.search(r"\b(vs|versus)\b.{0,15}\bexpected\b", t):
        return bool(re.search(TOP_TIER_DATA, t))
    return not any(re.search(p, title if p.startswith(r"\s") else t) for p in MINOR_HINT)


def currencies(text: str) -> list[str]:
    t = text.lower()
    found = [c for c, p in CURRENCIES.items() if re.search(p, t)]
    for a, b in re.findall(r"\b([A-Z]{3})/([A-Z]{3})\b", text):
        for c in (a, b):
            if c in CURRENCIES and c not in found:
                found.append(c)
    return found


# ---------------------------------------------------------------- helpers
def fetch(url: str, retries: int = 0) -> bytes:
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == retries:
                raise
            time.sleep(90)  # the calendar feed rate-limits bursts; wait it out
    raise AssertionError("unreachable")


def clean(text: str, limit: int) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def parse_date(s: str):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.strptime(s.strip()[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def read_feeds():
    items = []
    for source, url in FEEDS.items():
        try:
            root = ET.fromstring(fetch(url))
        except Exception as e:  # one broken feed must not stop the others
            print(f"[warn] {source}: {e}", file=sys.stderr)
            continue
        for it in root.iter("item"):
            title = clean(it.findtext("title"), 250)
            link = (it.findtext("link") or "").strip()
            if not title or not link:
                continue
            items.append({
                "id": (it.findtext("guid") or link).strip(),
                "source": source,
                "title": title,
                "link": link,
                "summary": clean(it.findtext("description"), 280),
                "date": parse_date(it.findtext("pubDate")),
            })
    return items


def post(payload: dict, url_env: str = "DISCORD_WEBHOOK_URL"):
    url = os.environ[url_env]
    data = json.dumps(payload).encode()
    for _ in range(5):
        req = urllib.request.Request(url + "?wait=true", data=data, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30):
                return
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(float(json.loads(e.read() or b"{}").get("retry_after", 2)) + 0.5)
                continue
            raise SystemExit(f"Discord error {e.code}: {e.read()[:300]!r}")
    raise SystemExit("Discord rate limit: gave up after 5 tries")


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"seen": [], "calendar_posted": ""}


def save_state(state):
    state["seen"] = state["seen"][-MAX_SEEN:]
    STATE_FILE.write_text(json.dumps(state, indent=0) + "\n")


# ---------------------------------------------------------------- commands
def news_embed(it):
    major = classify(it["title"])
    ccy = currencies(it["title"] + " " + it["summary"])
    e = {
        "author": {"name": "🔴 MAJOR · market-moving" if major else "🟢 MINOR"},
        "title": it["title"][:256],
        "url": it["link"],
        "color": RED if major else GREEN,
        "footer": {"text": it["source"]},
    }
    if it["summary"] and it["summary"].lower() != it["title"].lower():
        e["description"] = it["summary"]
    if ccy:
        e["fields"] = [{"name": "Affects", "value": " · ".join(ccy), "inline": True}]
    if it["date"]:
        e["timestamp"] = it["date"].isoformat()
    return e


def cmd_news():
    state = load_state()
    seen = set(state["seen"])
    first_run = not state["seen"]
    now = datetime.now(timezone.utc)
    items = read_feeds()
    new = [i for i in items if i["id"] not in seen
           and (i["date"] is None or now - i["date"] <= MAX_AGE)]
    # Same story can appear twice in one feed (guid vs link); dedupe by title too.
    uniq, titles = [], set()
    for i in sorted(new, key=lambda i: i["date"] or now):
        key = re.sub(r"\W+", "", i["title"].lower())
        if key not in titles:
            titles.add(key)
            uniq.append(i)

    if first_run:
        # Don't flood the channel on setup: remember everything, post only the latest 3.
        print(f"first run: marking {len(items)} items as seen")
        uniq = uniq[-3:]

    role = os.environ.get("NEWS_ROLE_ID", "").strip()
    last_ping = state.get("news_pinged_at")
    can_ping = role and not first_run and (
        not last_ping or now - datetime.fromisoformat(last_ping) >= NEWS_PING_GAP)
    for start in range(0, len(uniq), 10):  # Discord allows 10 embeds per message
        batch = uniq[start:start + 10]
        payload = {"username": "AURA News", "embeds": [news_embed(i) for i in batch]}
        if can_ping and any(classify(i["title"]) for i in batch):
            payload["content"] = f"<@&{role}> 🔴 major market news"
            payload["allowed_mentions"] = {"roles": [role]}
            state["news_pinged_at"] = now.isoformat()
            can_ping = False
        post(payload)
    print(f"posted {len(uniq)} new item(s)")

    state["seen"].extend(i["id"] for i in items if i["id"] not in seen)
    save_state(state)


def cmd_calendar():
    state = load_state()
    now_ist = datetime.now(IST)
    today = now_ist.date()
    if "--force" not in sys.argv:
        if state.get("calendar_posted") == today.isoformat():
            print("calendar already posted today")
            return
        if now_ist.hour < CALENDAR_HOUR_IST:
            print(f"calendar waits until {CALENDAR_HOUR_IST}:00 IST")
            return
    events = json.loads(fetch(CALENDAR_URL, retries=4))
    rows = {"High": [], "Medium": []}
    holidays = []
    for ev in events:
        when = datetime.fromisoformat(ev["date"]).astimezone(IST)
        if when.date() != today:
            continue
        if ev["impact"] == "Holiday":
            holidays.append(f"{ev['country']} – {ev['title']}")
        elif ev["impact"] in rows:
            extra = []
            if ev.get("forecast"):
                extra.append(f"F: {ev['forecast']}")
            if ev.get("previous"):
                extra.append(f"P: {ev['previous']}")
            line = f"`{when:%I:%M %p}` **{ev['country']}** {ev['title']}"
            if extra:
                line += f"  ({' | '.join(extra)})"
            rows[ev["impact"]].append(line)

    def block(lines):
        out, size = [], 0
        for l in lines:
            if size + len(l) + 1 > 1000:
                out.append(f"…and {len(lines) - len(out)} more")
                break
            out.append(l)
            size += len(l) + 1
        return "\n".join(out) or "None today"

    fields = [
        {"name": "🔴 High impact (major)", "value": block(rows["High"])},
        {"name": "🟡 Medium impact", "value": block(rows["Medium"])},
    ]
    if holidays:
        fields.append({"name": "🏖️ Bank holidays", "value": block(holidays)})
    post({"username": "AURA News", "embeds": [{
        "title": f"📅 Economic Calendar · {today:%A, %d %b %Y}",
        "description": "All times in **IST**. F = forecast, P = previous. Expect volatility around 🔴 events.",
        "color": GOLD,
        "fields": fields,
        "footer": {"text": "Source: ForexFactory calendar"},
    }]})
    state["calendar_posted"] = today.isoformat()
    save_state(state)
    print(f"calendar posted: {len(rows['High'])} high, {len(rows['Medium'])} medium")


def cmd_sessions():
    state = load_state()
    posted = state.setdefault("sessions_posted", {})
    now = datetime.now(timezone.utc)
    role = os.environ.get("SESSION_ROLE_ID", "").strip()
    for name, tz, hour, emoji, color, tip in SESSIONS:
        local = now.astimezone(ZoneInfo(tz))
        opens = local.replace(hour=hour, minute=0, second=0, microsecond=0)
        if local.weekday() >= 5 or not (opens <= local < opens + SESSION_WINDOW):
            continue
        key = opens.date().isoformat()
        if posted.get(name) == key and "--force" not in sys.argv:
            continue
        ist = opens.astimezone(IST)
        payload = {"username": "AURA Sessions", "embeds": [{
            "title": f"{emoji} {name} session is open",
            "description": f"Opened at **{ist:%I:%M %p} IST**.\n{tip}\n\n🧮 Check the 📅 calendar for red-folder news before you trade. Risk 1%, always use a stop loss.",
            "color": color}]}
        if role:
            payload["content"] = f"<@&{role}>"
            payload["allowed_mentions"] = {"roles": [role]}
        post(payload, "SESSION_WEBHOOK_URL")
        posted[name] = key
        print(f"session alert: {name}")
    save_state(state)


def cmd_classify():
    for i in read_feeds():
        tag = "MAJOR" if classify(i["title"]) else "minor"
        print(f"{tag:5} | {i['source'][:10]:10} | {i['title'][:110]}")


if __name__ == "__main__":
    {"news": cmd_news, "calendar": cmd_calendar, "sessions": cmd_sessions, "classify": cmd_classify}[sys.argv[1]]()
