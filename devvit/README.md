# bc-bulletin (Devvit app)

The Reddit-side half of BC Game Bulletin. It runs on Reddit's Devvit platform and,
every 4 hours, reads the hot posts of the source subreddits through Reddit's own
API (real scores, comment counts, post bodies, stickied flags), then posts them as
an `ingest.json` attachment to a private Discord channel via webhook. The Discord
bot in the repo root picks the payload up from there (`REDDIT_SOURCE=devvit`).

Built from the Devvit React starter (Vite, React, Hono, Tailwind, TypeScript).

## Setup

Requires Node 24 (see `.nvmrc`), a Reddit account with access to
https://developers.reddit.com, and the `#bc-ingest` webhook URL (see Setup step 1 in
the [main README](../README.md#setup)).

1. Create a small subreddit you moderate to host the app. Apps that are uploaded but
   not published can only be installed on subreddits with **fewer than 200 members**.
2. Install and log in:

   ```
   cd devvit
   npm install
   npm run login
   ```

3. App names are unique across Reddit. If you're setting this up from a fork, change
   `"name"` in `devvit.json` to your own.
4. Store the webhook URL as a secret app setting. Never commit it:

   ```
   npx devvit settings set discordWebhookUrl
   ```

5. Try it with a playtest (installs a dev build and streams logs):

   ```
   npx devvit playtest <your-subreddit>
   ```

   In the subreddit's mod tools menu (**⋯**), choose **Send test bulletin to
   Discord**. A toast should say "Sent 75 posts to Discord" and `#bc-ingest` should
   get a `bc-ingest v1 …` message with `ingest.json` attached.

   If playtest adds a `"dev": { "subreddit": ... }` block to `devvit.json`, don't
   commit it.
6. Upload and install it, so the scheduler runs without a playtest session. Re-run
   both after changing the app:

   ```
   npm run deploy                      # type-check + lint + devvit upload
   npx devvit install <your-subreddit>
   ```

## What runs

| Piece | Where | What |
| --- | --- | --- |
| Scheduler task `ingest` | `devvit.json` (`0 */4 * * *`) -> `src/server/routes/scheduler.ts` | Fetch + send every 4h |
| Mod menu "Send test bulletin to Discord" | `src/server/routes/menu.ts` | Same thing, on demand; result shown as a toast |
| Fetch + payload | `src/server/core/ingest.ts` | Top 25 hot posts of r/gaming, r/Games, r/GamingLeaksAndRumours |
| HTTP allowlist | `devvit.json` `permissions.http.domains` | `discord.com` |

## Payload contract (version 1)

Shared with the bot's parser (`bc_bot/sources/devvit_ingest.py`); change both
sides in the same PR and bump `version` for breaking changes. A real example
lives at `tests/fixtures/ingest_sample.json`.

```jsonc
{
  "version": 1,
  "fetchedAt": "2026-11-23T08:00:35.116Z",
  "errors": [],                 // per-subreddit fetch failures, if any
  "posts": [{
    "id": "t3_1y21hd3",
    "subreddit": "GamingLeaksAndRumours",
    "rank": 7,                  // 1-based position in that subreddit's hot list
    "title": "...",
    "url": "...",               // submitted URL (== permalink for self-posts)
    "permalink": "https://www.reddit.com/r/.../comments/...",
    "isSelf": true,
    "body": "...",              // selftext markdown, max 4000 chars; null if none
    "score": 200,
    "numComments": 71,
    "flair": "Leak",            // null if none
    "createdUtc": 1795279618,
    "stickied": false,
    "nsfw": false
  }]
}
```

## Commands

- `npm run dev`: playtest live on Reddit
- `npm run build`: build client and server
- `npm run deploy`: type-check, lint, upload a new version
- `npm run lint` / `npm run test:types`
