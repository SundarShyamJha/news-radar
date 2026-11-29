# News Radar

A free news robot for Slack (or Discord). Every 15 minutes it checks 200+ sources (official blogs, release notes, search engine updates, ad platforms, Google News searches, Hacker News, Product Hunt, YouTube channels, Telegram channels, sitemaps and plain web pages) and posts what's new to your channel.

It runs on GitHub Actions, so it keeps working when your laptop is off. No server, no paid tools.

## What you get in Slack

- **Two streams**, each with its own alerts, digest and AI summary:
  - **Marketing Radar:** Google and Bing search updates, Search Console, core updates, AI Mode and AI Overviews, GEO/AEO and AI visibility, SEO, Google/Meta/LinkedIn/Reddit/ChatGPT ads, Claude and AI for marketing, developer marketing and DevRel, creator and community marketing, new marketing tools.
  - **AI & Tech Radar:** AI lab launches (Claude, OpenAI, Gemini), pre-launch leaks, MCP and agents, GitHub and open source, developer tools, funding, Hacker News and Techmeme.
- **Instant alerts** for official launches, leaks, search and ads updates, and any story picked up by 3+ sources at once.
- **A digest per stream every 3 hours**, grouped by topic, with a short AI summary at the top (Claude or Gemini, optional).
- **Its own RSS feeds** of everything it found, so you can also read it in any RSS reader.
- **A weekly health check** listing any source that stopped working.

## Set it up in 5 minutes

1. **Copy this repository.** Click **Use this template** (or **Fork**) and make the copy **public**. GitHub Actions is free for public repositories.
2. **Make a Slack webhook.** Go to api.slack.com/apps, then **Create New App**, **From scratch**. Open **Incoming Webhooks**, switch it on, click **Add New Webhook**, pick your channel and copy the URL.
3. **Add the webhook as a secret.** In your repository: **Settings**, **Secrets and variables**, **Actions**, **New repository secret**. Name it `SLACK_WEBHOOK_URL` and paste the URL.
4. **(Optional) Add an AI key for summaries.** Add `GEMINI_API_KEY` (free from aistudio.google.com) or `ANTHROPIC_API_KEY` (from console.anthropic.com). If both are set, Claude is used first.
5. **Start it.** Open the **Actions** tab, enable workflows if asked, click **News Radar**, then **Run workflow** and tick **Post a preview of the last 24 hours of news**.

That's it. From now on it runs by itself every 15 minutes.

## Make it yours

| What | Where |
|---|---|
| Team name and what your team cares about (used by the AI summary) | `config.yaml`, `team` |
| Streams, their lanes, and which words trigger an instant alert | `config.yaml`, `streams` |
| Which words move a story into the marketing stream | `config.yaml`, `marketing_routes` |
| Digest frequency, time zone | `config.yaml` |
| Add, remove or edit sources | `sources.yaml` (copy an entry, change name, url and lane) |
| Send a stream to its own channel | Add a secret `SLACK_WEBHOOK_URL_MARKETING` or `SLACK_WEBHOOK_URL_TECH` |
| Use Discord instead of Slack | Use a Discord webhook URL as the secret; formatting is converted automatically |

Any keyword can become a source: a Google News search feed looks like
`https://news.google.com/rss/search?q=YOUR+WORDS+when:2d&hl=en-US&gl=US&ceid=US:en`.

## Secrets and variables

| Name | Type | Required | What it does |
|---|---|---|---|
| `SLACK_WEBHOOK_URL` | Secret | Yes | Where posts go (Slack or Discord webhook) |
| `SLACK_WEBHOOK_URL_MARKETING` | Secret | No | Separate channel for the Marketing Radar |
| `SLACK_WEBHOOK_URL_TECH` | Secret | No | Separate channel for the AI & Tech Radar |
| `ANTHROPIC_API_KEY` | Secret | No | Claude writes the digest summaries |
| `GEMINI_API_KEY` | Secret | No | Gemini writes the digest summaries (used if no Claude key) |
| `CLAUDE_MODEL`, `GEMINI_MODEL` | Variable | No | Pin a model; otherwise the newest small model is picked automatically |
| `DIGEST_EVERY_HOURS` | Variable | No | Overrides `digest_every_hours` in config.yaml |

## The buttons on the Run workflow menu

- **Send the digests right now:** posts the waiting digests immediately.
- **Post a preview of the last 24 hours of news:** a one-off sample for each stream.
- **Only test every source:** checks all sources and lists which ones work in the run log. Posts nothing.

## How it remembers what it already posted

After each run the robot saves its memory (`state.json`) and its RSS feeds to a branch called `radar-state`. That branch is overwritten each time, so the repository doesn't grow. Your RSS feeds are at:

```
https://raw.githubusercontent.com/<you>/<repo>/radar-state/feeds/marketing.xml
https://raw.githubusercontent.com/<you>/<repo>/radar-state/feeds/tech.xml
https://raw.githubusercontent.com/<you>/<repo>/radar-state/feeds/all.xml
```

## Run it somewhere other than GitHub

It's one Python script. On any always-on machine (a VPS, a Raspberry Pi):

```bash
pip install -r requirements.txt
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
python radar.py --check        # test the sources
python radar.py                # one run
# then add to crontab:  */15 * * * *  cd /path/to/news-radar && python radar.py
```

The memory is kept in `state/state.json` on that machine.

## Full guide

See [docs/GUIDE.md](docs/GUIDE.md) for how every part works, every dependency, a step-by-step manual rebuild, routine checks and troubleshooting.

## License

MIT. See [LICENSE](LICENSE).
