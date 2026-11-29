# News Radar

A free robot that checks about 190 news sources every 15 minutes and posts new items to a Slack channel. It runs on GitHub Actions, which costs nothing for public repositories.

## What lands in Slack

1. **Instant alerts:** pre-launch leaks (TestingCatalog, lab sitemaps), official launches from Anthropic, OpenAI and Google, changes to the Claude, ChatGPT and Gemini release-notes pages, Google Search updates, and any story picked up by 3 or more sources at once (marked "Trending").
2. **Digest every 3 hours:** everything else, grouped by topic (AI search, developer marketing, GitHub, creators, Reddit, newsletters, YouTube and more).
3. **Weekly source check:** a list of any sources that stopped working, so nothing goes missing quietly.

## Files in this repo

1. `sources.yaml` lists every source. This is the only file you need to edit.
2. `radar.py` is the robot.
3. `.github/workflows/radar.yml` tells GitHub to run the robot every 15 minutes.
4. `state/state.json` is the robot's memory of what it already posted. Don't edit it.

## One-time setup

1. **Slack webhook:** in the Slack app settings (api.slack.com/apps), the News Radar app has an Incoming Webhook for the news channel. Copy its URL.
2. **Save it in GitHub:** in this repo go to Settings, then Secrets and variables, then Actions, then New repository secret. Name it `SLACK_WEBHOOK_URL` and paste the URL.
3. **Optional AI summary:** create a free API key at aistudio.google.com (Get API key). Add a second secret named `GEMINI_API_KEY`. Each digest then starts with a short "What's hot" summary. Without it, everything still works.
4. **Start it:** go to the Actions tab, open News Radar, click Run workflow. The first run posts a "News Radar is live" message and remembers today's items, so only fresh news is posted from then on.

## Everyday changes

1. **Add a source:** open `sources.yaml`, click the pencil icon, copy any entry, change `name` and `url`, and click Commit changes. Use `type: feed` for RSS links, `type: page` to watch any web page for new lines.
2. **Remove a source:** delete its entry and commit.
3. **Send something instantly instead of in the digest:** set `instant: true` on that source.
4. **Only keep items with certain words:** add a line like `keywords: "claude|mcp|agent"` to a source.
5. **Change digest timing:** Settings, then Secrets and variables, then Actions, then the Variables tab. Add `DIGEST_EVERY_HOURS` with a value like `2` or `6`.
6. **Send the digest now:** Actions tab, News Radar, Run workflow, tick "Send the digest right now".
7. **Pause it:** Actions tab, News Radar, the "..." menu, Disable workflow. Enable it again the same way.

## Useful feed formats

1. YouTube channel: `https://www.youtube.com/feeds/videos.xml?channel_id=CHANNEL_ID`
2. Hacker News search with traction: `https://hnrss.org/newest?q=YOUR+WORDS&points=50`
3. Google News search: `https://news.google.com/rss/search?q=YOUR+WORDS&hl=en-US&gl=US&ceid=US:en`
4. GitHub repo releases: `https://github.com/OWNER/REPO/releases.atom`
5. Newsletter with no feed: create an address at kill-the-newsletter.com, subscribe with it, and add the feed link it gives you.

## Known limits

1. X (Twitter) has no free feed, so X accounts are not included. AINews (in the sources) summarises AI posts from X daily.
2. Reddit blocks many automated requests. If the weekly check lists Reddit sources as failing, set up free keyword alerts at f5bot.com instead.
3. GitHub can delay scheduled runs by a few minutes when it's busy.
