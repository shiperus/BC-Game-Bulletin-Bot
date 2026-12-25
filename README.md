# BC Game Bulletin Bot

A self-hosted Discord bot that keeps your Discord channels up to date with trending
gaming news — without you having to scroll Reddit yourself.

Every few hours it takes the hot posts from a set of gaming subreddits, merges
duplicate coverage of the same story, and cross-checks each story against recent
articles from gaming news outlets (IGN, Polygon, PC Gamer, etc.) as a
corroboration signal. Items are routed to the Discord channel matching their
category — general news, OpenCritic review threads and trailer threads each go to
their own channel. A local SQLite database remembers what was already posted, so
the same story never shows up twice — even if it's reworded. Lightweight enough to
run 24/7 on a Raspberry Pi.

Hot posts come from the companion **bc-bulletin Devvit app** (`devvit/`), which
reads them through Reddit's own API, including scores, comment counts and stickied
flags. The subreddit list is in `devvit/src/server/core/ingest.ts`. News-outlet RSS
feeds (`RSS_FEEDS`) are used only for corroboration.

## Architecture

```
 Reddit                         Discord                          Raspberry Pi
┌──────────────────────┐      ┌───────────────────────┐        ┌────────────────────────────────┐
│ bc-bulletin Devvit   │      │ #bc-ingest (private)  │        │ bc_bot (Python, systemd)       │
│ app (devvit/)        │      │                       │        │                                │
│                      │ HTTP │  message +            │  REST  │ 1. read newest ingest.json     │
│ every 4h (cron):     ├─────►│  ingest.json          ├───────►│ 2. filter (meta threads,       │
│  getHotPosts for     │ web- │  attachment           │        │    stickied, images, community │
│  r/gaming, r/Games,  │ hook │                       │        │    posts, low score)           │
│  r/GamingLeaks...    │      └───────────────────────┘        │ 3. consolidate same story      │
│  (score, comments,   │                                       │ 4. boost + enrich with news    │◄── news RSS
│   body, flair,       │      ┌───────────────────────┐        │    RSS (IGN, Polygon, …)       │    (IGN, …)
│   stickied)          │      │ #news #reviews        │  post  │ 5. rank, dedup vs SQLite,      │
└──────────────────────┘      │ #trailers             │◄───────┤    cap news at POSTS_PER_CYCLE │
                              └───────────────────────┘        │ 6. store raw input + every     │
                                                               │    decision in SQLite          │
                                                               └────────────────────────────────┘
```

Why the Discord hop: the Pi accepts no inbound connections and Devvit apps have no
public URL, but both can reach Discord. The two halves share nothing except the
`ingest.json` payload format (documented in `devvit/README.md`).

If there is no new payload, or the newest is older than `INGEST_MAX_AGE_HOURS`
(default 6), expect that cycle to post nothing; the bot tries again next cycle.

> [!NOTE]
> The code still contains a legacy source that reads Reddit's public RSS feeds. It
> is no longer supported: Reddit can block it (HTTP 404 for every subreddit), and
> it has no scores. It is still the code default, so always set
> `REDDIT_SOURCE=devvit`. Set `INGEST_FALLBACK_TO_RSS=false` to stop the bot from
> trying it when there is no usable payload.

## How it works

1. **Collect** the top 25 hot posts of each subreddit from the newest `ingest.json`.
2. **Filter** out megathreads, stickied posts, image/video posts, community
   discussion and low-score posts.
3. **Consolidate** the same story posted in several subreddits into one item.
4. **Boost** announcements, hands-on coverage, popular posts and stories that news
   outlets also cover.
5. **Dedup** against everything posted within `RETENTION_DAYS`, including reworded
   headlines.
6. **Post** review threads and trailers to their own channels (uncapped), and the
   top `POSTS_PER_CYCLE` remaining items to the news channel.
7. **Record** the raw input and the decision for every post in SQLite.

If a cycle fails, the error is logged and the bot waits for the next one.

## Setup

### 1. Discord

1. Create a bot at https://discord.com/developers/applications and invite it to
   your server with *Send Messages*, *Embed Links*, *View Channels* and
   *Read Message History*.
2. In the bot's settings (**Bot → Privileged Gateway Intents**) enable
   **Message Content Intent** — without it, Discord returns the webhook messages
   with no attachments and the bot sees no payloads.
3. Create the output channels (news, reviews, trailers — they may be the same
   channel while testing) and a **private** `#bc-ingest` channel the bot can read.
4. In `#bc-ingest`: **Edit Channel → Integrations → Webhooks → New Webhook**, and
   copy its URL. Treat it like a password: anyone with it can post there.
5. Enable Developer Mode (**User Settings → Advanced**) and copy the channel IDs
   (right-click a channel → Copy Channel ID).

### 2. Devvit app

Follow [devvit/README.md](devvit/README.md) to install the app on a small subreddit
you moderate and give it the webhook URL. It then sends a payload every 4 hours.

### 3. Bot

1. Install the dependencies:

   ```
   python -m venv .venv
   source .venv/bin/activate     # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill in the required settings
   ([Configuration](#configuration)).

3. Check it end to end without posting anything:

   ```
   python -m bc_bot.dry_run --once
   ```

   Look for `Devvit ingest payload: message …, 75 posts` and `DRY RUN (devvit)`.

4. Run it. It does one cycle on startup, then one every `CHECK_INTERVAL_HOURS`:

   ```
   python -m bc_bot.main
   ```

To run it 24/7 as a `systemd` service, see
[Deploying on a Raspberry Pi](docs/deploy-pi.md).

## Testing

```
python -m bc_bot.dry_run --once                                            # one cycle, prints instead of posting
python -m bc_bot.dry_run                                                   # repeat every 10 minutes until Ctrl+C
python -m bc_bot.dry_run --ingest-file tests/fixtures/ingest_sample.json   # from a saved payload
python -m unittest discover -s tests                                       # unit tests, offline
```

Dry runs still write to the database. Set `DB_PATH=bc_bot_test.db` in `.env` while
testing, or the live bot will treat dry-run items as already posted.

## Weekly review

Once a week, a scheduled LLM agent reviews what the bot posted, looking for
duplicates, posts in the wrong channel and community chatter in news. It also checks
the highest-scoring dropped posts for good ones that were wrongly blocked. If it
finds a real gap, it opens a pull request with the fix.

See [docs/weekly-review.md](docs/weekly-review.md) for the details and the review data.

## Configuration

Set these in `.env`. The remaining options are described in `.env.example`.

| Variable | Default | Description |
| --- | --- | --- |
| `DISCORD_TOKEN` | — | **Required.** Bot token |
| `DISCORD_NEWS_CHANNEL_ID` / `DISCORD_REVIEW_CHANNEL_ID` / `DISCORD_TRAILER_CHANNEL_ID` | — | **Required.** Output channels |
| `DISCORD_INGEST_CHANNEL_ID` | — | **Required.** The private `#bc-ingest` channel |
| `REDDIT_SOURCE` | `rss` | **Set to `devvit`.** The default is the unsupported legacy source |
| `INGEST_FALLBACK_TO_RSS` | `true` | Try the legacy source when there is no usable payload; `false` skips the cycle instead |
| `CHECK_INTERVAL_HOURS` | `4` | Hours between cycles |
| `POSTS_PER_CYCLE` | `5` | Max news items per cycle |
| `MIN_SCORE` | `10` | Drop posts below this score (`0` disables) |
| `POPULAR_SCORE` | `1000` | Boost posts at or above this score (`0` disables) |
| `RETENTION_DAYS` | `30` | How long history (the dedup window) and review data are kept |
| `DB_PATH` | `bc_bot.db` | SQLite file location |

## Repository layout

```
bc_bot/        Discord bot (Python), runs on the Raspberry Pi
devvit/        bc-bulletin Devvit app (TypeScript), runs on Reddit
docs/          Deployment and weekly review details
deploy/        systemd unit for the Pi
tests/         Unit tests and a real Devvit payload fixture
```
