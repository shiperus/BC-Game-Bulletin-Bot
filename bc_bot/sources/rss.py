from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

import feedparser
import requests
from rapidfuzz import fuzz, process, utils

from bc_bot.config import Config
from bc_bot.models import Article

logger = logging.getLogger(__name__)

ARTICLES_PER_FEED = 30
# (connect, read) seconds. feedparser's own fetching has no timeout, so one stuck site
# could hang the whole cycle.
REQUEST_TIMEOUT_SECONDS = (5, 15)
MATCH_THRESHOLD = 62
SORT_MATCH_THRESHOLD = 62


def _fetch_feed(feed_url: str, user_agent: str) -> list[Article]:
    """Newest articles of one feed; empty (and logged) if it can't be fetched."""
    try:
        response = requests.get(
            feed_url, headers={"User-Agent": user_agent}, timeout=REQUEST_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        feed = feedparser.parse(
            response.content,
            response_headers={"content-type": response.headers.get("content-type", "")},
        )
    except Exception as error:
        logger.warning("Failed to fetch news feed %s: %s", feed_url, error)
        return []
    if not feed.entries:
        logger.warning("News feed %s has no entries", feed_url)
    return [
        Article(
            title=entry.get("title", ""),
            link=entry.get("link", ""),
            source=feed_url,
            published=entry.get("published"),
        )
        for entry in feed.entries[:ARTICLES_PER_FEED]
    ]


def fetch_articles(config: Config) -> list[Article]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        feeds = pool.map(lambda url: _fetch_feed(url, config.reddit_user_agent), config.rss_feeds)
        return [a for articles in feeds for a in articles if a.title and a.link]


def find_best_match(topic_title: str, articles: list[Article]) -> Article | None:
    if not articles:
        return None

    titles = [a.title for a in articles]
    result = process.extractOne(
        topic_title, titles, scorer=fuzz.token_set_ratio, processor=utils.default_process
    )
    if result is None:
        return None

    match_title, score, index = result
    if score < MATCH_THRESHOLD:
        return None

    # token_set_ratio rewards containment: a short topic title whose tokens are a
    # near-subset of a longer article title scores deceptively high even when the
    # article covers a different specific story about the same subject (e.g. a
    # review matched to a leak headline). token_sort_ratio penalizes leftover
    # unmatched content on both sides, so require it too before trusting the match
    # -- a missed match just falls back to the original link, so it's safe to be
    # conservative here.
    sort_score = fuzz.token_sort_ratio(
        topic_title, match_title, processor=utils.default_process
    )
    if sort_score < SORT_MATCH_THRESHOLD:
        return None

    return articles[index]
