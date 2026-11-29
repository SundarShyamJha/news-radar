#!/usr/bin/env python3
"""News Radar: checks every source in sources.yaml and posts new items to Slack.

Runs on GitHub Actions every 15 minutes (see .github/workflows/radar.yml).
- Instant alerts: sources marked instant, P1 items with hot keywords, and stories
  trending across 3+ sources.
- Digest: everything else, grouped by lane, every few hours.
- Optional: a short AI summary on each digest if GEMINI_API_KEY is set.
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
import time

import feedparser
import requests
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(ROOT, "state", "state.json")
SOURCES_PATH = os.path.join(ROOT, "sources.yaml")

WEBHOOK = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip()
IN_CI = os.environ.get("GITHUB_ACTIONS") == "true"
DRY = os.environ.get("DRY_RUN") == "1" or not WEBHOOK
FORCE_DIGEST = os.environ.get("FORCE_DIGEST", "").lower() == "true"
PREVIEW = os.environ.get("PREVIEW", "").lower() == "true"
DIGEST_HOURS = float(os.environ.get("DIGEST_EVERY_HOURS", "3"))
MAX_INSTANT = int(os.environ.get("MAX_INSTANT_PER_RUN", "25"))
MAX_AGE_HOURS = 72
NOW = time.time()

BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
REDDIT_UA = "news-radar/1.0 (personal news feed)"

HOT = re.compile(r"\b(claude|anthropic|openai|chatgpt|gpt-?\d|gemini|mcp|model context protocol|"
                 r"agent(s|ic)?|rag|ai overviews?|ai mode|geo|aeo|ai visibility|llms\.txt|"
                 r"reddit answers|copilot|codex|cursor|launch(es|ed)?|introduc(es|ing)|announc(es|ed|ing)|"
                 r"releas(es|ed)|leak(s|ed)?|spotted|acquir(es|ed)|raises?)\b", re.I)

LANE_EMOJI = {
    "Pre-launch leaks": ":eyes:", "AI labs: official first-party": ":rocket:",
    "AI search, SEO, AEO/GEO": ":mag:", "Builder chatter & aggregators": ":speech_balloon:",
    "Keyword alerts": ":bell:", "Daily curation (newsletters)": ":newspaper:",
    "YouTube creators (AI news & tools)": ":tv:", "Developer marketing, PLG & GTM": ":dart:",
    "GitHub & open source": ":octocat:", "B2B influencer & creator economy": ":star2:",
    "Reddit marketing": ":large_orange_circle:", "Instagram, Telegram & LinkedIn": ":iphone:",
    "Mainstream tech press": ":globe_with_meridians:", "Events & calendars": ":calendar:",
    "Communities (Slack, Discord, forums)": ":busts_in_silhouette:",
}

STOP = set("""a an the and or but for nor of on in at to from by with without into onto over under about as is are was were be been
being this that these those it its it's you your we our they their he she his her them i me my not no yes new now just more most
very can will would should could may might must has have had do does did done how what why when where who which while than then
there here up down out off all any some each every other such only own same so too s t don isn aren wasn weren hasn haven
says said say report reports according update updates via video watch live today week weekly daily year years first after before
also get gets got make makes made use uses using one two three amp quot com www https http""".split())


# ---------------------------------------------------------------- helpers
def h(text):
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:14]


def clean(text):
    text = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def slack_escape(text):
    text = (text or "").replace("\u2014", " - ").replace("\u2013", "-")
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "/")


def norm_link(link):
    link = (link or "").strip()
    link = re.sub(r"[?&](utm_[^=&]+|ref|source)=[^&#]*", "", link)
    return link.rstrip("/").lower()


def tokens(title):
    words = re.findall(r"[a-z0-9][a-z0-9.\-+]*", title.lower())
    return {w.strip(".-") for w in words if len(w) >= 3 and w not in STOP and not w.isdigit()}


def fmt_ist(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime("%d %b, %I:%M %p IST")


def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH) as f:
            s = json.load(f)
    else:
        s = {}
    for k, v in {"seen": {}, "pages": {}, "sitemaps": {}, "known_sources": [], "queue": [], "last_digest": NOW,
                 "recent": [], "clusters": {}, "health": {}, "last_health_report": NOW, "started": None,
                 "gemini_model": ""}.items():
        s.setdefault(k, v)
    return s


def save_state(s):
    cutoff_seen = NOW - 45 * 86400
    s["seen"] = {k: v for k, v in s["seen"].items() if v > cutoff_seen}
    s["recent"] = [r for r in s["recent"] if r["t"] > NOW - 36 * 3600][-3000:]
    s["clusters"] = {k: v for k, v in s["clusters"].items() if v > NOW - 3 * 86400}
    s["queue"] = s["queue"][-1500:]
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(s, f, separators=(",", ":"), sort_keys=True)


# ---------------------------------------------------------------- fetching
import threading
from urllib.parse import urlparse

_HOST_LOCKS = {}
_HOST_LOCKS_GUARD = threading.Lock()


def _host_sem(url):
    host = urlparse(url).netloc
    with _HOST_LOCKS_GUARD:
        if host not in _HOST_LOCKS:
            # one request at a time per site, so sites like hnrss and Google News don't rate-limit us
            _HOST_LOCKS[host] = threading.Semaphore(1)
        return _HOST_LOCKS[host]


def fetch(url):
    ua = REDDIT_UA if "reddit.com" in url else BROWSER_UA
    last = None
    tries = 1 if "reddit.com" in url else 2   # Reddit rate-limits bots; fail fast instead of waiting
    for attempt in range(tries):
        with _host_sem(url):
            try:
                r = requests.get(url, headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"}, timeout=(45 if "hnrss" in url else 25))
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
        if not title and not link:
            continue
        items.append({"key": h(norm_link(link) or src["name"] + title), "title": title or link, "link": link,
                      "ts": entry_time(e), "summary": clean(e.get("summary", ""))[:280]})
    return items


def parse_telegram(src, text):
    items = []
    for chunk in text.split('data-post="')[1:]:
        post = chunk[:chunk.find('"')]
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
        link = f"https://t.me/{post}"
        cut = re.search(r"^(.{40,140}?[.!?])\s", body)
        title = cut.group(1) if cut else body[:140]
        items.append({"key": h(link), "title": title, "link": link, "ts": ts, "summary": body[len(title):len(title) + 300].strip()})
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
    lines = page_lines(text)
    if not lines:
        raise RuntimeError("no readable text")
    old = set(state["pages"].get(src["name"], []))
    hashes = [h(l) for l in lines]
    new = [l for l, hh in zip(lines, hashes) if hh not in old]
    merged = list(dict.fromkeys(hashes + list(old)))[:6000]
    state["pages"][src["name"]] = merged
    if first or not new:
        return []
    if len(new) > 40:
        summary = "The page changed a lot (possible redesign). First new lines: " + " / ".join(new[:3])
    else:
        summary = " / ".join(new[:6])
    return [{"key": h(src["name"] + "|".join(new[:10])), "title": f"{src['name']} has new content",
             "link": src["url"], "ts": NOW, "summary": summary[:900]}]


def check_sitemap(src, text, state, first):
    if "<sitemapindex" in text:
        raise RuntimeError("sitemap index not supported")
    urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text)
    if not urls:
        raise RuntimeError("no URLs in sitemap")
    old = set(state["sitemaps"].get(src["name"], []))
    hashes = [h(u) for u in urls]
    new = [u for u, hh in zip(urls, hashes) if hh not in old]
    state["sitemaps"][src["name"]] = list(dict.fromkeys(hashes + list(old)))[:20000]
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


# ---------------------------------------------------------------- slack
def post(text):
    if DRY:
        print("\n----- SLACK (dry run) -----\n" + text)
        return True
    for attempt in range(4):
        r = requests.post(WEBHOOK, json={"text": text, "unfurl_links": False, "unfurl_media": False}, timeout=20)
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", "5")) + 1)
            continue
        if r.status_code != 200:
            print(f"Slack error {r.status_code}: {r.text[:200]}")
            return False
        time.sleep(1.1)
        return True
    return False


def instant_text(item):
    emoji = LANE_EMOJI.get(item["lane"], ":small_blue_diamond:")
    lines = [f"{emoji} *{slack_escape(item['title'])}*"]
    if item.get("summary"):
        lines.append(slack_escape(item["summary"][:400]))
    lines.append(f"<{item['link']}|Open> · _{slack_escape(item['source'])}_ · {item['lane']} · {item['service']}")
    return "\n".join(lines)


def trending_text(cluster_items, shared):
    lines = [f":fire: *Trending across {len({c['source'] for c in cluster_items})} sources:* {slack_escape(', '.join(sorted(shared)[:6]))}"]
    for c in cluster_items[:6]:
        lines.append(f"• <{c['link']}|{slack_escape(c['title'][:150])}> · _{slack_escape(c['source'])}_")
    lines.append("_Same story picked up by several independent sources. Good candidate for a quick news post._")
    return "\n".join(lines)


# ---------------------------------------------------------------- gemini (optional)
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


def gemini_summary(items, state):
    if not GEMINI_KEY or not items:
        return ""
    try:
        model = gemini_pick_model(state)
        heads = "\n".join(f"- [{i['lane']}] {i['source']}: {i['title']}" for i in items[:200])
        prompt = ("You brief the team at Infrasity, a developer marketing agency (developer marketing, AEO/GEO, GitHub "
                  "marketing, Reddit marketing, B2B influencer marketing, technical writing, video). From these headlines, "
                  "write at most 5 bullets: the biggest stories and the ones worth a quick Infrasity news post. Use only facts "
                  "stated in the headlines, never add details, names or claims that are not in them. Each bullet "
                  "under 25 words, plain text, start each with '• ', no em dashes, no intro line.\n\n" + heads)
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                          headers={"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
                          json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
        if r.status_code != 200:
            print(f"Gemini error {r.status_code}: {r.text[:200]}")
            if r.status_code == 404:
                state["gemini_model"] = ""
            return ""
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        return text.replace("—", ", ")
    except Exception as e:
        print(f"Gemini skipped: {e}")
        return ""


# ---------------------------------------------------------------- digest
def send_digest(state, lanes_order, items=None, title=None):
    preview = items is not None
    q = items if preview else state["queue"]
    if not q:
        if not preview:
            state["last_digest"] = NOW
        return
    q.sort(key=lambda i: (lanes_order.get(i["lane"], 99), i.get("priority", "P3"), -(i.get("ts") or 0)))
    header = title or f":newspaper: *News digest* · {len(q)} new items · {fmt_ist(NOW)}"
    ai = gemini_summary(q, state)
    blocks = [header]
    if ai:
        blocks.append(":brain: *What's hot (AI summary)*\n" + slack_escape(ai))
    current_lane = None
    for i in q:
        if i["lane"] != current_lane:
            current_lane = i["lane"]
            n = sum(1 for x in q if x["lane"] == current_lane)
            blocks.append(f"\n{LANE_EMOJI.get(current_lane, ':small_blue_diamond:')} *{current_lane}* ({n})")
        blocks.append(f"• <{i['link']}|{slack_escape(i['title'][:160])}> · _{slack_escape(i['source'])}_")
    # split into Slack-sized messages
    msgs, cur = [], ""
    for b in blocks:
        if len(cur) + len(b) + 1 > 3500:
            msgs.append(cur)
            cur = ""
        cur += b + "\n"
    if cur.strip():
        msgs.append(cur)
    ok = True
    for idx, m in enumerate(msgs):
        if len(msgs) > 1 and idx > 0:
            m = f"_(digest part {idx + 1} of {len(msgs)})_\n" + m
        ok = post(m) and ok
    if ok and not preview:
        state["queue"] = []
        state["last_digest"] = NOW


def health_report(state, sources):
    total = len(sources)
    failing = [(n, v) for n, v in state["health"].items() if v.get("fail", 0) >= 4 and n in {s["name"] for s in sources}]
    lines = [f":stethoscope: *Weekly source check:* {total - len(failing)} of {total} sources working."]
    if failing:
        lines.append("Not reachable for an hour or more (edit or remove them in sources.yaml):")
        for n, v in sorted(failing)[:40]:
            lines.append(f"• {slack_escape(n)} ({slack_escape(v.get('err', ''))[:60]})")
    post("\n".join(lines))
    state["last_health_report"] = NOW


# ---------------------------------------------------------------- main
def main():
    sys.stdout.reconfigure(line_buffering=True)  # show log lines live on GitHub
    if IN_CI and not WEBHOOK:
        print("SLACK_WEBHOOK_URL secret is missing. Add it in Settings > Secrets and variables > Actions.")
        sys.exit(1)
    with open(SOURCES_PATH) as f:
        sources = yaml.safe_load(f)["sources"]
    lanes_order = {}
    for s in sources:
        lanes_order.setdefault(s["lane"], len(lanes_order))
    state = load_state()
    first_run = state["started"] is None

    results = {}
    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(run_source, s, state): s for s in sources}
        for fut in cf.as_completed(futs):
            s = futs[fut]
            hl = state["health"].setdefault(s["name"], {"fail": 0})
            try:
                results[s["name"]] = fut.result()
                hl["fail"], hl["last_ok"], hl["err"] = 0, NOW, ""
            except Exception as e:
                hl["fail"] = hl.get("fail", 0) + 1
                hl["err"] = str(e)[:80]
                print(f"[fail] {s['name']}: {e}")

    instant, digest = [], []
    for s in sources:
        if s["name"] not in results:
            continue
        items, first = results[s["name"]]
        if s.get("keywords") and not first:
            kw = re.compile(s["keywords"], re.I)
            items = [it for it in items if kw.search(it["title"] + " " + it.get("summary", ""))]
        if first:
            for it in items:
                state["seen"][it["key"]] = NOW
            state["known_sources"].append(s["name"])
            continue
        taken = 0
        for it in items:
            if it["key"] in state["seen"]:
                continue
            if taken >= s.get("max_per_run", 40):
                state["seen"][it["key"]] = NOW
                continue
            state["seen"][it["key"]] = NOW
            if it.get("ts") and NOW - it["ts"] > MAX_AGE_HOURS * 3600:
                continue
            tkey = h(re.sub(r"\W+", "", it["title"].lower()))
            if tkey in state["seen"]:
                continue
            state["seen"][tkey] = NOW
            it.update(source=s["name"], lane=s["lane"], service=s["service"], priority=s.get("priority", "P3"))
            is_hot = s.get("instant") or (s.get("priority") == "P1" and HOT.search(it["title"] or ""))
            (instant if is_hot else digest).append(it)
            taken += 1
            state["recent"].append({"t": NOW, "src": s["name"], "tok": sorted(tokens(it["title"])),
                                    "title": it["title"][:160], "link": it["link"]})

    # trending: same story in 3+ different sources within 24h
    trending = []
    recent = [r for r in state["recent"] if r["t"] > NOW - 24 * 3600]
    for r in [x for x in recent if x["t"] == NOW]:
        rt = set(r["tok"])
        if len(rt) < 3:
            continue
        group = [x for x in recent if len(rt & set(x["tok"])) >= 3]
        srcs = {x["src"] for x in group}
        if len(srcs) >= 3:
            shared = set.intersection(*[set(x["tok"]) for x in group[:3]]) or rt
            ckey = h(" ".join(sorted(shared)))
            if ckey not in state["clusters"]:
                state["clusters"][ckey] = NOW
                trending.append(([{"source": x["src"], "title": x["title"], "link": x["link"]} for x in group], shared))

    if first_run:
        state["started"] = NOW
        working = sum(1 for s in sources if s["name"] in results)
        post(f":white_check_mark: *News Radar is live.* Tracking {len(sources)} sources ({working} reachable right now).\n"
             f"• Instant alerts: leaks, official launches, release-note changes, Google Search updates and stories trending across 3+ sources\n"
             f"• Digest: everything else, grouped by topic, every {DIGEST_HOURS:g} hours\n"
             f"• Checks run every 15 minutes. Today's existing items were skipped, so only news from now on will appear.")
    else:
        for cl, shared in trending[:5]:
            post(trending_text(cl, shared))
        instant.sort(key=lambda i: (i.get("priority", "P3"), lanes_order.get(i["lane"], 99)))
        for it in instant[:MAX_INSTANT]:
            post(instant_text(it))
        digest.extend(instant[MAX_INSTANT:])
        state["queue"].extend(digest)
        if FORCE_DIGEST or NOW - state["last_digest"] >= DIGEST_HOURS * 3600:
            send_digest(state, lanes_order)
        if NOW - state["last_health_report"] >= 7 * 86400:
            health_report(state, sources)

    if PREVIEW:
        # Sample of the last 24 hours so the format can be checked straight away (does not affect normal posting)
        sample = []
        for s in sources:
            if s["name"] not in results:
                continue
            items = results[s["name"]][0]
            if s.get("keywords"):
                kw = re.compile(s["keywords"], re.I)
                items = [it for it in items if kw.search(it["title"] + " " + it.get("summary", ""))]
            recent_items = [it for it in items if it.get("ts") and NOW - it["ts"] <= 24 * 3600][:3]
            for it in recent_items:
                it.update(source=s["name"], lane=s["lane"], service=s["service"], priority=s.get("priority", "P3"))
                sample.append(it)
        instant_names = {x["name"] for x in sources if x.get("instant")}
        sample.sort(key=lambda i: (i["source"] not in instant_names, i.get("priority", "P3"), lanes_order.get(i["lane"], 99)))
        sample = sample[:60]
        send_digest(state, lanes_order, items=sample,
                    title=f":eyes: *Preview: top news from the last 24 hours* · {len(sample)} items · {fmt_ist(NOW)}\n"
                          f"_A one-off sample so you can see the format. Instant alerts and the 3-hourly digest run automatically from here._")

    save_state(state)
    ok = len(results)
    print(f"Done: {ok}/{len(sources)} sources OK, {len(instant)} instant, {len(digest)} queued, "
          f"{len(trending)} trending, queue={len(state['queue'])}, dry_run={DRY}")


if __name__ == "__main__":
    main()
