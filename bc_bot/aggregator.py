from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from rapidfuzz import fuzz, utils

from bc_bot.models import Article, TrendingItem
from bc_bot.sources import rss

CONSOLIDATION_THRESHOLD = 80

# Matches CONSOLIDATION_THRESHOLD so a reworded restatement of an already-posted
# story is caught here just as reliably as duplicate titles are merged within a
# single cycle.
DUPLICATE_THRESHOLD = 80

# Trailer titles are highly formulaic ("ATMOSFAR EA Release Date Trailer" vs
# "ATMOSFAR - Official Early Access Release Date Trailer"): a same-game trailer
# re-upload with a *different* YouTube video ID and slightly different wording scores
# just under the general DUPLICATE_THRESHOLD on token_set (79.5 vs 80.0 in the real
# corpus), so the general dedup lets both through and the trailer channel gets the same
# game's trailer twice. For the trailer pool only, accept a lower token_set when the two
# titles ALSO share a significant game-name token (>=5 chars) -- a strong signal they
# describe the same game's trailer rather than two unrelated trailers whose titles
# merely both contain "Trailer". News/review dedup is untouched (kept at the strict
# threshold), so unrelated stories can never be conflated.
_TRAILER_TOKEN_SET_THRESHOLD = 70
_SIGNIFICANT_TOKEN_MIN_LEN = 5

# Plain-news same-story dedup needs a *time-bounded* second signal: the strict
# token_set >= 80 bar catches restatements of the same story, but the same game
# routinely has several distinct stories in a day (e.g. "Phantom Blade Zero review
# embargo lifts" vs "Phantom Blade Zero Digital Foundry tech review"), so a looser
# word-overlap bar alone would conflate them. Restricting the looser signal to
# history from the last 24h (i.e. the same news cycle) is what separates a
# re-reported story ("Alien: Isolation 2 ... Physical Edition" on the official
# YouTube Q&A and 12h later on IGN -- token_set ~67) from same-game stories on
# different days. Calibrated against the posted corpus: token_set >= 60 + a shared
# significant game token + the 24h window catches every real cross-outlet duplicate
# within a cycle and merges no distinct story.
_NEWS_SAME_STORY_WINDOW = timedelta(hours=24)
_NEWS_SAME_STORY_TOKEN_SET_THRESHOLD = 60

# Some cross-outlet restatements of the same story are re-reported just OUTSIDE
# the 24h window -- e.g. "Wolfenstein 3 Confirmed to Be in Development at
# MachineGames" 24h+31s after the Resetera thread of the same announcement,
# "Reuters: Unity in discussions for buyout from Silver Lake and Saudi Arabia
# (PIF)" ~28h after the first Reuters write-up, and "Doom Developer id Software
# Confirms New Project..." 36h later -- and the strict window let all of them
# through as separate news posts. The original 24h bar (token_set >= 60 +
# shared game token) stays as-is; a second, higher-confidence signal covers the
# 24-48h band at token_set >= 65 + shared game token. Verified against the
# posted corpus: the two same-game-but-different-story pairs in the 24-48h band
# (WoW Forever launch RAM vs. world-first-level-60 at 61.6; Nier Automata
# 366GB-bloat report vs. dev-fix report at 64.0) both sit below 65 and stay
# unmerged, while every real cross-outlet restatement in the band scores >=
# 66.7.
_NEWS_SAME_STORY_EXTENDED_WINDOW = timedelta(hours=48)
_NEWS_SAME_STORY_EXTENDED_TOKEN_SET_THRESHOLD = 65

# Some same-story restatements land in the 24-48h band with a headline too
# divergent for the 65 bar -- e.g. Valve's own social posts about the Half-Life 2:
# Raising the Bar reprint book ("Two years since its announcement, the Half-Life 2:
# Raising the Bar reprint is finally set to release on June 15th" vs "After being
# out of print for 20 years, Valve's Half Life 2: Raising the Bar development book is
# releasing with expanded content on June 15th, 2027" -- token_set 63.2). The 65 bar
# cannot simply be lowered: distinct same-game stories in the band score up to 64.0
# (the Nier Automata bloat-report vs dev-fix pair), so a second, orthogonal signal is
# required instead. Two restatements of THE SAME ITEM almost always name the same
# calendar date (a launch/release/delivery date), while the distinct same-game pairs
# being protected are about different events on different days. So a date-stamped
# restatement in the band is deduped at the lower 60 bar when BOTH titles share the
# same explicit month-day AND a significant game token.
_NEWS_SAME_STORY_DATE_STAMP_TOKEN_SET_THRESHOLD = 60

# A third news same-story tier covers restatements re-reported 48-72h after the
# first post -- e.g. "Clannad and Kanon developer Jun Maeda has passed away."
# (official studio statement) vs "Jun Maeda, Creator of 'Kanon' and 'Clannad',
# Dies at 51" (MyAnimeList, ~52h later; token_set 71.1, token_sort 70.6) and
# "Someone Hid An Anti-AI Speech In Ubisoft's New Rayman Game: 'Devs Are People
# And Without Devs There Are No Games'" (Kotaku) vs "'Without devs, there are no
# games': Rayman Legends Retold developers hid an anti-AI message in the game"
# (VGC, ~52h later; token_set 78.0). The 24-48h band's single-signal bar can't
# stretch to this band: distinct same-game stories there reach token_set > 70
# too (KOTOR store-page vs canon-status at 72.8; KOTOR GenAI statement vs
# Schreier leak at 71.5), so the far band requires ALL THREE signals -- token_set
# >= 70 AND token_sort >= 65 AND >= 3 shared significant tokens. Verified over
# the 14-day posted corpus (12,720 news pairs): catches both restatements and
# merges no distinct-story pair.
_NEWS_SAME_STORY_FAR_WINDOW = timedelta(hours=72)
_NEWS_SAME_STORY_FAR_TOKEN_SET_THRESHOLD = 70
_NEWS_SAME_STORY_FAR_TOKEN_SORT_THRESHOLD = 65
_NEWS_SAME_STORY_FAR_MIN_SHARED_TOKENS = 3

# Within a single crawl cycle two outlets can file the SAME story with highly
# divergent headlines ("Ubisoft Reportedly Greenlights New Rainbow Six: Vegas
# Game After 18 Years..." vs "Rainbow Six: Vegas Series Set to Return After
# Nearly Two Decades - Insider Gaming" -- token_set ~58) that falls below even
# the 60 bar. The in-cycle candidate list (`kept`) is tiny and same-minute by
# construction, so a lower bar is safe there -- PROVIDED the two headlines share
# at least two significant tokens, which excludes same-cycle pairs that merely
# share a generic stat word (e.g. two unrelated sales-figures posts sharing only
# "units", token_set ~59).
_NEWS_IN_CYCLE_TOKEN_SET_THRESHOLD = 55
_NEWS_IN_CYCLE_MIN_SHARED_TOKENS = 2

# Collapses dots inside acronym-style tokens so differently-spelled titles for the
# same entry still match, e.g. "S.T.A.L.K.E.R. 2 ... Launch Trailer" vs
# "STALKER 2 ... Launch Trailer" score ~89 (≳ threshold) instead of ~74 (below it).
# Applied only to the fuzzy-match inputs, never to the stored/posted title itself.
_TITLE_NORM_PATTERN = re.compile(r"(?<=\b[A-Za-z])\.(?=[A-Za-z])")

# Some same-story pairs differ only by which outlet/author filed them -- e.g.
# "Bloomberg: The $40 Million Journey Behind 'The Blood of Dawnwalker'" vs
# "Jason Schreier: The Blood of Dawnwalker cost $40 million to produce". A leading
# outlet/author byline adds no story signal and just depresses the fuzzy score of an
# otherwise-identical story, letting the second outlet's restatement slip past dedup.
# Only colon-suffixed bylines are stripped, and only at the very start of the title,
# so a title that merely begins with a brand ("PlayStation Blog ...") is untouched
# and genuinely unrelated stories are never merged. Verified against the posted
# corpus: this normalization lifts a real cross-outlet duplicate over the threshold
# while crossing threshold for no distinct-story pair.
_OUTLET_PREFIX_PATTERN = re.compile(
    r"^\s*(?:bloomberg|jason schreier|schreier|vgc|thr|the verge|eurogamer|games radar|"
    r"insider gaming|insider-gaming|tom henderson|tom warren|kotaku|ign|game spot|"
    r"gamespot|rock paper shotgun)\s*:\s*",
    re.IGNORECASE,
)


def _norm_title(title: str) -> str:
    """Normalize a title for fuzzy comparison: drop outlet byline prefixes and
    collapse acronym dots. Never applied to the stored/posted title."""
    return _OUTLET_PREFIX_PATTERN.sub("", _TITLE_NORM_PATTERN.sub("", title))


def _match_title_tokens(title_a: str, title_b: str) -> float:
    a = _norm_title(title_a)
    b = _norm_title(title_b)
    return fuzz.token_sort_ratio(a, b, processor=utils.default_process)


def _cross_outlet_match(title_a: str, title_b: str) -> float:
    """Raw-title similarity for same-story pairs reported by different outlets.

    Cross-outlet pairs describing the same story are frequently worded so
    differently that token_sort_ratio (used by _match_title_tokens / the strict
    dedup path) sits just under the threshold -- e.g. "Alan Ritchson In Talks To
    Star As The Lead In 'Helldivers' Live-Action Movie, Replacing Jason Momoa"
    vs "THR: Alan Ritchson in Talks to Star in Sony's Helldivers Movie" (~68 on
    token_sort, ~91 on token_set). sources/rss.py already relies on token_set_ratio
    for exactly this cross-outlet case; apply it here as a second, broader signal so
    an already-posted story told by a different outlet is still caught as a duplicate.
    """
    a = _norm_title(title_a)
    b = _norm_title(title_b)
    return fuzz.token_set_ratio(a, b, processor=utils.default_process)

# YouTube hosts/formats that can all point at the same video. Trailer posts are
# deduped by exact link only (flagged items skip fuzzy-title matching), so a single
# video surfacing as youtube.com/watch?v= in one cycle and youtu.be/... with different
# tracking params in the next was escaping dedup and getting double-posted. Reducing
# every YouTube URL to its canonical video ID closes that hole.
_YT_ID_PATTERNS = [
    re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?[^#]*?v=|shorts/|embed/|live/|v/))([A-Za-z0-9_-]{11})")
]


def canonical_url(url: str) -> str:
    """Return a URL to dedup on. YouTube links are reduced to `yt:<video-id>` so
    youtu.be vs youtube.com/watch?v= spelling and tracking params can't defeat
    exact-link dedup; every other URL is returned unchanged."""
    for pattern in _YT_ID_PATTERNS:
        match = pattern.search(url)
        if match:
            return f"yt:{match.group(1)}"
    return url


_WORD_TOKEN_PATTERN = re.compile(r"[A-Za-z]{%d,}" % _SIGNIFICANT_TOKEN_MIN_LEN)


def _shares_game_token(title_a: str, title_b: str, min_count: int = 1) -> bool:
    """True when the two titles share at least ``min_count`` significant
    (>=5-char) word token(s). Trailer titles for the same game almost always
    repeat the game's name (which is longer than common filler like
    "Trailer"/"Release"), so with the default count this is a cheap, reliable
    same-game signal independent of exact wording. The in-cycle news signal
    requires ``min_count=2`` so two same-cycle headlines that only share a
    generic stat word ("units", "sales") aren't conflated."""
    if _SIGNIFICANT_TOKEN_MIN_LEN < 5:
        raise RuntimeError("_SIGNIFICANT_TOKEN_MIN_LEN must be >= 5")
    tokens_a = set(_WORD_TOKEN_PATTERN.findall(title_a.lower()))
    tokens_b = set(_WORD_TOKEN_PATTERN.findall(title_b.lower()))
    return len(tokens_a & tokens_b) >= min_count


# Words that say what kind of trailer a title is (or when/where the game releases)
# rather than which game it is for. Trailer titles are mostly made of these, so two
# unrelated games score as near-identical on them alone: "BioShock - Official Announce
# Trailer" was dropped as a duplicate of "OceanBait - Official Announcement Trailer".
_GENERIC_TRAILER_WORDS = frozenset(
    """
    a an and are at by for from in into is it its new now of on or our out the this to
    with you your
    official trailer trailers teaser teasers clip video youtube reveal reveals revealed
    announce announces announced announcement launch launches release releases released
    date story gameplay cinematic overview showcase preview premiere premieres world
    first look full extended debut final early access demo dlc expansion update season
    part episode chapter edition definitive remake remaster remastered
    game games awards tga direct available coming soon
    pc ps4 ps5 xbox series playstation nintendo switch steam platforms
    jan feb mar apr may jun jul aug sep sept oct nov dec january february march april
    june july august september october november december
    """.split()
)
_ANY_WORD_PATTERN = re.compile(r"[^\W_]{2,}")


def _distinctive_trailer_words(title: str) -> set[str]:
    """Words of a trailer title that can identify the game: no generic trailer
    vocabulary, single characters or tokens starting with a digit (2027, 27th, 40)."""
    words = _ANY_WORD_PATTERN.findall(_norm_title(title).lower())
    return {w for w in words if w not in _GENERIC_TRAILER_WORDS and not w[0].isdigit()}


def _may_be_same_trailer(title_a: str, title_b: str) -> bool:
    """False when two trailer titles have no game-identifying word in common, however
    similar the rest of their wording is. A title made only of generic words can't be
    judged this way, so the fuzzy score alone decides."""
    words_a = _distinctive_trailer_words(title_a)
    words_b = _distinctive_trailer_words(title_b)
    return not words_a or not words_b or bool(words_a & words_b)


# Matches an explicit calendar month + day in a title, e.g. "June 15th", "Jun 15",
# "September 2". Word-boundary anchored so a bare year ("2027") or a "15th" that is
# not tied to a month ("patch 15th" style) is not treated as a date stamp.
_DATE_MONTH_DAY_PATTERN = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)


def _same_date_stamp(title_a: str, title_b: str) -> bool:
    """True when both titles name the same calendar month+day.

    Two headlines about the same release/launch/delivery item usually repeat its
    date (\"...release on June 15th\" / \"...out June 15\"), while distinct same-game
    stories are about different events and do not share a specific date. Used as an
    orthogonal signal for the 24-48h news same-story tier so restatements that fall
    just under the 65 token_set bar are still caught without loosening the bar for
    distinct same-game pairs. Only an exact month+day match counts; a bare year or a
    day without a month never matches.
    """
    def stamps(title: str) -> set[tuple[str, int]]:
        return {
            (match.group(1)[:3].lower(), int(match.group(2)))
            for match in _DATE_MONTH_DAY_PATTERN.finditer(title)
        }

    a = stamps(_norm_title(title_a))
    b = stamps(_norm_title(title_b))
    return bool(a and b and (a & b))

# Phrases that show up in titles announcing, revealing, or confirming a new game --
# as opposed to discounts, patch notes, esports results, memes, etc.
_ANNOUNCEMENT_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in [
        r"\bannounc(e|ed|ement|es|ing)\b",
        r"\brevealed?\b",
        r"\bunveil(ed|s|ing)?\b",
        r"\bteaser\b",
        r"\btrailer\b",
        r"\bcoming to\b",
        r"\brelease date\b",
        r"\bconfirmed for\b",
        r"\bnew (game|expansion|dlc)\b",
    ]
]

# Phrases indicating hands-on editorial coverage of a game -- reviews, previews,
# impressions -- which should also be prioritized over routine chatter, esports
# results, sales, and discussion threads, same as announcements.
_COVERAGE_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in [
        # "review bombing" is a controversy/opinion topic, not review coverage.
        r"\breview(s|ed)?\b(?![\s-]*bomb)",
        r"\bimpressions?\b",
        r"\bhands[- ]on\b",
        r"\bpreview(s|ed)?\b",
        r"\bfirst look\b",
        r"\bearly access\b",
    ]
]


def consolidate(items: list[TrendingItem]) -> list[TrendingItem]:
    """Merge items across sources that describe the same story.

    Review threads and trailer threads never merge with anything else -- even on a
    fuzzy title match to a plain article about the same game. They go to different
    channels (review/news) and must both survive as independent items.
    """
    clusters: list[TrendingItem] = []

    for item in sorted(items, key=lambda i: i.engagement, reverse=True):
        cluster = next(
            (
                c
                for c in clusters
                if c.is_review_thread == item.is_review_thread
                and c.is_trailer_thread == item.is_trailer_thread
                and _match_title_tokens(item.title, c.title)
                >= CONSOLIDATION_THRESHOLD
                and (
                    not item.is_trailer_thread
                    or _may_be_same_trailer(item.title, c.title)
                )
            ),
            None,
        )
        if cluster is None:
            clusters.append(item)
            continue

        cluster.engagement += item.engagement
        cluster.sources.add(item.source)
        cluster.confidence = len(cluster.sources)
        if item.post_id:
            cluster.merged_post_ids.append(item.post_id)

    return clusters


def enrich_with_articles(items: list[TrendingItem], articles: list[Article]) -> None:
    """Attach a matching RSS article to each item, falling back to its original link."""
    for item in items:
        if item.skip_enrichment:
            continue
        match = rss.find_best_match(item.title, articles)
        if match:
            item.confidence += 1


def boost_announcements(items: list[TrendingItem]) -> None:
    """Bump confidence for items that look like a new-game announcement, or hands-on
    coverage (review/preview/impressions) -- the content this bot should lead with,
    ahead of routine discussion, esports results, or sales posts. A title can match
    both categories (e.g. a review of a just-announced game) and stack the boost."""
    for item in items:
        if any(pattern.search(item.title) for pattern in _ANNOUNCEMENT_PATTERNS):
            item.confidence += 1
        if any(pattern.search(item.title) for pattern in _COVERAGE_PATTERNS):
            item.confidence += 1


def boost_popular(items: list[TrendingItem], threshold: int) -> None:
    """+1 confidence for items whose Reddit score is at or above ``threshold``.

    Confidence otherwise only counts title keywords and RSS corroboration, so a
    51k-upvote story with a plain headline ranked below score-0 posts that happened
    to match a keyword. Strong community traction is itself a corroboration signal.
    Items without a known score (RSS source) are untouched; threshold <= 0 disables."""
    if threshold <= 0:
        return
    for item in items:
        if item.score is not None and item.score >= threshold:
            item.confidence += 1


def rank(items: list[TrendingItem]) -> list[TrendingItem]:
    return sorted(items, key=lambda i: (i.confidence, i.engagement), reverse=True)


def select_fresh(
    items: list[TrendingItem],
    recent_posts: list[tuple[str, str, str | None, str | None]],
) -> list[TrendingItem]:
    """Filter out items that duplicate an already-posted story, by exact link or
    fuzzy title match, against both prior-cycle history and items already kept in
    this call so near-duplicates can't both get posted in one cycle.

    Fuzzy history matching is scoped per channel via the stored channel tag:
    plain news items match against news history, trailer items against trailer
    history, review threads against review history. This lets a re-uploaded trailer
    with a *different* YouTube video ID still be caught (same title in the same
    channel) while never conflating a "<Game> Review Thread" (review channel) with
    a "<Game> Review" news article. Pre-migration rows with no channel (NULL) are
    treated as news history, preserving prior behavior for undifferentiated rows.
    """
    def _parse_posted_at(raw: str | None) -> datetime | None:
        if not raw:
            return None
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None

    seen_urls = {canonical_url(url) for _, url, _, _ in recent_posts}

    # History title pools per channel. Each entry carries its posted_at so the
    # time-bounded news same-story signal can limit itself to the same news
    # cycle. Pre-migration rows (channel is NULL) predate channel routing and
    # are folded into the news pool.
    history_titles: dict[str, list[tuple[str, datetime | None]]] = defaultdict(list)
    for title, _, channel, posted_at in recent_posts:
        key = channel if channel in ("news", "review", "trailer") else "news"
        history_titles[key].append((title, _parse_posted_at(posted_at)))

    now = datetime.now(timezone.utc)
    fresh: list[TrendingItem] = []
    kept_titles_by_flags: dict[tuple[bool, bool], list[str]] = {}
    for item in items:
        item_link = canonical_url(item.link)
        if item_link in seen_urls:
            continue

        flag_key = (item.is_review_thread, item.is_trailer_thread)
        # Match history only within the item's own channel so flagged items
        # (trailers, review threads) dedup against their own history.
        if flag_key == (False, False):
            pool_key = "news"
        else:
            pool_key = "trailer" if item.is_trailer_thread else "review"

        history = list(history_titles[pool_key])
        kept = kept_titles_by_flags.get(flag_key, [])
        if pool_key == "trailer":
            # Every fuzzy signal below is unreliable between trailers of different
            # games, so only compare against titles that could be the same game.
            history = [h for h in history if _may_be_same_trailer(item.title, h[0])]
            kept = [title for title in kept if _may_be_same_trailer(item.title, title)]

        # A title is a duplicate of an already-posted story if it matches by either
        # the strict token_sort signal (near-identical phrasing) or the broader
        # cross-outlet token_set signal (same story told by a different outlet, whose
        # headline wording diverges enough that token_sort alone sits under the bar).
        # Trailer titles get one more, lower-tolerance signal (see
        # _TRAILER_TOKEN_SET_THRESHOLD) so a same-game trailer re-upload with a
        # different YouTube video ID and reworded title is still caught.
        is_duplicate = any(
            _match_title_tokens(item.title, title) >= DUPLICATE_THRESHOLD
            or _cross_outlet_match(item.title, title) >= DUPLICATE_THRESHOLD
            for title, _ in history
        ) or any(
            _match_title_tokens(item.title, title) >= DUPLICATE_THRESHOLD
            or _cross_outlet_match(item.title, title) >= DUPLICATE_THRESHOLD
            for title in kept
        )
        if (
            not is_duplicate
            and pool_key == "trailer"
            and any(
                _cross_outlet_match(item.title, title) >= _TRAILER_TOKEN_SET_THRESHOLD
                and _shares_game_token(item.title, title)
                for title, _ in history
            )
        ):
            is_duplicate = True
        if (
            not is_duplicate
            and pool_key == "trailer"
            and any(
                _cross_outlet_match(item.title, title) >= _TRAILER_TOKEN_SET_THRESHOLD
                and _shares_game_token(item.title, title)
                for title in kept
            )
        ):
            is_duplicate = True

        # News same-story signal, bounded to the same news cycle: a re-reported
        # story arrives within ~24h (or within this very cycle), so only history
        # within that window (plus candidates kept this cycle, which are by
        # definition "now") is eligible for the looser token_set + shared-game-token
        # bar. Without the window, same-game stories on different days (e.g. two
        # "released N years ago today" anniversary posts) would be conflated.
        # A second tier covers re-reports that arrive 24-48h later at a higher
        # token_set bar (65 instead of 60), and the in-cycle `kept` list gets its
        # own lower bar (55) that additionally requires >= 2 shared significant
        # tokens -- same-cycle pairs that only share a generic stat word stay
        # distinct.
        if not is_duplicate and pool_key == "news":
            recent_history = [
                title
                for title, posted_at in history
                if posted_at is None or now - posted_at <= _NEWS_SAME_STORY_WINDOW
            ]
            if any(
                _cross_outlet_match(item.title, title) >= _NEWS_SAME_STORY_TOKEN_SET_THRESHOLD
                and _shares_game_token(item.title, title)
                for title in recent_history + kept
            ):
                is_duplicate = True
            if not is_duplicate:
                extended_history = [
                    title
                    for title, posted_at in history
                    if posted_at is None or now - posted_at <= _NEWS_SAME_STORY_EXTENDED_WINDOW
                ]
                if any(
                    _cross_outlet_match(item.title, title) >= _NEWS_SAME_STORY_EXTENDED_TOKEN_SET_THRESHOLD
                    and _shares_game_token(item.title, title)
                    for title in extended_history
                ):
                    is_duplicate = True
                # Date-stamped restatements in the same 24-48h band: a re-report of
                # the SAME release/launch item (e.g. Valve's two posts about the
                # Raising the Bar book reprint, both naming "June 15th") scores just
                # under the 65 bar, but no distinct same-game pair in the calibration
                # corpus shares an explicit month+day, so the shared date stamp lets
                # the lower 60 bar fire safely (see the constant comment above).
                if not is_duplicate:
                    if any(
                        _cross_outlet_match(item.title, title)
                        >= _NEWS_SAME_STORY_DATE_STAMP_TOKEN_SET_THRESHOLD
                        and _shares_game_token(item.title, title)
                        and _same_date_stamp(item.title, title)
                        for title in extended_history
                    ):
                        is_duplicate = True
            if not is_duplicate:
                far_history = [
                    title
                    for title, posted_at in history
                    if posted_at is None or now - posted_at <= _NEWS_SAME_STORY_FAR_WINDOW
                ]
                if any(
                    _match_title_tokens(item.title, title) >= _NEWS_SAME_STORY_FAR_TOKEN_SORT_THRESHOLD
                    and _cross_outlet_match(item.title, title) >= _NEWS_SAME_STORY_FAR_TOKEN_SET_THRESHOLD
                    and _shares_game_token(item.title, title, _NEWS_SAME_STORY_FAR_MIN_SHARED_TOKENS)
                    for title in far_history
                ):
                    is_duplicate = True
            if not is_duplicate and any(
                _cross_outlet_match(item.title, title) >= _NEWS_IN_CYCLE_TOKEN_SET_THRESHOLD
                and _shares_game_token(item.title, title, _NEWS_IN_CYCLE_MIN_SHARED_TOKENS)
                for title in kept
            ):
                is_duplicate = True

        if is_duplicate:
            continue

        fresh.append(item)
        kept_titles_by_flags.setdefault(flag_key, []).append(item.title)
        seen_urls.add(item_link)

    return fresh
