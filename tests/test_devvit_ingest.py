"""Run with:  python -m unittest discover -s tests"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from bc_bot import pipeline
from bc_bot.config import Config
from bc_bot.db import Store
from bc_bot.sources import devvit_ingest, reddit, rss

FIXTURE = Path(__file__).parent / "fixtures" / "ingest_sample.json"


def _decisions_by_id(config: Config) -> dict[str, tuple[str, str | None]]:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    posts, _ = devvit_ingest.payload_to_posts(payload)
    _, decisions = reddit.filter_posts(posts, config)
    return {d.post_id: (d.reason, d.url) for d in decisions}


class FilterRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.decisions = _decisions_by_id(Config())

    def reason(self, post_id: str) -> str:
        return self.decisions[post_id][0]

    def url(self, post_id: str) -> str | None:
        return self.decisions[post_id][1]

    def test_stickied_and_megathreads_dropped(self) -> None:
        self.assertEqual(self.reason("t3_1y2j0li"), "meta_thread")  # "Simple Questions Sunday!"
        self.assertEqual(self.reason("t3_1y092pt"), "meta_thread")  # [MEGATHREAD]
        self.assertEqual(self.reason("t3_1xy0j3v"), "meta_thread")  # weekly thread w/ date

    def test_image_post_dropped(self) -> None:
        self.assertEqual(self.reason("t3_1y37kum"), "image_link")

    def test_community_discussion_dropped(self) -> None:
        self.assertEqual(self.reason("t3_1y2yr0t"), "community_discussion")

    def test_link_posts_keep_submitted_url(self) -> None:
        self.assertEqual(self.reason("t3_1y1cgxo"), "kept")
        self.assertEqual(
            self.url("t3_1y1cgxo"),
            "https://variety.com/2026/gaming/news/gta-6-sales-3-79-billion-1236954198/",
        )

    def test_self_post_source_extraction(self) -> None:
        # bare URL on the first line
        self.assertEqual(
            self.url("t3_1y21hd3"), "https://insider-gaming.com/nioh-3-complete-edition-rated/"
        )
        # identical to the r/Games link post -> exact-URL dedup can merge them
        self.assertEqual(self.url("t3_1y1z2uf"), self.url("t3_1y1wss6"))
        # [Source](...) label wins
        self.assertEqual(
            self.url("t3_1y1w171"),
            "https://openai.com/index/advancing-chip-design-with-our-models/",
        )
        # escaped underscore restored
        self.assertEqual(
            self.url("t3_1xzn1ut"), "https://twitterviewer.net/TTGames/status/2122392889917403439"
        )

    def test_self_post_without_usable_source_keeps_comments_page(self) -> None:
        # only a reddit share link -> falls back to the post itself
        self.assertEqual(
            self.url("t3_1y0o8w0"),
            "https://www.reddit.com/r/GamingLeaksAndRumours/comments/1y0o8w0/kotor_remake_likely_to_be_rerevealed_at_the_game/",
        )
        # no links at all
        self.assertEqual(
            self.url("t3_1y238j2"),
            "https://www.reddit.com/r/gaming/comments/1y238j2/another_crabs_treasure/",
        )

    def test_youtube_is_last_resort_source(self) -> None:
        self.assertEqual(self.url("t3_1y3398f"), "https://youtu.be/8VE-SyldTgU")
        # Indie Sunday: Steam is skipped, trailer remains
        self.assertEqual(self.url("t3_1y2nfwj"), "https://youtu.be/9gvBWs78XBM")


class StickiedFlagTest(unittest.TestCase):
    def test_stickied_without_meta_title_is_dropped(self) -> None:
        post = reddit.RawPost(
            post_id="t3_x",
            subreddit="Games",
            title="Rockstar announces new studio",
            comments_url="https://www.reddit.com/r/Games/comments/x/",
            submitted_url="https://example.com/news",
            is_self_post=False,
            body="",
            rank=0,
            total=1,
            stickied=True,
        )
        item, reason = reddit.build_item(post, 1.0)
        self.assertIsNone(item)
        self.assertEqual(reason, "stickied")


class MarkdownHelpersTest(unittest.TestCase):
    def test_opencritic_markdown(self) -> None:
        body = (
            "Reviews below.\n\n**Review Aggregator:**\n\n"
            "[**OpenCritic - 88 average - 95% recommended - 58 reviews**]"
            "(https://opencritic.com/game/1234/some-game)"
        )
        self.assertEqual(
            reddit._extract_opencritic_markdown(body),
            (
                "https://opencritic.com/game/1234/some-game",
                "OpenCritic 88 · 95% Recommended · 58 Reviews",
            ),
        )

    def test_unescape_markdown(self) -> None:
        self.assertEqual(reddit.unescape_markdown(r"LEGO\_Group \[SPOILERS\]"), "LEGO_Group [SPOILERS]")


class PayloadTest(unittest.TestCase):
    def _variety(self, config: Config):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        posts, raw_feeds = devvit_ingest.payload_to_posts(payload)
        self.assertEqual(set(raw_feeds), {"gaming", "Games", "GamingLeaksAndRumours"})
        items, _ = reddit.filter_posts(posts, config)
        return next(i for i in items if i.post_id == "t3_1y1cgxo")

    def test_engagement_is_score_by_default(self) -> None:
        variety = self._variety(Config())
        self.assertEqual(variety.engagement, 51005.0)
        self.assertEqual(variety.score, 51005)

    def test_engagement_position_mode(self) -> None:
        config = Config()
        config.rank_by_score = False
        # r/gaming has 6 posts in the fixture; variety is rank 6 (index 5) -> (6-5) * 3
        self.assertEqual(self._variety(config).engagement, 3.0)


class ScoreRulesTest(unittest.TestCase):
    def _post(self, title: str, score: int | None) -> reddit.RawPost:
        return reddit.RawPost(
            post_id="t3_s",
            subreddit="gaming",
            title=title,
            comments_url="https://www.reddit.com/r/gaming/comments/s/",
            submitted_url=None,
            is_self_post=True,
            body="",
            rank=0,
            total=1,
            score=score,
        )

    def test_low_score_dropped_only_when_score_known(self) -> None:
        title = "Valid criticism in ratings is a great thing, but blatant lies in review bombing are childish"
        item, reason = reddit.build_item(self._post(title, 0), 1.0, min_score=10)
        self.assertIsNone(item)
        self.assertEqual(reason, "low_score")
        # unknown score -> unaffected
        item, reason = reddit.build_item(self._post(title, None), 1.0, min_score=10)
        self.assertEqual(reason, "kept")

    def test_review_bombing_is_not_coverage(self) -> None:
        from bc_bot import aggregator
        from bc_bot.models import TrendingItem

        bomb = TrendingItem("Blatant lies in review bombing are childish", "u", "reddit", 1, "r/gaming")
        review = TrendingItem("Phantom Blade Zero review roundup", "u2", "reddit", 1, "r/Games")
        aggregator.boost_announcements([bomb, review])
        self.assertEqual(bomb.confidence, 1)
        self.assertEqual(review.confidence, 2)

    def test_popular_boost(self) -> None:
        from bc_bot import aggregator
        from bc_bot.models import TrendingItem

        big = TrendingItem("GTA VI makes $3.79B", "a", "reddit", 1, "r/gaming", score=51046)
        small = TrendingItem("Small story", "b", "reddit", 1, "r/gaming", score=200)
        unscored = TrendingItem("Unscored story", "c", "reddit", 1, "r/Games")
        aggregator.boost_popular([big, small, unscored], 1000)
        self.assertEqual([big.confidence, small.confidence, unscored.confidence], [2, 1, 1])


_NEWS_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Outlet</title>
<item><title>Rockstar explains why you can't play darts in GTA 6</title>
<link>https://outlet.example/darts</link></item>
<item><title>No link here</title></item>
</channel></rss>"""


class NewsFeedTest(unittest.TestCase):
    def test_bad_feeds_are_skipped_and_requests_time_out(self) -> None:
        def fake_get(url: str, **kwargs):
            self.assertIsNotNone(kwargs.get("timeout"))
            if "stuck" in url:
                raise requests.Timeout("timed out")
            response = requests.Response()
            response.status_code = 404 if "missing" in url else 200
            response.headers["content-type"] = "application/rss+xml"
            response._content = _NEWS_FEED
            return response

        config = Config()
        config.rss_feeds = [
            "https://stuck.example/feed",
            "https://missing.example/feed",
            "https://good.example/feed",
        ]
        with mock.patch.object(rss.requests, "get", side_effect=fake_get):
            with self.assertLogs(rss.logger, "WARNING") as logs:
                articles = rss.fetch_articles(config)
        self.assertEqual(
            [(a.link, a.source) for a in articles],
            [("https://outlet.example/darts", "https://good.example/feed")],
        )
        self.assertEqual(len(logs.output), 2)


class NoPayloadTest(unittest.TestCase):
    def _run(self, **fetch) -> pipeline.CycleResult:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config()
            config.db_path = Path(tmp) / "test.db"
            store = Store(config.db_path)
            with (
                mock.patch.object(devvit_ingest, "fetch_latest_payload", **fetch),
                mock.patch("bc_bot.sources.rss.fetch_articles", return_value=[]),
                self.assertLogs(pipeline.logger, "WARNING"),
            ):
                result = pipeline.prepare_cycle(config, store)
            pipeline.finish_cycle(store, config, result)
            self.assertIsNone(store.get_value(devvit_ingest.LAST_MESSAGE_KEY))
            return result

    def test_cycle_posts_nothing_without_payload(self) -> None:
        for fetch in ({"return_value": None}, {"side_effect": requests.ConnectionError("down")}):
            with self.subTest(fetch=fetch):
                result = self._run(**fetch)
                self.assertEqual(result.news + result.review + result.trailer, [])
                self.assertEqual(result.reddit_source, "devvit")


class IngestSettingsTest(unittest.TestCase):
    def test_token_and_channel_required(self) -> None:
        config = Config()
        config.discord_token, config.discord_ingest_channel_id = "token", 1
        config.require_ingest_settings()
        config.discord_ingest_channel_id = 0
        with self.assertRaises(RuntimeError):
            config.require_ingest_settings()


class PipelineTest(unittest.TestCase):
    def test_offline_cycle_records_decisions_and_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config()
            config.db_path = Path(tmp) / "test.db"
            store = Store(config.db_path)
            with mock.patch("bc_bot.sources.rss.fetch_articles", return_value=[]):
                result = pipeline.prepare_cycle(config, store, ingest_file=FIXTURE)
            for item in result.news + result.review + result.trailer:
                pipeline.record_posted_item(store, result, item, "news")
            pipeline.finish_cycle(store, config, result)

            self.assertEqual(result.reddit_source, "devvit-file")
            self.assertTrue(result.news)
            self.assertIn("t3_1y2y6gr", [i.post_id for i in result.trailer])  # HoMM3 trailer
            rows = store.decisions_since(1)
            self.assertEqual(
                len([r for r in rows if r["stage"] == "filter"]),
                len(json.loads(FIXTURE.read_text(encoding="utf-8"))["posts"]),
            )
            self.assertTrue(any(r["decision"] == "posted" for r in rows))
            # The two memory-price posts share a URL: one is kept, the other
            # merged (same title) or deduped (same URL).
            memory = [r for r in rows if r["post_id"] in ("t3_1y1wss6", "t3_1y1z2uf")]
            self.assertTrue(any(r["stage"] in ("consolidate", "dedup") for r in memory))
            self.assertEqual(len(store.raw_feeds_since(1)), 3)


class CommunityDiscussionPatternTest(unittest.TestCase):
    """Direct pattern-level checks for community-gripe self-posts that must be
    dropped from the news channel (independent of the ingest fixture)."""

    def test_slop_gripe_is_community_discussion(self) -> None:
        # r/gaming rant caught in the audit data (id 2185): venting that a platform's
        # update is "slop", not reportable news.
        title = (
            'Previously Beloved Game Platform "Humble Bundle" Releases '
            "Slop Website Update that Breaks Security and Basic Functionality"
        )
        self.assertTrue(reddit._is_community_discussion(title))

    def test_was_playing_realization_is_community_discussion(self) -> None:
        # r/gaming nostalgia/reflection caught in the audit data (id 2363): the OP
        # opens with a past play-session anecdote and lands on a realization, then
        # asks the community for indie recommendations -- not reportable news. The
        # leading "was playing" + "dawned on me" phrasing had to be explicitly caught.
        title = (
            "Was playing NFS carbon on my psp and it suddenly dawned on me, why don't "
            "I enjoy modern racing games as much as these old ones? Maybe I missed "
            "some indies?"
        )
        self.assertTrue(reddit._is_community_discussion(title))
        self.assertTrue(reddit._WAS_PLAYING_REALIZATION_PATTERN.search(title))

    def test_present_tense_playing_is_not_anecdote(self) -> None:
        # A present/future announcement self-post that merely mentions "playing" must
        # not be caught by the past-tense "was playing ... dawned on me" pattern.
        title = "We are playing the Elden Ring Nightreign beta tonight, here's our hands-on"
        self.assertFalse(reddit._is_community_discussion(title))


if __name__ == "__main__":
    unittest.main()
