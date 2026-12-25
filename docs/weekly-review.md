# Weekly review

The review is automated: once a week, a scheduled LLM agent reads the last two
weeks of `posted_items` and looks for duplicates, posts in the wrong channel and
community chatter in the news channel. If it finds a real gap, it opens a pull
request with the fix; it never commits to `main`. Merged fixes are picked up by a
weekly deploy. The scheduler, prompt and deploy scripts live on the Pi, outside
this repo.

The agent is only given what was posted, so it doesn't check for good posts that
were wrongly dropped (by a filter rule, dedup or the news cap). That part is a
manual check, using the data below.

## Review data

Everything needed to review the bot's logic is in the SQLite DB (`DB_PATH`),
kept for `RETENTION_DAYS`:

| Table | One row per | Key columns |
| --- | --- | --- |
| `cycle_raw_feeds` | subreddit per cycle | `raw_feed`: the exact input -- the Devvit payload JSON |
| `cycle_decisions` | post per stage per cycle | `stage`, `decision`, `reason`, `score`, `num_comments`, `flair`, `url`, `reddit_source` |
| `posted_items` | item posted | `title`, `url`, `channel`, `confidence`, `engagement`, `article_url` |

`cycle_decisions` values:
- `stage=filter`: `reason` is `kept` or the rule that dropped it -- `meta_thread`,
  `stickied`, `image_link`, `community_discussion`, `low_score`
- `stage=consolidate`: `merged into <post_id>` (same story, other subreddit)
- `stage=dedup`: `duplicate` (already posted, or same story this cycle)
- `stage=cap`: `over_cap` (cut by `POSTS_PER_CYCLE`)
- `stage=post`: `reason` is the channel (`news` / `review` / `trailer`)

Useful questions for the manual check: high-score posts dropped by a filter rule (rule
too broad), low-score posts that were posted (rule missing), high-score items
cut by `over_cap`. All rows of one cycle share `cycle_started_at`.

After editing a filter rule, `python -m bc_bot.replay` re-runs the archived
Devvit payloads through the current rules and lists which decisions would change.
