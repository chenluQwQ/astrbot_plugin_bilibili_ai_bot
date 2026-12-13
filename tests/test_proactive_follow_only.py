"""PROACTIVE_FOLLOW_ONLY：主动看视频只从关注里挑，不搜索、不拉视频池（issue #125）。"""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock

from test_autonomous_ranges import _install_astrbot_stub

_install_astrbot_stub()

from proactive_parts import ProactiveParts


def _video(bvid, mid="1"):
    return {"bvid": bvid, "title": bvid, "up_name": "UP", "up_mid": mid}


class FollowOnlyTests(unittest.IsolatedAsyncioTestCase):
    def make_bot(self, follow_only):
        bot = ProactiveParts()
        bot.config = {"PROACTIVE_FOLLOW_ONLY": follow_only}
        browse = bot.proactive_browse
        browse._collect_follow_candidates = AsyncMock(return_value=[
            browse.video_discovery._tag_video_source(_video("BVfollow1"), "follow"),
        ])
        browse._skipped_ups = lambda _wl: set()
        bot.video_pools._get_pool_videos = AsyncMock(return_value=[_video("BVpool1", "2"), _video("BVpool2", "3")])
        bot.video_discovery._decide_proactive_search_queries = AsyncMock(return_value=["猫"])
        bot.video_discovery._get_proactive_search_videos = AsyncMock(return_value=[_video("BVsearch1", "4")])
        return bot

    async def test_follow_only_skips_search_and_pool_even_when_follow_runs_short(self):
        bot = self.make_bot(True)
        picked = await bot.proactive_browse._collect_proactive_candidates([], set(), 3, focus={"focus": "topic", "detail": "猫"})
        self.assertEqual([video["bvid"] for video in picked], ["BVfollow1"])
        bot.video_pools._get_pool_videos.assert_not_awaited()
        bot.video_discovery._get_proactive_search_videos.assert_not_awaited()

    async def test_default_still_mixes_sources(self):
        bot = self.make_bot(False)
        picked = await bot.proactive_browse._collect_proactive_candidates([], set(), 3)
        sources = {video["_source"] for video in picked}
        self.assertEqual(sources, {"follow", "search", "pool"})


if __name__ == "__main__":
    unittest.main()
