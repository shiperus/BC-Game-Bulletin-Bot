"""Regression tests for the Dec 2026 audit fix: end-of-year discussion hubs,
new community-discussion phrasings, and the 48-72h news same-story dedup tier.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from bc_bot import aggregator
from bc_bot.models import TrendingItem
from bc_bot.sources import reddit

NOW = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)


class _FixedDatetime(datetime):
    """datetime stand-in whose now() returns a fixed value, so the news same-story
    windows in aggregator.select_fresh are deterministic in tests."""

    now_value: datetime | None = None

    @classmethod
    def now(cls, tz=None):
        assert cls.now_value is not None
        return cls.now_value


def _news_item(title: str, url: str) -> TrendingItem:
    return TrendingItem(
        title=title,
        url=url,
        source="reddit",
        engagement=1.0,
        origin="r/x",
    )


def _deduped(item: TrendingItem, history: list[tuple[str, str, str, str]]) -> bool:
    """True when select_fresh drops `item` against `history` at the fixed NOW."""
    _FixedDatetime.now_value = NOW
    with mock.patch("bc_bot.aggregator.datetime", _FixedDatetime):
        fresh = aggregator.select_fresh([item], history)
    return len(fresh) == 0


def _posted(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat()


class MetaThreadTest(unittest.TestCase):
    def test_end_of_year_discussions_hub_is_meta_thread(self) -> None:
        # r/Games "End of 2026 Discussions" hubs are link posts, so they bypass
        # the self-post-guarded community filter and need the meta-thread rule.
        title = "Mouse: P.I. for Hire - /r/Games End of 2026 Discussions"
        self.assertTrue(reddit._is_meta_thread(title, is_self_post=False))

    def test_plain_year_reference_is_not_meta_thread(self) -> None:
        title = "Nintendo Direct announced for 2026"
        self.assertFalse(reddit._is_meta_thread(title, is_self_post=False))


class CommunityDiscussionTest(unittest.TestCase):
    def test_new_community_phrasings_flagged(self) -> None:
        cases = [
            "Final boss of a video game that actually feels like the strongest challenge?",
            "Aren't fictional mechanical gadgets in games set in the past just freaking cool?",
            "The Halo Combat Evolved “remake” was shockingly underwhelming even as a lifelong Halo fan",
            "My sweet Niko is the only Rockstar protagonist I've ever feel bad for",
            "Persona 4 Revival PC specs are kind of nuts. 3070ti required just for 1080/60",
        ]
        for title in cases:
            with self.subTest(title=title):
                self.assertTrue(reddit._is_community_discussion(title))

    def test_reporting_news_titles_not_flagged(self) -> None:
        cases = [
            "The Witcher 4 Reveal Teased for The Game Awards 2026",
            "Jun Maeda, Creator of 'Kanon' and 'Clannad', Dies at 51",
            "CD PROJEKT RED: It's too early to talk about the availability of The Witcher 4 on the Nintendo Switch 2",
            "Grand Theft Auto 6 Is GameSpot's Game Of The Year 2026",
            "Metroid Ravenous Direct Announced for 1.7.2027",
        ]
        for title in cases:
            with self.subTest(title=title):
                self.assertFalse(reddit._is_community_discussion(title))


class FarBandDedupTest(unittest.TestCase):
    # Two re-reported stories that arrive ~52h after the first post and are
    # caught only by the 48-72h "far band" (token_set >= 70 AND token_sort >= 65
    # AND >= 3 shared significant tokens).
    def test_jun_maeda_restatement_deduped(self) -> None:
        first = "Clannad and Kanon developer Jun Maeda has passed away."
        restatement = "Jun Maeda, Creator of 'Kanon' and 'Clannad', Dies at 51"
        history = [(first, "https://nhp.visual-arts.jp/", "news", _posted(52))]
        self.assertTrue(_deduped(_news_item(restatement, "https://myanimelist.net/"), history))

    def test_rayman_anti_ai_restatement_deduped(self) -> None:
        first = (
            "Someone Hid An Anti-AI Speech In Ubisoft's New Rayman Game: "
            "'Devs Are People And Without Devs There Are No Games'"
        )
        restatement = (
            "'Without devs, there are no games': Rayman Legends Retold developers "
            "hid an anti-AI message in the game"
        )
        history = [(first, "https://kotaku.com/", "news", _posted(52))]
        self.assertTrue(_deduped(_news_item(restatement, "https://www.videogameschronicle.com/"), history))

    # Distinct same-game stories in the same band must stay unmerged: KOTOR
    # store-page vs canon-status pair sits at token_set ~72.8 but token_sort 63.0
    # and only 3 shared tokens -- the far band requires all three signals.
    def test_distinct_kotor_stories_not_merged(self) -> None:
        first = "STAR WARS: Knights of the Old Republic Remake Xbox page up early including Trailer"
        other = "Knights of the Old Republic's Story Remains Part of Star Wars Legends, Despite Remake"
        history = [(first, "https://www.xbox.com/", "news", _posted(52))]
        self.assertFalse(_deduped(_news_item(other, "https://www.ign.com/"), history))

    # The 24-48h band keeps its 65 bar: the Simpsons EIDR-registration vs
    # remake-confirmation pair scores 62.3 and must survive.
    def test_simpsons_distinct_pair_not_merged(self) -> None:
        first = "The Simpsons: Hit & Run registration page at EIR"
        other = "CharlieIntel: Activision is making The Simpsons: Hit & Run remake"
        history = [(first, "https://ui.eidr.org/", "news", _posted(28))]
        self.assertFalse(_deduped(_news_item(other, "https://xnotme.com/"), history))


if __name__ == "__main__":
    unittest.main()