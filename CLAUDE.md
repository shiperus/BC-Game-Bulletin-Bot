# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

The project is called Herald (formerly BC Game Bulletin Bot). The `bc_bot` package, `bc-bot` service and `bc-bulletin` Devvit app deliberately keep their original names; deployment and review jobs outside this repo depend on them.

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

A fetch cycle normally takes under a minute. With no new payload in the ingest channel, the cycle posts nothing.

## Architecture

Both entry points (`main.py` for the live Discord bot, `dry_run.py` for console-only testing) call `pipeline.prepare_cycle()` (collect → filter → consolidate → enrich → rank → dedup → cap) and `pipeline.finish_cycle()` (archive raw input + per-post decisions, purge old rows); they differ only in what happens to the selected items (post to Discord vs print). `pipeline.py` is the fastest way to see the whole shape of the app.

Hot posts come from `sources/devvit_ingest.py`: the newest `ingest.json` attachment posted by the bc-bulletin Devvit app's webhook in `DISCORD_INGEST_CHANNEL_ID`, read via Discord REST (last processed message id kept in the `kv` table) and normalized into `reddit.RawPost`. Every filter/merge/dedup/cap/post outcome is a `models.PostDecision` row in `cycle_decisions`.

Pipeline stages, in order:

1. **`sources/reddit.py`** — the per-post filter rules (`build_item()` / `filter_posts()`), source-link extraction from self-post bodies (`extract_source_url`) and markdown OpenCritic extraction; it does no fetching. Meta-threads (recurring megathreads) are filtered by two layers: an explicit regex list for known phrasings (`_META_THREAD_PATTERNS`), plus a general heuristic — self-post + a thread/discussion word + a date-like token in the title — so new subreddits' own megathread wording doesn't need a hand-written pattern. It also detects trailer and OpenCritic review threads.
2. **`sources/rss.py`** — fetches recent articles from configured gaming news feeds. `find_best_match` uses `rapidfuzz.fuzz.token_set_ratio` (not `token_sort_ratio` — empirically, cross-outlet headline pairs describing the same story score too close to unrelated pairs under `token_sort_ratio` due to length asymmetry between terse Reddit titles and verbose news headlines; `token_set_ratio` separates them more cleanly) against a `MATCH_THRESHOLD` of 62.
3. **`aggregator.py`** — `consolidate()` fuzzy-merges same-story items across subreddits (bumping `confidence` to the merged source count); `boost_announcements()` adds +1 confidence when a title matches announcement/reveal/trailer phrasing; `enrich_with_articles()` adds +1 confidence when an RSS article matches (corroboration only — the article is not attached and the posted link stays the Reddit-submitted URL); `boost_popular()` adds +1 confidence when the Reddit score is ≥ `POPULAR_SCORE`; `rank()` sorts by `(confidence, engagement)` descending — confidence (corroboration signal) always outranks raw engagement. `select_fresh()` does the dedup, by canonical URL or fuzzy title match, against titles posted within `RETENTION_DAYS` in the same channel (news/review/trailer) and against items already kept this cycle; trailers and news have extra looser signals, the news ones time-banded (24h/48h/72h). The thresholds are calibrated against the posted corpus — read the constant comments at the top of the file before changing one. `engagement` is the real score (or feed position × `SUBREDDIT_WEIGHTS` with `RANK_BY_SCORE=false`) and posts under `MIN_SCORE` are dropped as `low_score`.
4. **`db.py`** (`Store`) — SQLite storage: posted-item history (`recent_posts()` feeds `aggregator.select_fresh()`; no matching happens here), archived raw feeds, per-post decisions and the `kv` table. Both entry points write through the same `pipeline.record_posted_item()` / `finish_cycle()` — **`dry_run.py` writes to the same `DB_PATH` as production by default**, so items it "posts" to the console are recorded and will be treated as duplicates if the live bot later sees the same story. Set a different `DB_PATH` in `.env` when testing if that matters.
5. **`models.py`** — `TrendingItem.link` is the URL that gets posted: the Reddit-submitted URL, the source link extracted from a self-post body, or the comments page. It prefers `article_url` if set, but nothing currently sets it.

Config (`config.py`) is a single dataclass populated from environment variables via `python-dotenv`, with defaults for everything except Discord credentials. `Config.require_discord_credentials()` is only called from `main.py`, so `dry_run.py` doesn't need the output channels. `Config.require_ingest_settings()` is called by both, so `dry_run.py` still needs `DISCORD_TOKEN` and `DISCORD_INGEST_CHANNEL_ID` unless `--ingest-file` is passed.
