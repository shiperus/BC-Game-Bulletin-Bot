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


class CommunityDiscussionDec25Test(unittest.TestCase):
    """Post-2026-12-18 community filters: five r/gaming discussion posts that were
    still slipping through as of the 2026-12-25 audit (cutting-off prompt, hardest
    list pick, better-when opinion, nostalgia gripe, good-old-days diary caption)."""

    def test_cutting_off_friends_prompt_flagged(self) -> None:
        title = "cutting off friends when they rage at a game"
        self.assertTrue(reddit._is_community_discussion(title))

    def test_hardest_needle_drops_list_flagged(self) -> None:
        title = "The Hardest Needle Drops in Gaming"
        self.assertTrue(reddit._is_community_discussion(title))

    def test_better_when_opinion_flagged(self) -> None:
        title = "Gaming was better and more fun when studios still used their own engines"
        self.assertTrue(reddit._is_community_discussion(title))

    def test_has_had_for_decades_gripe_flagged(self) -> None:
        title = (
            "PS5 took away something gaming has had for decades: "
            "freely backing up your own saves"
        )
        self.assertTrue(reddit._is_community_discussion(title))

    def test_good_old_days_caption_flagged_as_self_post(self) -> None:
        title = (
            "The good old days. When you could be a teenager, write some HTML, and "
            "get Gabe Newell into your IRC channel for a chat on his upcoming game. "
            "I miss those days."
        )
        self.assertTrue(reddit._is_community_discussion(title))

    def test_reporting_news_titles_still_not_flagged(self) -> None:
        cases = [
            "The Witcher 4 Reveal Teased for The Game Awards 2026",
            "Jun Maeda, Creator of 'Kanon' and 'Clannad', Dies at 51",
            "CD PROJEKT RED: It's too early to talk about the availability of The Witcher 4 on the Nintendo Switch 2",
            "Grand Theft Auto 6 Is GameSpot's Game Of The Year 2026",
            "Metroid Ravenous Direct Announced for 1.7.2027",
            "Cutting edge: Studio ends support for a seven-year-old live-service game",
            "Elden Ring's hardest boss gets a rework in the latest patch",
        ]
        for title in cases:
            with self.subTest(title=title):
                self.assertFalse(reddit._is_community_discussion(title))


class LinkPostDiscussionTest(unittest.TestCase):
    def test_good_old_days_caption_flagged_as_link_post(self) -> None:
        title = (
            "The good old days. When you could be a teenager, write some HTML, and "
            "get Gabe Newell into your IRC channel for a chat on his upcoming game. "
            "I miss those days."
        )
        self.assertTrue(reddit._is_link_post_discussion(title))

    def test_normal_article_heading_not_flagged_as_link_post(self) -> None:
        for title in [
            "The Witcher 4 trailer exclusively used in-game assets",
            "GTA 6 Passes 60 Million Copies Sold In 21 Days, Report Says",
            "Half-Life 2: Raising the Bar reprint finally set to release on June 15th",
        ]:
            with self.subTest(title=title):
                self.assertFalse(reddit._is_link_post_discussion(title))


class DateStampDedupTest(unittest.TestCase):
    # The 24-48h band's 65 token_set bar misses a same-item restatement that shares
    # the release date: Valve's two Raising the Bar book posts (~36h apart) score
    # token_set 63.2 but both name "June 15th", so the date-stamp tier catches it.
    def test_same_item_date_stamped_restatement_deduped(self) -> None:
        first = (
            "Two years since its announcement, the Half-Life 2: Raising the Bar "
            "reprint is finally set to release on June 15th"
        )
        restatement = (
            "After being out of print for 20 years, Valve's Half Life 2: Raising the "
            "Bar development book is releasing with expanded content on June 15th, 2027"
        )
        history = [(first, "https://bsky.app/", "news", _posted(36))]
        self.assertTrue(_deduped(_news_item(restatement, "https://vxtwitter.com/"), history))

    def test_date_stamp_requires_same_game_token(self) -> None:
        # Two different games whose headlines both cite June 15th must stay distinct.
        first = "Game hard 2: Another Adventure Out June 15th"
        other = "Sea of Stars: Sunset Edition is free to claim on Epic Games Store today"
        history = [(first, "https://a.com/", "news", _posted(36))]
        self.assertFalse(_deduped(_news_item(other, "https://b.com/"), history))

    def test_date_stamp_requires_shared_month_day(self) -> None:
        # Same game, same story window, but no shared explicit date -- distinct.
        first = "Nier Automata report claims 366GB install bloat"
        other = "Nier Automata developers ship a fix for the install-size issue"
        history = [(first, "https://a.com/", "news", _posted(36))]
        self.assertFalse(_deduped(_news_item(other, "https://b.com/"), history))


class TrailerDedupTest(unittest.TestCase):
    """Trailers of different games share most of their wording; only titles that also
    share a game-identifying word may be deduped or merged."""

    DIFFERENT_GAMES = [
        ("BioShock - Official Announce Trailer", "OceanBait - Official Announcement Trailer"),
        (
            "Cyberpunk: Night City Stories | Official Announcement Trailer",
            "OceanBait - Official Announcement Trailer",
        ),
        (
            "Injustice 3 | Official Reveal Trailer",
            "Alienshire - Official Trailer | Free Tactical RTS",
        ),
        (
            "Ace Attorney: Next Chapter Reveal Trailer | The Game Awards 2026",
            "Twin Peaks The Game Reveal Trailer",
        ),
        (
            "Dead Rising: Wreckoning World Premiere Trailer",
            "The Lord of the Rings: Legolas World Premiere Trailer",
        ),
        ("Frostpunk 2: The Surge | Launch Trailer", "The Division 2: Spearfall - Official Launch Trailer"),
        ("Hoot - Announcement Trailer", "Oilbird | Announcement Trailer"),
    ]
    SAME_GAME = [
        (
            "STALKER 2: Cost of Hope - Official Launch Trailer",
            "S.T.A.L.K.E.R. 2: Cost of Hope \u2014 Launch Trailer",
        ),
        (
            "ATMOSFAR EA Release Date Trailer",
            "ATMOSFAR - Official Early Access Release Date Trailer",
        ),
        ("Marvel\u2019s Iron Man | Official Reveal Trailer", "Marvel's Iron Man - Teaser Trailer"),
        ("Hoot - Announcement Trailer", "Hoot | Official Announcement Trailer"),
    ]

    @staticmethod
    def _trailer(title: str, video: str) -> TrendingItem:
        return TrendingItem(
            title=title,
            url=f"https://www.youtube.com/watch?v={video}",
            source="reddit",
            engagement=1.0,
            origin="r/Games",
            is_trailer_thread=True,
        )

    def _survives_history(self, title: str, posted: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        history = [(posted, "https://www.youtube.com/watch?v=aaaaaaaaaaa", "trailer", now)]
        return bool(aggregator.select_fresh([self._trailer(title, "bbbbbbbbbbb")], history))

    def test_different_games_not_deduped(self) -> None:
        for title, other in self.DIFFERENT_GAMES:
            with self.subTest(title=title):
                self.assertTrue(self._survives_history(title, other))
                self.assertTrue(self._survives_history(other, title))

    def test_same_game_still_deduped(self) -> None:
        for title, other in self.SAME_GAME:
            with self.subTest(title=title):
                self.assertFalse(self._survives_history(title, other))

    def test_within_one_cycle(self) -> None:
        for pairs, expected in ((self.DIFFERENT_GAMES, 2), (self.SAME_GAME, 1)):
            for title, other in pairs:
                with self.subTest(title=title):
                    items = [self._trailer(title, "aaaaaaaaaaa"), self._trailer(other, "bbbbbbbbbbb")]
                    merged = aggregator.consolidate(items)
                    self.assertEqual(len(aggregator.select_fresh(merged, [])), expected)

    def test_same_video_deduped_whatever_the_title(self) -> None:
        history = [("Oilbird | Announcement Trailer", "https://youtu.be/aaaaaaaaaaa", "trailer", None)]
        item = self._trailer("Hoot - Announcement Trailer", "aaaaaaaaaaa")
        self.assertEqual(aggregator.select_fresh([item], history), [])

    def test_all_generic_title_falls_back_to_similarity(self) -> None:
        self.assertFalse(self._survives_history("Official Launch Trailer", "Launch Trailer (Official)"))


if __name__ == "__main__":
    unittest.main()