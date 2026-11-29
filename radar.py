#!/usr/bin/env python3
"""News Radar: a free, self-running news feed for Slack (or Discord).

It checks every source in sources.yaml, sorts new items into streams and lanes set in config.yaml,
and posts them to Slack:
  - instant alerts for official launches, leaks, search updates and stories trending across 3+ sources
  - a digest per stream every few hours, with an optional AI summary (Claude or Gemini)
  - its own RSS feeds of everything it found (written to feeds/)
  - a weekly report on which sources are working

Runs on GitHub Actions every 15 minutes (.github/workflows/radar.yml), or on any machine with Python
and cron. Usage:
  python radar.py            normal run
  python radar.py --check    test every source and print which ones work (posts nothing)
Settings come from environment variables (see README.md).
"""
import calendar
import concurrent.futures as cf
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import threading
import time
from email.utils import formatdate
from urllib.parse import urlparse

import feedparser
import requests
import yaml

VERSION = 2
ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(ROOT, "state", "state.json")
SOURCES_PATH = os.path.join(ROOT, "sources.yaml")
CONFIG_PATH = os.path.join(ROOT, "config.yaml")
FEEDS_DIR = os.path.join(ROOT, "feeds")

ENV = os.environ.get
MAIN_WEBHOOK = ENV("SLACK_WEBHOOK_URL", "").strip()
GEMINI_KEY = ENV("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = ENV("GEMINI_MODEL", "").strip()
CLAUDE_KEY = ENV("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = ENV("CLAUDE_MODEL", "").strip()
IN_CI = ENV("GITHUB_ACTIONS") == "true"
CHECK_ONLY = "--check" in sys.argv
DRY = ENV("DRY_RUN") == "1" or not MAIN_WEBHOOK or CHECK_ONLY
FORCE_DIGEST = ENV("FORCE_DIGEST", "").lower() == "true"
PREVIEW = ENV("PREVIEW", "").lower() == "true"
REPO = ENV("GITHUB_REPOSITORY", "")
NOW = time.time()

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
REDDIT_UA = "news-radar/2.0 (personal news feed)"

LANE_EMOJI = {
    "Google & search engine updates": ":mag:", "AI visibility & GEO/AEO": ":robot_face:",
    "SEO news & breakthroughs": ":bar_chart:", "Ads & paid media": ":moneybag:",
    "Claude & AI for marketing": ":sparkles:", "Developer marketing, DevRel & GTM": ":dart:",
    "Social, creator & community marketing": ":star2:", "New marketing tools & launches": ":hammer_and_wrench:",
    "Pre-launch leaks": ":eyes:", "AI labs: official first-party": ":rocket:",
    "Builder chatter & aggregators": ":speech_balloon:", "Keyword alerts": ":bell:",
    "Daily curation (newsletters)": ":newspaper:", "YouTube creators (AI news & tools)": ":tv:",
    "GitHub & open source": ":octocat:", "Startups, funding & VC": ":money_with_wings:",
    "Instagram, Telegram & LinkedIn": ":iphone:", "Mainstream tech press": ":globe_with_meridians:",
    "Events & calendars": ":calendar:", "Communities (Slack, Discord, forums)": ":busts_in_silhouette:",
}

STOP = set("""a an the and or but for nor of on in at to from by with without into onto over under about as is are was were be been
being this that these those it its it's you your we our they their he she his her them i me my not no yes new now just more most
very can will would should could may might must has have had do does did done how what why when where who which while than then
there here up down out off all any some each every other such only own same so too s t don isn aren wasn weren hasn haven
says said say report reports according update updates via video watch live today week weekly daily year years first after before
also get gets got make makes made use uses using one two three amp quot com www https http""".split())


# ---------------------------------------------------------------- config
def rx(pattern):
    """Compile a regex written across several YAML lines (line breaks after | are ignored)."""
    if not pattern:
        return None
    return re.compile(re.sub(r"\|\s+", "|", str(pattern).strip()), re.I)


def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            cfg = yaml.safe_load(f) or {}
    cfg.setdefault("team", {}).setdefault("name", "our team")
    cfg["team"].setdefault("about", "a team that wants to follow tech and marketing news")
    cfg.setdefault("timezone", {"offset_hours": 0, "label": "UTC"})
    cfg.setdefault("digest_every_hours", float(ENV("DIGEST_EVERY_HOURS", "3") or 3))
    if ENV("DIGEST_EVERY_HOURS"):
        cfg["digest_every_hours"] = float(ENV("DIGEST_EVERY_HOURS"))
    cfg.setdefault("max_item_age_hours", 72)
    cfg.setdefault("max_instant_per_run", 25)
    streams = cfg.get("streams") or {"news": {"title": "News Radar", "emoji": ":newspaper:", "default": True}}
    for sid, st in streams.items():
        st["id"] = sid
        st.setdefault("title", sid.title())
        st.setdefault("emoji", ":newspaper:")
        st.setdefault("lanes", [])
        st["alert"] = rx(st.get("alert_regex"))
    cfg["streams"] = streams
    cfg["default_stream"] = next((s for s, v in streams.items() if v.get("default")), next(iter(streams)))
    cfg["lane_stream"] = {lane: sid for sid, st in streams.items() for lane in st["lanes"]}
    cfg["routes"] = [(lane, rx(p)) for lane, p in (cfg.get("marketing_routes") or {}).items()]
    cfg.setdefault("routes_into", "marketing" if "marketing" in streams else None)
    return cfg


def webhook_for(cfg, sid):
    st = cfg["streams"].get(sid, {})
    return (ENV(st.get("webhook_env", "") or "_none_", "") or "").strip() or MAIN_WEBHOOK


# ---------------------------------------------------------------- helpers
def h(text):
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:14]


def clean(text):
    text = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def slack_escape(text):
    text = (text or "").replace("—", ", ").replace("–", "-")
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "/")


def norm_link(link):
    link = (link or "").strip()
    link = re.sub(r"[?&](utm_[^=&]+|ref|source)=[^&#]*", "", link)
    return link.rstrip("/").lower()


def base_title(title):
    """Title without a trailing ' - Publisher' (Google News adds one), for duplicate checks."""
    return re.sub(r"\s[-–|]\s[^-–|]{2,45}$", "", title or "").strip()


def title_key(title):
    return h(re.sub(r"\W+", "", base_title(title).lower()))


def display(item):
    """(title, source label) for Slack. Google News items show the real publisher instead of the search feed name."""
    title, source = item["title"], item["source"]
    m = re.search(r"\s[-\u2013|]\s([^-\u2013|]{2,45})$", title)
    if m and source.startswith("Google News") and base_title(title):
        title, source = base_title(title), f"{m.group(1).strip()} (via Google News)"
    return title, source


def tokens(title):
    words = re.findall(r"[a-z0-9][a-z0-9.\-+]*", base_title(title).lower())
    return {w.strip(".-") for w in words if len(w) >= 3 and w not in STOP and not w.isdigit()}


def fmt_time(cfg, ts):
    tz = cfg["timezone"]
    zone = dt.timezone(dt.timedelta(hours=float(tz.get("offset_hours", 0))))
    return dt.datetime.fromtimestamp(ts, zone).strftime("%d %b, %I:%M %p ") + str(tz.get("label", ""))


def load_state():
    s = {}
    if os.path.exists(STATE_PATH) and os.path.getsize(STATE_PATH) > 2:
        with open(STATE_PATH) as f:
            s = json.load(f)
    for k, v in {"seen": {}, "pages": {}, "sitemaps": {}, "known_sources": [], "queue": [], "last_digest": NOW,
                 "recent": [], "clusters": {}, "health": {}, "last_health_report": NOW, "started": None,
                 "gemini_model": "", "claude_model": "", "posted": [], "version": 1}.items():
        s.setdefault(k, v)
    return s


def save_state(s):
    s["seen"] = {k: v for k, v in s["seen"].items() if v > NOW - 45 * 86400}
    s["recent"] = [r for r in s["recent"] if r["t"] > NOW - 36 * 3600][-3000:]
    s["clusters"] = {k: v for k, v in s["clusters"].items() if v > NOW - 3 * 86400}
    s["queue"] = s["queue"][-2000:]
    s["posted"] = s["posted"][-600:]
    for name in list(s["sitemaps"]):
        s["sitemaps"][name] = s["sitemaps"][name][:12000]
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(s, f, separators=(",", ":"), sort_keys=True)


# ---------------------------------------------------------------- fetching
_HOST_LOCKS = {}
_HOST_LOCKS_GUARD = threading.Lock()


def _host_sem(url):
    host = urlparse(url).netloc
    with _HOST_LOCKS_GUARD:
        if host not in _HOST_LOCKS:
            # one request at a time per site, so busy hosts (hnrss, Google News) don't rate-limit us
            _HOST_LOCKS[host] = threading.Semaphore(1)
        return _HOST_LOCKS[host]


def fetch(url):
    ua = REDDIT_UA if "reddit.com" in url else BROWSER_UA
    last = None
    tries = 1 if "reddit.com" in url else 2   # Reddit rate-limits bots; fail fast instead of waiting
    for attempt in range(tries):
        with _host_sem(url):
            try:
                r = requests.get(url, headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"},
                                 timeout=(45 if "hnrss" in url else 25))
            except requests.RequestException as e:
                last = RuntimeError(str(e)[:80])
                r = None
            if r is not None and r.status_code == 200:
                time.sleep(0.5)
                return r.text
            if r is not None:
                last = RuntimeError(f"HTTP {r.status_code}")
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise last
            if attempt + 1 < tries:
                time.sleep(4)
    raise last


def entry_time(e):
    for key in ("published_parsed", "updated_parsed"):
        t = e.get(key)
        if t:
            try:
                return calendar.timegm(t)
            except Exception:
                pass
    return None


def parse_feed(src, text):
    fp = feedparser.parse(text)
    if not fp.entries and fp.bozo:
        raise RuntimeError("not a valid feed")
    items = []
    for e in fp.entries[:60]:
        title = clean(e.get("title", ""))[:220]
        link = e.get("link", "") or ""
        if (not title and not link) or re.match(r"^[-\u2013|]\s", title):
            continue
        items.append({"key": h(norm_link(link) or src["name"] + title), "title": title or link, "link": link,
                      "ts": entry_time(e), "summary": clean(e.get("summary", ""))[:280]})
    return items


def parse_telegram(src, text):
    items = []
    for chunk in text.split('data-post="')[1:]:
        post_id = chunk[:chunk.find('"')]
        m = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', chunk, re.S)
        body = clean(m.group(1)) if m else ""
        if not body:
            continue
        tm = re.search(r'<time[^>]+datetime="([^"]+)"', chunk)
        ts = None
        if tm:
            try:
                ts = dt.datetime.fromisoformat(tm.group(1)).timestamp()
            except Exception:
                pass
        link = f"https://t.me/{post_id}"
        cut = re.search(r"^(.{40,140}?[.!?])\s", body)
        title = cut.group(1) if cut else body[:140]
        items.append({"key": h(link), "title": title, "link": link, "ts": ts,
                      "summary": body[len(title):len(title) + 300].strip()})
    return items


REL_TIME = re.compile(r"\b(\d+\s*(sec|second|min|minute|hour|hr|day|week)s?\s+ago|just now|yesterday|today)\b", re.I)


def page_lines(text):
    text = re.sub(r"(?s)<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</(p|li|h[1-6]|div|tr|section|article|dt|dd)>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    out = []
    for line in text.split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        if 30 <= len(line) <= 400 and not REL_TIME.search(line):
            out.append(line)
    return out


def check_page(src, text, state, first):
    """Turns any web page into a feed: remembers its lines and reports lines that are new."""
    lines = page_lines(text)
    if not lines:
        raise RuntimeError("no readable text")
    old = set(state["pages"].get(src["name"], []))
    hashes = [h(l) for l in lines]
    new = [l for l, hh in zip(lines, hashes) if hh not in old]
    state["pages"][src["name"]] = list(dict.fromkeys(hashes + list(old)))[:6000]
    if first or not new:
        return []
    if len(new) > 40:
        summary = "The page changed a lot (possible redesign). First new lines: " + " / ".join(new[:3])
    else:
        summary = " / ".join(new[:6])
    return [{"key": h(src["name"] + "|".join(new[:10])), "title": f"{src['name']} has new content",
             "link": src["url"], "ts": NOW, "summary": summary[:900]}]


def check_sitemap(src, text, state, first):
    """Reports URLs that newly appear in a sitemap (new pages often show up before a launch)."""
    if "<sitemapindex" in text:
        raise RuntimeError("sitemap index not supported")
    urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text)
    if not urls:
        raise RuntimeError("no URLs in sitemap")
    old = set(state["sitemaps"].get(src["name"], []))
    hashes = [h(u) for u in urls]
    new = [u for u, hh in zip(urls, hashes) if hh not in old]
    state["sitemaps"][src["name"]] = list(dict.fromkeys(hashes + list(old)))[:12000]
    if first:
        return []
    items = []
    for u in new[:15]:
        slug = u.rstrip("/").split("/")[-1].replace("-", " ").replace("_", " ")
        items.append({"key": h(u), "title": f"New page on {u.split('/')[2]}: {slug}", "link": u, "ts": NOW,
                      "summary": "Spotted in the sitemap. New pages often appear here before a launch is announced."})
    return items


def run_source(src, state):
    first = src["name"] not in state["known_sources"]
    text = fetch(src["url"])
    t = src.get("type", "feed")
    if t == "feed":
        return parse_feed(src, text), first
    if t == "telegram":
        return parse_telegram(src, text), first
    if t == "page":
        return check_page(src, text, state, first), first
    if t == "sitemap":
        return check_sitemap(src, text, state, first), first
    raise RuntimeError(f"unknown type {t}")


# ---------------------------------------------------------------- sorting items into streams and lanes
def classify(cfg, src, item):
    """Returns (main stream, lane, {stream: lane} for every stream the item should appear in)."""
    lane = src["lane"]
    stream = cfg["lane_stream"].get(lane, cfg["default_stream"])
    title = item.get("title", "")
    target = cfg.get("routes_into")
    if target and cfg["routes"] and (stream != target or src.get("mixed")):
        for route_lane, pattern in cfg["routes"]:
            if pattern and pattern.search(title):
                if stream != target and src.get("launches") and cfg.get("launch_lane"):
                    route_lane = cfg["launch_lane"]
                stream, lane = target, route_lane
                break
    lanes = {stream: lane}
    for extra in src.get("also_streams", []) or []:
        if extra in cfg["streams"] and extra not in lanes:
            match = next((rl for rl, p in cfg["routes"] if p and p.search(title)), None)
            lanes[extra] = src.get("also_lane") or match or (cfg["streams"][extra]["lanes"] or [lane])[0]
    return stream, lane, lanes


def keep_matching(src, items):
    """Applies a source's keywords filter. YouTube descriptions are noisy, so only titles count there."""
    kw = rx(src["keywords"])
    title_only = "youtube.com" in src["url"]
    return [it for it in items if kw.search(it["title"] if title_only else it["title"] + " " + it.get("summary", ""))]


# ---------------------------------------------------------------- posting
def to_discord(text):
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"[\2](\1)", text)
    text = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\w)", r"**\1**", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def post(text, url=None):
    url = url or MAIN_WEBHOOK
    if DRY:
        print("\n----- POST (dry run) -----\n" + text)
        return True
    if "discord.com/api/webhooks" in url or "discordapp.com/api/webhooks" in url:
        chunks = [to_discord(text)[i:i + 1900] for i in range(0, len(to_discord(text)), 1900)]
        payloads = [{"content": c, "flags": 4} for c in chunks]
    else:
        payloads = [{"text": text, "unfurl_links": False, "unfurl_media": False}]
    ok = True
    for payload in payloads:
        for attempt in range(4):
            r = requests.post(url, json=payload, timeout=20)
            if r.status_code == 429:
                time.sleep(int(float(r.headers.get("Retry-After", "5"))) + 1)
                continue
            if r.status_code not in (200, 204):
                print(f"Post error {r.status_code}: {r.text[:200]}")
                ok = False
            time.sleep(1.1)
            break
    return ok


def instant_text(cfg, item):
    st = cfg["streams"][item["stream"]]
    emoji = LANE_EMOJI.get(item["lane"], st["emoji"])
    title, source = display(item)
    lines = [f"{emoji} *{slack_escape(title)}*"]
    summary = item.get("summary") or ""
    if summary and not summary.startswith(base_title(item["title"])[:40]):
        lines.append(slack_escape(summary[:400]))
    lines.append(f"<{item['link']}|Open> · {slack_escape(source)} · {item['lane']} · {st['emoji']} {st['title']}")
    return "\n".join(lines)


def trending_text(cfg, sid, cluster_items, shared):
    st = cfg["streams"][sid]
    n = len({c['source'] for c in cluster_items})
    lines = [f":fire: *Trending across {n} sources:* {slack_escape(', '.join(sorted(shared)[:6]))}"]
    for c in cluster_items[:6]:
        lines.append(f"• <{c['link']}|{slack_escape(c['title'][:150])}> · _{slack_escape(c['source'])}_")
    lines.append(f"_Same story picked up by several independent sources. Good candidate for a quick post._ · {st['emoji']} {st['title']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- AI summary (optional: Claude or Gemini)
def summary_prompt(cfg, st, items):
    heads = "\n".join(f"- [{i['lanes'].get(st['id'], i['lane'])}] {i['source']}: {base_title(i['title'])}" for i in items[:200])
    return (f"You brief the team at {cfg['team']['name']}, {cfg['team']['about']}. This is their {st['title']} feed, "
            f"focused on {st.get('summary_focus', 'the most important news')}. From these headlines, write at most 5 "
            f"bullets: the biggest stories and the ones most useful to this team. Use only facts stated in the headlines, "
            f"never add details, names, numbers or claims that are not in them. Each bullet under 25 words, plain text, "
            f"start each with '• ', no em dashes, no intro line.\n\n" + heads)


def claude_pick_model(state):
    if CLAUDE_MODEL:
        return CLAUDE_MODEL
    if state.get("claude_model"):
        return state["claude_model"]
    r = requests.get("https://api.anthropic.com/v1/models?limit=100",
                     headers={"x-api-key": CLAUDE_KEY, "anthropic-version": "2023-06-01"}, timeout=20)
    r.raise_for_status()
    ids = [m["id"] for m in r.json().get("data", [])]   # newest first
    for pref in ("haiku", "sonnet"):
        hits = [m for m in ids if pref in m]
        if hits:
            state["claude_model"] = hits[0]
            return hits[0]
    if ids:
        state["claude_model"] = ids[0]
        return ids[0]
    raise RuntimeError("no Claude model available for this key")


def claude_summary(prompt, state):
    model = claude_pick_model(state)
    r = requests.post("https://api.anthropic.com/v1/messages",
                      headers={"x-api-key": CLAUDE_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                      json={"model": model, "max_tokens": 700, "messages": [{"role": "user", "content": prompt}]}, timeout=90)
    if r.status_code != 200:
        print(f"Claude error {r.status_code}: {r.text[:200]}")
        if r.status_code == 404:
            state["claude_model"] = ""
        return ""
    return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text").strip()


def gemini_pick_model(state):
    if GEMINI_MODEL:
        return GEMINI_MODEL
    if state.get("gemini_model"):
        return state["gemini_model"]
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                     headers={"x-goog-api-key": GEMINI_KEY}, timeout=20)
    r.raise_for_status()
    models = [m["name"].split("/")[-1] for m in r.json().get("models", [])
              if "generateContent" in m.get("supportedGenerationMethods", [])]
    stable = [m for m in models if "preview" not in m and "exp" not in m]
    for pref in ("flash-lite", "flash"):
        for pool in (stable, models):
            hits = [m for m in pool if pref in m and "image" not in m and "tts" not in m and "live" not in m]
            if hits:
                state["gemini_model"] = sorted(hits)[-1]
                return state["gemini_model"]
    raise RuntimeError("no suitable Gemini model found")


def gemini_summary(prompt, state):
    model = gemini_pick_model(state)
    r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                      headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                      json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
    if r.status_code != 200:
        print(f"Gemini error {r.status_code}: {r.text[:200]}")
        if r.status_code == 404:
            state["gemini_model"] = ""
        return ""
    return r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()


def ai_summary(cfg, st, items, state):
    if not items or not (CLAUDE_KEY or GEMINI_KEY):
        return ""
    prompt = summary_prompt(cfg, st, items)
    for name, fn, key in (("Claude", claude_summary, CLAUDE_KEY), ("Gemini", gemini_summary, GEMINI_KEY)):
        if not key:
            continue
        try:
            text = fn(prompt, state)
            if text:
                return text.replace("—", ", ")
        except Exception as e:
            print(f"{name} summary skipped: {e}")
    return ""


# ---------------------------------------------------------------- digest
def dedupe(items):
    out, seen_titles, seen_tok = [], set(), []
    for i in items:
        tk = title_key(i["title"])
        tok = tokens(i["title"])
        if tk in seen_titles:
            continue
        if len(tok) >= 4 and any(len(tok & t) / max(1, min(len(tok), len(t))) >= 0.8 for t in seen_tok):
            continue
        seen_titles.add(tk)
        seen_tok.append(tok)
        out.append(i)
    return out


def send_digest(cfg, state, sid, items, title=None):
    st = cfg["streams"][sid]
    order = {lane: n for n, lane in enumerate(st["lanes"])}
    for i in items:
        i["_lane"] = i.get("lanes", {}).get(sid, i["lane"])
    items.sort(key=lambda i: (order.get(i["_lane"], 99), i["_lane"], i.get("priority", "P3"), -(i.get("ts") or 0)))
    items = dedupe(items)
    if not items:
        return True
    header = title or f"{st['emoji']} *{st['title']} digest* · {len(items)} new items · {fmt_time(cfg, NOW)}"
    blocks = [header]
    ai = ai_summary(cfg, st, items, state)
    if ai:
        blocks.append(":brain: *What's hot (AI summary)*\n" + slack_escape(ai))
    cap = int(cfg.get("max_per_lane_in_digest", 12))
    feed_url = f"https://raw.githubusercontent.com/{REPO}/radar-state/feeds/{sid}.xml" if REPO else ""
    current, shown = None, 0
    for idx, i in enumerate(items):
        if i["_lane"] != current:
            current, shown = i["_lane"], 0
            n = sum(1 for x in items if x["_lane"] == current)
            blocks.append(f"\n{LANE_EMOJI.get(current, ':small_blue_diamond:')} *{current}* ({n})")
        shown += 1
        if shown > cap:
            if shown == cap + 1:
                more = sum(1 for x in items if x["_lane"] == current) - cap
                blocks.append(f"_+{more} more in this lane" + (f" (<{feed_url}|full feed>)_" if feed_url else "_"))
            continue
        title, source = display(i)
        blocks.append(f"• <{i['link']}|{slack_escape(title[:160])}> · {slack_escape(source)}")
    msgs, cur = [], ""
    for b in blocks:
        if len(cur) + len(b) + 1 > 3800:
            msgs.append(cur)
            cur = ""
        cur += b + "\n"
    if cur.strip():
        msgs.append(cur)
    ok = True
    url = webhook_for(cfg, sid)
    for idx, m in enumerate(msgs):
        if idx > 0:
            m = f"_({st['title']} digest, part {idx + 1} of {len(msgs)})_\n" + m
        ok = post(m, url) and ok
    return ok


def health_report(cfg, state, sources):
    total = len(sources)
    names = {s["name"] for s in sources}
    failing = [(n, v) for n, v in state["health"].items() if v.get("fail", 0) >= 4 and n in names]
    lines = [f":stethoscope: *Weekly source check:* {total - len(failing)} of {total} sources working."]
    if failing:
        lines.append("Not reachable for an hour or more (fix or remove them in sources.yaml):")
        for n, v in sorted(failing)[:40]:
            lines.append(f"• {slack_escape(n)} ({slack_escape(v.get('err', ''))[:60]})")
    post("\n".join(lines), webhook_for(cfg, cfg["default_stream"]))
    state["last_health_report"] = NOW


# ---------------------------------------------------------------- own RSS feeds
def xml_esc(t):
    return html.escape(t or "", quote=True)


def write_feeds(cfg, state):
    """Writes feeds/<stream>.xml and feeds/all.xml so the radar can also be read in any RSS reader."""
    os.makedirs(FEEDS_DIR, exist_ok=True)
    base = f"https://github.com/{REPO}" if REPO else "https://github.com"
    groups = {sid: [p for p in state["posted"] if sid in p.get("streams", [p.get("stream")])] for sid in cfg["streams"]}
    groups["all"] = list(state["posted"])
    for sid, items in groups.items():
        title = "News Radar: all streams" if sid == "all" else f"News Radar: {cfg['streams'][sid]['title']}"
        rows = []
        for p in sorted(items, key=lambda x: -x["t"])[:200]:
            rows.append(f"<item><title>{xml_esc(p['title'])}</title><link>{xml_esc(p['link'])}</link>"
                        f"<guid isPermaLink=\"false\">{p['key']}</guid><pubDate>{formatdate(p['t'], usegmt=True)}</pubDate>"
                        f"<category>{xml_esc(p.get('lane', ''))}</category><description>{xml_esc(p.get('source', ''))}"
                        f"{': ' + xml_esc(p.get('summary', '')) if p.get('summary') else ''}</description></item>")
        doc = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<rss version=\"2.0\"><channel>"
               f"<title>{xml_esc(title)}</title><link>{base}</link><description>{xml_esc(title)} for "
               f"{xml_esc(cfg['team']['name'])}</description><lastBuildDate>{formatdate(NOW, usegmt=True)}</lastBuildDate>"
               + "".join(rows) + "</channel></rss>\n")
        with open(os.path.join(FEEDS_DIR, f"{sid}.xml"), "w") as f:
            f.write(doc)


def remember_posted(state, item, streams):
    state["posted"].append({"t": NOW, "key": item["key"], "title": item["title"][:200], "link": item["link"],
                            "source": item["source"], "lane": item["lane"], "stream": item["stream"],
                            "streams": sorted(streams), "summary": (item.get("summary") or "")[:300]})


# ---------------------------------------------------------------- main
def main():
    sys.stdout.reconfigure(line_buffering=True)  # show log lines live on GitHub
    if IN_CI and not MAIN_WEBHOOK and not CHECK_ONLY:
        print("SLACK_WEBHOOK_URL secret is missing. Add it in Settings > Secrets and variables > Actions.")
        sys.exit(1)
    cfg = load_config()
    with open(SOURCES_PATH) as f:
        sources = yaml.safe_load(f)["sources"]
    state = {"pages": {}, "sitemaps": {}, "known_sources": [], "health": {}} if CHECK_ONLY else load_state()
    first_run = state.get("started") is None and not CHECK_ONLY
    upgraded = (not first_run) and state.get("version", 1) < VERSION and not CHECK_ONLY

    results = {}
    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(run_source, s, state): s for s in sources}
        for fut in cf.as_completed(futs):
            s = futs[fut]
            hl = state.setdefault("health", {}).setdefault(s["name"], {"fail": 0})
            try:
                results[s["name"]] = fut.result()
                hl["fail"], hl["last_ok"], hl["err"] = 0, NOW, ""
            except Exception as e:
                hl["fail"] = hl.get("fail", 0) + 1
                hl["err"] = str(e)[:80]
                print(f"[fail] {s['name']}: {e}")

    if CHECK_ONLY:
        bad = [s for s in sources if s["name"] not in results]
        for s in sources:
            if s["name"] in results:
                items = results[s["name"]][0]
                print(f"[ok]   {s['name']} ({len(items)} items) · {s['lane']}")
        print(f"\n{len(sources) - len(bad)} of {len(sources)} sources working.")
        for s in bad:
            print(f"[FAIL] {s['name']}: {state['health'][s['name']].get('err')} · {s['url']}")
        sys.exit(0)

    names = {s["name"] for s in sources}
    state["health"] = {k: v for k, v in state["health"].items() if k in names}   # forget removed sources
    max_age = float(cfg["max_item_age_hours"]) * 3600
    instant, digest = [], []
    for s in sources:
        if s["name"] not in results:
            continue
        items, first = results[s["name"]]
        if s.get("keywords") and not first:
            items = keep_matching(s, items)
        if first:
            for it in items:
                state["seen"][it["key"]] = NOW
                state["seen"][title_key(it["title"])] = NOW
            state["known_sources"].append(s["name"])
            continue
        taken = 0
        for it in items:
            if it["key"] in state["seen"]:
                continue
            state["seen"][it["key"]] = NOW
            if taken >= s.get("max_per_run", 40):
                continue
            if it.get("ts") and NOW - it["ts"] > max_age:
                continue
            tkey = title_key(it["title"])
            if tkey in state["seen"]:
                continue
            state["seen"][tkey] = NOW
            stream, lane, lanes = classify(cfg, s, it)
            it.update(source=s["name"], lane=lane, stream=stream, lanes=lanes, priority=s.get("priority", "P3"))
            alert = cfg["streams"][stream].get("alert")
            is_hot = bool(s.get("instant")) or (it["priority"] == "P1" and alert is not None and bool(alert.search(it["title"])))
            (instant if is_hot else digest).append(it)
            taken += 1
            state["recent"].append({"t": NOW, "src": s["name"], "tok": sorted(tokens(it["title"])),
                                    "title": it["title"][:160], "link": it["link"], "stream": stream})

    # trending: same story in 3+ different sources within 24h
    trending = []
    recent = [r for r in state["recent"] if r["t"] > NOW - 24 * 3600]
    for r in [x for x in recent if x["t"] == NOW]:
        rt = set(r["tok"])
        if len(rt) < 3:
            continue
        group = [x for x in recent if len(rt & set(x["tok"])) >= 3]
        if len({x["src"] for x in group}) >= 3:
            shared = set.intersection(*[set(x["tok"]) for x in group[:3]]) or rt
            ckey = h(" ".join(sorted(shared)))
            if ckey not in state["clusters"]:
                state["clusters"][ckey] = NOW
                streams = [x.get("stream", cfg["default_stream"]) for x in group]
                sid = max(set(streams), key=streams.count)
                trending.append((sid, [{"source": x["src"], "title": x["title"], "link": x["link"]} for x in group], shared))

    stream_names = " and ".join(f"{st['emoji']} *{st['title']}*" for st in cfg["streams"].values())
    if first_run:
        state["started"] = NOW
        working = sum(1 for s in sources if s["name"] in results)
        post(f":white_check_mark: *News Radar is live.* Tracking {len(sources)} sources ({working} reachable right now) "
             f"in {len(cfg['streams'])} streams: {stream_names}.\n"
             f"• Instant alerts: official launches, leaks, search and ads updates, and stories trending across 3+ sources\n"
             f"• Digest for each stream every {cfg['digest_every_hours']:g} hours, with an AI summary when a key is set\n"
             f"• Checks run every 15 minutes. Existing items were skipped, so only news from now on will appear.")
    else:
        if upgraded:
            n_mkt = sum(1 for s in sources if cfg["lane_stream"].get(s["lane"]) == "marketing")
            post(f":arrows_counterclockwise: *News Radar upgraded.* Now {len(sources)} sources in {len(cfg['streams'])} streams: "
                 f"{stream_names}.\nThe Marketing Radar has {n_mkt} dedicated sources (Google Search Central, Search Console, "
                 f"core updates, AI Mode and AI Overviews, GEO/AEO, Google and Meta ads, Claude for marketing, developer "
                 f"marketing, creator marketing, new tools) and also picks marketing stories out of every tech feed. "
                 f"It gets its own alerts, digest and AI summary.", MAIN_WEBHOOK)
        for sid, cl, shared in trending[:5]:
            post(trending_text(cfg, sid, cl, shared), webhook_for(cfg, sid))
        order = {sid: n for n, sid in enumerate(cfg["streams"])}
        instant.sort(key=lambda i: (order.get(i["stream"], 9), i.get("priority", "P3")))
        # skip alerts that repeat a story already alerted in the last 24 hours (same story from another outlet)
        alerted = [set(tokens(p["title"])) for p in state["posted"] if p["t"] > NOW - 86400]
        fresh = []
        for it in instant:
            tok = tokens(it["title"])
            if len(tok) >= 4 and any(len(tok & a) / max(1, min(len(tok), len(a))) >= 0.7 for a in alerted):
                digest.append(it)
                continue
            alerted.append(tok)
            fresh.append(it)
        instant = fresh
        cap = int(cfg["max_instant_per_run"])
        for it in instant[:cap]:
            post(instant_text(cfg, it), webhook_for(cfg, it["stream"]))
            remember_posted(state, it, it["lanes"].keys())
            for other in it["lanes"]:          # also list it in other streams' digests
                if other != it["stream"]:
                    digest.append(dict(it, only_streams=[other]))
        digest.extend(instant[cap:])
        for it in digest:
            only = it.pop("only_streams", None)
            it["streams"] = only or list(it["lanes"].keys())
        state["queue"].extend(digest)
        if FORCE_DIGEST or NOW - state["last_digest"] >= float(cfg["digest_every_hours"]) * 3600:
            all_ok = True
            for sid in cfg["streams"]:
                items = [dict(i) for i in state["queue"] if sid in (i.get("streams") or [i.get("stream") or
                         cfg["lane_stream"].get(i.get("lane"), cfg["default_stream"])])]
                for i in items:
                    i.setdefault("lanes", {sid: i.get("lane")})
                    i.setdefault("stream", sid)
                all_ok = send_digest(cfg, state, sid, items) and all_ok
                for i in items:
                    if i.get("key") and not any(p["key"] == i["key"] for p in state["posted"][-300:]):
                        remember_posted(state, i, [sid])
            if all_ok:
                state["queue"] = []
                state["last_digest"] = NOW
        if NOW - state["last_health_report"] >= 7 * 86400:
            health_report(cfg, state, sources)

    if PREVIEW:
        # One-off sample of the last 24 hours per stream so the format can be checked (does not affect normal posting)
        samples = {sid: [] for sid in cfg["streams"]}
        for s in sources:
            if s["name"] not in results:
                continue
            items = results[s["name"]][0]
            if s.get("keywords"):
                items = keep_matching(s, items)
            for it in [x for x in items if x.get("ts") and NOW - x["ts"] <= 24 * 3600][:4]:
                stream, lane, lanes = classify(cfg, s, dict(it))
                row = dict(it, source=s["name"], lane=lane, stream=stream, lanes=lanes, priority=s.get("priority", "P3"),
                           _instant=bool(s.get("instant")))
                for sid in lanes:
                    samples[sid].append(row)
        for sid, rows in samples.items():
            rows.sort(key=lambda i: (not i["_instant"], i["priority"]))
            rows = dedupe(rows)[:45 if sid == cfg.get("routes_into") else 35]
            st = cfg["streams"][sid]
            send_digest(cfg, state, sid, rows,
                        title=f":eyes: *Preview: {st['title']}, last 24 hours* · {len(rows)} items · {fmt_time(cfg, NOW)}\n"
                              f"_A one-off sample so you can see this stream. Alerts and digests run automatically from here._")

    state["version"] = VERSION
    write_feeds(cfg, state)
    save_state(state)
    print(f"Done: {len(results)}/{len(sources)} sources OK, {len(instant)} instant, {len(digest)} queued, "
          f"{len(trending)} trending, queue={len(state['queue'])}, dry_run={DRY}")


if __name__ == "__main__":
    main()
