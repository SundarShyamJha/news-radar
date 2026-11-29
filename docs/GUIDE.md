# News Radar: Complete Guide

How the robot works, what it depends on, how to rebuild it by hand, and how to keep it healthy.

## 1. What News Radar does

News Radar is a small Python robot that reads more than 200 news sources every 15 minutes and posts anything new to a Slack channel. Nobody has to open a browser, run a script or keep a laptop on.

It sorts everything into two streams:

- **Marketing Radar:** Google and Bing search updates, Search Console, core and spam updates, AI Mode and AI Overviews, GEO/AEO and AI visibility, SEO, ads platforms (Google, Microsoft, Meta, LinkedIn, Reddit, TikTok, ChatGPT ads), Claude and AI for marketing, developer marketing and DevRel, creator and community marketing, and new marketing tools.
- **AI & Tech Radar:** AI lab launches (Claude, OpenAI, Gemini), pre-launch leaks, MCP and agent tooling, GitHub and open source, developer tools, funding, Hacker News, Techmeme and newsletters.

Each stream gets three kinds of posts:

- **Instant alerts** for official launches, leaks, search and ads updates, and any story that 3 or more independent sources pick up within 24 hours.
- **A digest every 3 hours**, grouped by topic (lane), with a 5-bullet AI summary at the top.
- **A weekly health check** that lists any source that has stopped working.

It also publishes its own RSS feeds of everything it found, so the same news can be read in any RSS reader.

## 2. Where it runs and what it depends on

**Short answer:** it does not depend on your laptop, on this Claude chat, or on anyone pressing a button. It runs on GitHub's servers (GitHub Actions) every 15 minutes, so alerts arrive even when your laptop is off.

**Is it completely independent of the cloud?** No software can post news while every computer you own is switched off unless it runs on someone's always-on computer. Here that computer is GitHub's. If you prefer your own machine, the same script runs on any always-on Linux box with one cron line (section 13). Then it depends only on that machine and your internet connection.

What each part depends on, and what happens if it fails:

| Part | What it is | Cost | If it stops working |
|---|---|---|---|
| GitHub Actions | Runs the robot every 15 minutes | Free for public repositories | No checks run. Your memory and settings stay safe in the repository. |
| Slack incoming webhook | The address the robot posts to | Free on every Slack plan | Posts fail and show as errors in the run log. Nothing else breaks. |
| Gemini or Claude API key | Writes the AI summary on digests | Gemini has a free tier; Claude is paid per use | Digests still post, just without the summary. |
| The news sources | Public RSS feeds, pages and search feeds | Free | That one source shows in the weekly health check. The rest carry on. |
| Python packages | feedparser, requests, PyYAML | Free, installed on each run | The run fails and GitHub emails the repository owner. |
| Unofficial feeds | A few community-made feeds for sites without RSS (Anthropic news, Claude blog) | Free | If the maintainer stops, those sources fail. The robot also watches Anthropic's sitemap and release notes pages directly, so launches are still caught. |

Nothing here needs a login, a paid tool or a server you manage.

## 3. What happens in each 15-minute check

1. GitHub starts a fresh virtual machine and downloads the repository.
2. It loads the robot's memory (`state.json`) from the `radar-state` branch. The memory lists every item already seen, so nothing is posted twice.
3. The robot fetches all sources at the same time (16 in parallel, one request at a time per website so no site rate-limits it).
4. For each source it reads the new items. Four types are supported:
   - **feed:** any RSS or Atom feed, including Google News search feeds and YouTube channel feeds
   - **page:** any web page; the robot remembers every line and reports lines that are new (this turns pages without RSS, like release notes, into feeds)
   - **sitemap:** reports new URLs in a sitemap, which often appear before a launch is announced
   - **telegram:** reads public Telegram channels through their t.me/s/ web view
5. It drops items it has already seen, items older than 72 hours, and repeats of the same headline from another outlet.
6. It sorts each item into a stream and lane (section 4).
7. It decides whether the item is an instant alert or waits for the digest (section 5).
8. It checks for trending stories: 3 or more different sources sharing at least 3 key words within 24 hours.
9. It posts instant alerts and trending stories to Slack.
10. If 3 hours have passed since the last digest, it posts each stream's digest with its AI summary.
11. It writes the RSS feeds and saves its memory back to the `radar-state` branch.
12. Once a month it makes a tiny "keep-alive" commit, because GitHub pauses scheduled workflows in public repositories after 60 days without activity.

A run takes about one minute.

## 4. How items are sorted into streams and lanes

Every source in `sources.yaml` has a lane. Each lane belongs to a stream in `config.yaml`.

| Stream | Lanes |
|---|---|
| Marketing Radar | Google & search engine updates · AI visibility & GEO/AEO · SEO news & breakthroughs · Ads & paid media · Claude & AI for marketing · Developer marketing, DevRel & GTM · Social, creator & community marketing · New marketing tools & launches |
| AI & Tech Radar | Pre-launch leaks · AI labs: official first-party · Builder chatter & aggregators · Keyword alerts · Daily curation (newsletters) · YouTube creators · GitHub & open source · Startups, funding & VC · Mainstream tech press · Communities · Events & calendars |

Three rules move items between lanes so marketing news is never buried in tech feeds:

- **Marketing routes:** if any headline, from any source, matches a marketing pattern in `config.yaml` (for example "core update", "Search Console", "AI Overviews", "Google Ads", "Claude ... marketing", "DevRel"), it moves to the matching Marketing Radar lane. A Hacker News post about a Google core update lands in the Marketing Radar.
- **Mixed sources:** broad sources (Search Engine Roundtable, Search Engine Journal, PPC Land, Google News searches) are marked `mixed: true`, so each item is sorted by its own headline. A Search Engine Roundtable post about Google Ads goes to Ads, not Google updates.
- **Also-streams:** official Claude and OpenAI sources post their instant alert in the AI & Tech Radar and are also listed in the Marketing Radar digest under "Claude & AI for marketing", so new Claude features reach the marketing view too.

Launch feeds (Product Hunt, Show HN, Launch HN) that match a marketing pattern go to "New marketing tools & launches".

## 5. What triggers an instant alert

An item is posted straight away when either is true:

- its source is marked `instant: true` (used for official, low-volume sources such as Google Search Central, the Google Search Status Dashboard, Google Ads & Commerce, Bing Webmaster, Claude and OpenAI release notes, TestingCatalog leaks, and company sitemaps), or
- its source is priority P1 and the headline matches the stream's `alert_regex` (for the Marketing Radar: core update, algorithm, Search Console, AI Mode, AI Overviews, Google Ads, ChatGPT ads, llms.txt, rolls out, launches, now available, new feature, deprecated, confirms and similar).

Safeguards keep alerts useful:

- at most 25 alerts per check; any extra wait for the digest
- if a story was already alerted in the last 24 hours from another outlet, the repeat goes to the digest instead
- trending stories (3+ sources) are posted once per story

Each alert shows the headline, a short summary, the source, the lane and the stream.

## 6. Digests and the AI summary

Every 3 hours each stream posts a digest of everything that was not an instant alert:

- grouped by lane, official and P1 sources first within each lane
- near-duplicate headlines removed
- at most 12 items per lane; longer lanes end with "+N more" and a link to the full RSS feed
- long digests are split into several Slack messages

If a Claude or Gemini key is set, the digest opens with "What's hot (AI summary)": up to 5 bullets chosen for your team, using the team description and the stream's focus from `config.yaml`. The prompt tells the model to use only facts stated in the headlines and never add details. If both keys are set, Claude is tried first and Gemini is the fallback. The model is picked automatically (the newest small model) unless you pin one with the `CLAUDE_MODEL` or `GEMINI_MODEL` variable.

## 7. The RSS feeds it publishes

After every run the robot writes three RSS feeds to the `radar-state` branch:

- Marketing Radar: `https://raw.githubusercontent.com/SundarShyamJha/news-radar/radar-state/feeds/marketing.xml`
- AI & Tech Radar: `https://raw.githubusercontent.com/SundarShyamJha/news-radar/radar-state/feeds/tech.xml`
- Everything: `https://raw.githubusercontent.com/SundarShyamJha/news-radar/radar-state/feeds/all.xml`

Each holds the latest 200 items the robot posted. Add them to Feedly, Inoreader or any reader, or feed them into another tool.

## 8. Files in the repository

| File | What it does |
|---|---|
| `radar.py` | The robot. One Python file, about 830 lines. |
| `config.yaml` | Team name and description, streams, lanes, alert words, marketing routes, digest timing, time zone. |
| `sources.yaml` | Every source: name, type, URL, lane, priority and optional filters. |
| `requirements.txt` | The three Python packages. |
| `.github/workflows/radar.yml` | Tells GitHub to run the robot every 15 minutes, load and save its memory, and offers the Run workflow buttons. |
| `README.md` | Quick setup for anyone who copies the repository. |
| `docs/GUIDE.md` | This guide. |
| `LICENSE` | MIT license (anyone may use and change it). |
| `state/heartbeat.txt` | Date of the last monthly keep-alive. |
| `radar-state` branch | The robot's memory and RSS feeds. Overwritten each run, so the repository never grows. |

The old `state/state.json` on the main branch is from the first version and is no longer used.

## 9. Rebuild it yourself, step by step

Use these steps to set it up from nothing, on a new account, or for another team.

1. **Create a GitHub account** at github.com if you don't have one.
2. **Create the repository.** Click **New repository**, name it `news-radar`, choose **Public**, tick **Add a README**, and create it. Public keeps GitHub Actions free.
3. **Add the files.** On the repository page click **Add file**, then **Upload files**, and drag in `radar.py`, `config.yaml`, `sources.yaml`, `requirements.txt`, `README.md` and `LICENSE`. Click **Commit changes**. Then click **Add file**, **Create new file**, type `.github/workflows/radar.yml` as the name, paste the workflow content, and commit.
4. **Create the Slack app.** Go to api.slack.com/apps, click **Create New App**, then **From scratch**. Name it "News Radar" and pick your workspace.
5. **Create the webhook.** In the app, open **Incoming Webhooks**, switch **Activate Incoming Webhooks** on, click **Add New Webhook to Workspace**, choose the channel (for you: #news-channel) and click **Allow**. Copy the webhook URL. Treat it like a password: anyone with it can post to your channel.
6. **Save the webhook in GitHub.** In the repository open **Settings**, **Secrets and variables**, **Actions**, then **New repository secret**. Name `SLACK_WEBHOOK_URL`, value the webhook URL, then **Add secret**.
7. **Add an AI key (optional).** For Gemini, open aistudio.google.com, click **Get API key**, create a key, and save it as a secret named `GEMINI_API_KEY`. For Claude, create a key at console.anthropic.com and save it as `ANTHROPIC_API_KEY`.
8. **Allow the workflow to save its memory.** In **Settings**, **Actions**, **General**, under **Workflow permissions**, choose **Read and write permissions** and save. (The workflow file also asks for this permission, so on most accounts it already works.)
9. **Turn on Actions.** Open the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
10. **Run it once.** Click **News Radar** on the left, then **Run workflow**, tick **Post a preview of the last 24 hours of news**, and click the green **Run workflow** button.
11. **Check Slack.** Within about a minute the channel shows "News Radar is live" and one preview per stream.

From then on GitHub runs it every 15 minutes by itself.

## 10. Settings you can change without touching code

| Setting | Where | Default |
|---|---|---|
| Team name and description for the AI summary | `config.yaml`, `team` | Infrasity |
| Time zone in messages | `config.yaml`, `timezone` | IST (+5.5) |
| Digest frequency | `config.yaml`, `digest_every_hours`, or the `DIGEST_EVERY_HOURS` variable | 3 hours |
| Oldest news accepted | `config.yaml`, `max_item_age_hours` | 72 hours |
| Alerts per check | `config.yaml`, `max_instant_per_run` | 25 |
| Items per lane in a digest | `config.yaml`, `max_per_lane_in_digest` | 12 |
| Words that trigger alerts | `config.yaml`, each stream's `alert_regex` | see file |
| Words that move items into Marketing Radar | `config.yaml`, `marketing_routes` | see file |
| Pin an AI model | Variables `CLAUDE_MODEL` or `GEMINI_MODEL` | picked automatically |

To edit a file on GitHub: open it, click the pencil icon, make the change, click **Commit changes**. The next run uses it.

## 11. Adding, removing or fixing a source

1. Open `sources.yaml` on GitHub and click the pencil icon.
2. Copy an existing entry and change it:

```yaml
- name: Google News: Search Console
  type: feed
  url: https://news.google.com/rss/search?q=%22Search+Console%22+when:3d&hl=en-US&gl=US&ceid=US:en
  lane: Google & search engine updates
  priority: P1
  instant: false
  max_per_run: 10
  mixed: true
```

3. Commit. The first time the robot sees a new source it quietly records what is already there, so you won't get a flood of old items. From the next check, only new items are posted.

Useful tricks:

- **Any keyword becomes a source** with a Google News search feed: `https://news.google.com/rss/search?q=YOUR+WORDS+when:2d&hl=en-US&gl=US&ceid=US:en`. Put phrases in `%22` quotes and join alternatives with `+OR+`.
- **Any YouTube channel** has a feed: `https://www.youtube.com/feeds/videos.xml?channel_id=CHANNEL_ID`.
- **A page with no RSS** (release notes, a changelog): use `type: page` and the robot reports new lines.
- **A noisy source:** add `keywords:` with words that must appear, for example `keywords: \b(seo|google|search)\b`. For YouTube, only titles are checked.
- **A busy search feed:** add `max_per_run: 10`.
- **Test before trusting:** open **Actions**, **Run workflow**, tick **Only test every source**. The run log lists every source as working or failing, with the reason.

To remove a source, delete its entry and commit.

## 12. Separate channels, or Discord

Both streams post to `SLACK_WEBHOOK_URL` by default, so everything lands in one channel. To split them:

1. Create a second channel in Slack, for example #marketing-radar.
2. In the same Slack app, open **Incoming Webhooks**, click **Add New Webhook to Workspace**, and pick the new channel.
3. Save that URL in GitHub as a secret named `SLACK_WEBHOOK_URL_MARKETING` (or `SLACK_WEBHOOK_URL_TECH` for the other stream).

To use Discord instead, create a webhook in the Discord channel's settings (**Integrations**, **Webhooks**) and save that URL as the secret. The robot converts the formatting automatically.

## 13. Running it on your own machine instead of GitHub

Use this if you want no dependency on GitHub. You need an always-on machine with Python 3.10 or newer: a small cloud server, a Raspberry Pi or an office computer that never sleeps.

```bash
git clone https://github.com/SundarShyamJha/news-radar.git
cd news-radar
pip install -r requirements.txt
export SLACK_WEBHOOK_URL="https://hooks.slack.com/services/..."
export GEMINI_API_KEY="..."            # optional
python radar.py --check                 # test the sources
python radar.py                         # one normal run
```

Then run `crontab -e` and add:

```
*/15 * * * * cd /home/you/news-radar && SLACK_WEBHOOK_URL="..." GEMINI_API_KEY="..." /usr/bin/python3 radar.py >> radar.log 2>&1
```

The memory is kept in `state/state.json` and the feeds in `feeds/` on that machine. Turn off the GitHub schedule (Actions, News Radar, the "..." menu, **Disable workflow**) so the two don't both post.

## 14. Routine checks

| When | Check | How |
|---|---|---|
| Daily, 10 seconds | Posts are arriving | Glance at the channel. Outside very quiet hours you should see digests every 3 hours. |
| Weekly | Health report | Every 7 days the robot posts "Weekly source check: X of Y sources working". Fix or remove anything listed. |
| Weekly | Runs are green | Open **Actions**. Most runs should show a green tick. GitHub also emails the owner when a run fails. |
| Monthly | Keep-alive happened | `state/heartbeat.txt` on the main branch should have changed in the last 30 days. |
| Monthly | Noise and gaps | If a lane is noisy, add `keywords` to its sources. If a topic is missing, add a Google News search feed for it. |
| Every 6 months | Secrets still valid | If summaries disappear, the AI key may have expired. Create a new one and update the secret. |

## 15. Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| No posts at all, runs are red | Webhook secret missing or wrong | Re-create the webhook in Slack and update `SLACK_WEBHOOK_URL`. |
| No posts, no runs in Actions | Schedule paused (60 quiet days) or Actions disabled | Open **Actions**, click **Enable workflow**, then run it once. |
| Runs start late or skip a slot | GitHub delays scheduled runs when it is busy | Normal. The next run catches everything up because items are kept for 72 hours. |
| Digest has no AI summary | Key missing, expired or over its free limit | Check the run log for "Gemini error" or "Claude error" and replace the key. |
| A source is listed as failing | The site changed its feed, blocks robots, or is down | Run **Only test every source**. Replace the URL (often a Google News `site:` search works), or delete the source. |
| The same story appears twice | Two outlets used very different headlines | Usually harmless. Raise the source's priority or remove the weaker source. |
| Too many alerts | A P1 source posts often and matches alert words | Set that source to `priority: P2`, or narrow `alert_regex` in `config.yaml`. |
| A whole lane is noise | A broad feed | Add `keywords` to that source or lower `max_per_run`. |
| "News Radar is live" posted again | The memory branch was deleted | Harmless. It rebuilds its memory without flooding old news. |

## 16. Turning it into an open-source project

The repository is already set up for other teams:

- **One config file** (`config.yaml`) holds everything team-specific; the code has no Infrasity details.
- **One required secret** (`SLACK_WEBHOOK_URL`). The AI key is optional, and it works with Claude or Gemini.
- **Slack or Discord**, one channel or one per stream.
- **No server and no database**: memory lives on a branch, and it runs on free GitHub Actions.
- **MIT license** and a README with a 5-minute setup.
- **A source checker** button so contributors can test new sources.

Before announcing it publicly:

1. Rename the repository and description to something generic if you like (for example "news-radar: free news alerts for Slack").
2. In `config.yaml`, change `team.name` and `team.about` to a neutral example, or keep Infrasity as a showcase.
3. In GitHub **Settings**, tick **Template repository** so others get a **Use this template** button.
4. Add topics such as `slack-bot`, `rss`, `github-actions`, `news`, `seo`, `marketing`.
5. Optionally add sample `sources.yaml` packs for other teams (for example "AI only", "SEO only", "fintech").

How another team installs it: click **Use this template**, add their `SLACK_WEBHOOK_URL` secret, edit `config.yaml`, and press **Run workflow**. That's all.

## 17. Known limits

- **X (Twitter)** has no free feed or API, so posts on X are not read directly. AINews and Techmeme summarise what is trending on X, and those are included.
- **Reddit** blocks automated readers from GitHub's servers. Reddit threads are covered through Google News searches of reddit.com instead.
- **LinkedIn and Instagram** have no public feeds. Their official business and creator news is covered through Google News, Social Media Today and Meta Newsroom.
- **Google News links** open through a Google redirect before reaching the article. The real publisher's name is shown next to each headline.
- **GitHub schedules** can start a few minutes late, and GitHub may skip a slot when its servers are very busy. Nothing is lost, because the next run picks up everything from the last 72 hours.
- **Slack's free plan** hides messages older than 90 days. The RSS feeds hold the latest 200 items per stream, and nothing is deleted on paid Slack plans.
- **The AI summary** only sees the headlines, so it summarises what is in them and adds nothing new.
