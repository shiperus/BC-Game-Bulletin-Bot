# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

Setup (Windows; use `source .venv/bin/activate` on Linux):

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in `DISCORD_TOKEN` / `DISCORD_NEWS_CHANNEL_ID` / `DISCORD_REVIEW_CHANNEL_ID` / `DISCORD_TRAILER_CHANNEL_ID` before running the live bot; `REDDIT_USER_AGENT` needs no API key, just a distinctive string.

Run the live bot (posts to Discord on a `CHECK_INTERVAL_HOURS` loop, default 4h):

```
python -m bc_bot.main
```

Test the pipeline without touching Discord (loops every 10 minutes, prints candidates, still writes to the DB):

```
python -m bc_bot.dry_run
```

Offline single cycle against a saved Devvit payload (no Reddit network access; RSS news feeds are still fetched): `python -m bc_bot.dry_run --ingest-file tests/fixtures/ingest_sample.json`.

A scheduled LLM agent (configured outside this repo) reviews `posted_items` plus the highest-scoring `duplicate` / `community_discussion` / `meta_thread` drops weekly and opens PRs for gaps. Checking any other drops is manual, by reading the DB directly (`cycle_decisions`, `cycle_raw_feeds`; see `docs/weekly-review.md` for columns and reason values). `python -m bc_bot.replay` re-runs archived Devvit payloads through the current filter rules and lists changed decisions.

Tests (stdlib unittest, no extra deps): `python -m unittest discover -s tests`. No linter or type-checker is configured.

Production deployment target is a Raspberry Pi 4 via `systemd` (`deploy/bc-bot.service`); see `docs/deploy-pi.md` for the full setup sequence.

With the RSS source (`REDDIT_SOURCE=rss`, or a Devvit cycle that falls back to it), a full fetch cycle takes several minutes in practice — `reddit.py` sleeps 60s between subreddits and retries with backoff on HTTP 429, so don't expect either entry point to return quickly.

## Architecture

Both entry points (`main.py` for the live Discord bot, `dry_run.py` for console-only testing) call `pipeline.prepare_cycle()` (collect → filter → consolidate → enrich → rank → dedup → cap) and `pipeline.finish_cycle()` (archive raw input + per-post decisions, purge old rows); they differ only in what happens to the selected items (post to Discord vs print). `pipeline.py` is the fastest way to see the whole shape of the app.

The Reddit RSS source is deprecated (kept as code default for existing installs and as the no-payload fallback); `devvit` is the recommended source and the README is written around it. Hot posts come from one of two sources (`REDDIT_SOURCE`), both normalized into `reddit.RawPost` and run through the same `reddit.build_item()` filter so rules can't diverge: `rss` (`reddit.fetch_trending`, below) or `devvit` (`sources/devvit_ingest.py`: newest `ingest.json` attachment posted by the bc-bulletin Devvit app's webhook in `DISCORD_INGEST_CHANNEL_ID`, read via Discord REST; last processed message id kept in the `kv` table; falls back to RSS when no fresh payload). Devvit posts add a `stickied` filter, markdown OpenCritic extraction, and source-link extraction from self-post bodies (`extract_source_url`). Every filter/merge/dedup/cap/post outcome is a `models.PostDecision` row in `cycle_decisions`.

Pipeline stages, in order:

1. **`sources/reddit.py`** — fetches hot posts via Reddit's public `reddit.com/r/<sub>/hot/.rss` Atom feeds (the official JSON API is gated behind app approval, so this avoids needing a key). Since Atom entries carry no upvote/comment counts, `engagement` is approximated as `(feed position) * SUBREDDIT_WEIGHTS[subreddit]` — the weight exists because feed position alone isn't comparable across subreddits of very different size/activity. Meta-threads (recurring megathreads) are filtered by two layers: an explicit regex list for known phrasings (`_META_THREAD_PATTERNS`), plus a general heuristic — self-post (no `[link]` anchor in the summary) + a thread/discussion word + a date-like token in the title — so new subreddits' own megathread wording doesn't need a hand-written pattern. Also detect whether the feeds is about a trailer or an opencritic thread.
2. **`sources/rss.py`** — fetches recent articles from configured gaming news feeds. `find_best_match` uses `rapidfuzz.fuzz.token_set_ratio` (not `token_sort_ratio` — empirically, cross-outlet headline pairs describing the same story score too close to unrelated pairs under `token_sort_ratio` due to length asymmetry between terse Reddit titles and verbose news headlines; `token_set_ratio` separates them more cleanly) against a `MATCH_THRESHOLD` of 62.
3. **`aggregator.py`** — `consolidate()` fuzzy-merges same-story items across subreddits (bumping `confidence` to the merged source count); `boost_announcements()` adds +1 confidence when a title matches announcement/reveal/trailer phrasing; `enrich_with_articles()` adds +1 confidence when an RSS article matches (corroboration only — the article is not attached and the posted link stays the Reddit-submitted URL); `boost_popular()` adds +1 confidence when the Reddit score is ≥ `POPULAR_SCORE` (Devvit source only); `rank()` sorts by `(confidence, engagement)` descending — confidence (corroboration signal) always outranks raw engagement. `select_fresh()` does the dedup, by canonical URL or fuzzy title match, against titles posted within `RETENTION_DAYS` in the same channel (news/review/trailer) and against items already kept this cycle; trailers and news have extra looser signals, the news ones time-banded (24h/48h/72h). The thresholds are calibrated against the posted corpus — read the constant comments at the top of the file before changing one. With the Devvit source, `engagement` is the real score (`RANK_BY_SCORE`) and posts under `MIN_SCORE` are dropped as `low_score`.
4. **`db.py`** (`Store`) — SQLite storage: posted-item history (`recent_posts()` feeds `aggregator.select_fresh()`; no matching happens here), archived raw feeds, per-post decisions and the `kv` table. Both entry points write through the same `pipeline.record_posted_item()` / `finish_cycle()` — **`dry_run.py` writes to the same `DB_PATH` as production by default**, so items it "posts" to the console are recorded and will be treated as duplicates if the live bot later sees the same story. Set a different `DB_PATH` in `.env` when testing if that matters.
5. **`models.py`** — `TrendingItem.link` is the URL that gets posted: the Reddit-submitted URL, the source link extracted from a self-post body, or the comments page. It prefers `article_url` if set, but nothing currently sets it.

Config (`config.py`) is a single dataclass populated from environment variables via `python-dotenv`, with defaults for everything except Discord credentials. `Config.require_discord_credentials()` is only called from `main.py`, so `dry_run.py` doesn't need the output channels. `Config.require_ingest_settings()` is called by both: with `REDDIT_SOURCE=devvit`, `dry_run.py` still needs `DISCORD_TOKEN` and `DISCORD_INGEST_CHANNEL_ID` unless `--ingest-file` is passed; with `rss` it needs no Discord app at all.
