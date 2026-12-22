"""「学会的梗」：在用的在前、过期的从快照里捡回来、同一个只列一次；没在学时说明原因。"""
import types
import unittest
from datetime import datetime, timedelta

from test_webui_interest import _install_astrbot_stub

_install_astrbot_stub()

from core.domain.personality import Personality
from core.web import memes


def day(offset):
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


NOW = {"phrase": "在用的", "meaning": "意思", "contexts": ["玩笑"], "avoid": "吵架", "seen": ["原话"],
       "learned_at": day(-3), "expires_at": day(10)}
OLD = {"phrase": "过期的", "meaning": "旧意思", "contexts": [], "avoid": "", "learned_at": day(-40), "expires_at": day(-10)}
STATE = {"memes": [NOW], "last_evolve": "2026-12-20 01:00", "history": [{"memes": [OLD]}, {"memes": [OLD, NOW]}]}
ALL_ON = {"ENABLE_MEME_LEARNING": True, "ENABLE_PERSONALITY_EVOLUTION": True, "ENABLE_WEB_SEARCH": True,
          "WEB_SEARCH_BACKEND": "tavily", "WEB_SEARCH_API_KEY": "k"}


async def fetch(state=STATE, settings=ALL_ON):
    personality = Personality(types.SimpleNamespace(read=lambda default: state))
    result = await memes.handle_get_memes(types.SimpleNamespace(personality=personality, settings=settings, config={}))
    return result["data"]


class MemesTests(unittest.IsolatedAsyncioTestCase):
    async def test_active_first_then_expired_without_duplicates(self):
        data = await fetch()
        self.assertEqual([(m["phrase"], m["active"]) for m in data["memes"]], [("在用的", True), ("过期的", False)])
        self.assertEqual((data["memes"][0]["seen"], data["memes"][1]["seen"]), (["原话"], []))
        self.assertEqual((data["blocked"], data["last_run"]), ("", "2026-12-20 01:00"))

    async def test_nothing_learned_yet(self):
        self.assertEqual((await fetch(state={}))["memes"], [])

    async def test_says_why_it_is_not_learning(self):
        for key, word in (("ENABLE_MEME_LEARNING", "学梗没开"), ("ENABLE_PERSONALITY_EVOLUTION", "每周更新近期状态"),
                          ("ENABLE_WEB_SEARCH", "联网搜索")):
            with self.subTest(key):
                self.assertIn(word, (await fetch(settings={**ALL_ON, key: False}))["blocked"])


if __name__ == "__main__":
    unittest.main()
