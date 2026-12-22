"""动态内容去重：发过的不再当素材、同一链接不再进池子、写完和最近发过的比；节日先发节日的。"""
import asyncio
import json
import types
import unittest
from datetime import datetime

from test_dynamic_ideas import PostHost
from core.domain.dynamic_repeat import literal_repeat, parse_same
from core.features.dynamic_post import DynamicPost, clock_hint

NOW = datetime.now().strftime("%Y-%m-%d %H:%M")
OLD = "半夜刷到修老式打字机的视频，听着敲键盘的声音差点睡着了"


def reply(text, idea=None):
    value = {"decision": "post", "text": text, "search_query": "", "image": "none", "image_prompt": ""}
    if idea is not None:
        value["idea"] = idea
    return json.dumps(value, ensure_ascii=False)


class Host(PostHost):
    def __init__(self, replies, same=0, config=None):
        super().__init__(replies, config)
        self.same, self.checks = same, []

    async def _llm_call(self, prompt, **_kwargs):
        self.checks.append(prompt)
        if isinstance(self.same, Exception):
            raise self.same
        return json.dumps({"same": self.same})


def run(host, festival="", **kwargs):
    post = DynamicPost(host)
    host.mood = types.SimpleNamespace(today=lambda: ("平静", ""), festival_name=lambda: festival)
    asyncio.run(post.run(**kwargs))
    return post


class RepeatTests(unittest.TestCase):
    def test_literal(self):
        self.assertEqual(literal_repeat("半夜又刷到修老式打字机的视频，敲键盘的声音听得差点睡着", [OLD]), OLD)
        self.assertEqual(literal_repeat("中午的面坨了，还是吃完了", [OLD]), "")
        self.assertEqual(literal_repeat("", [OLD]), "")

    def test_parse_is_strict(self):
        self.assertEqual(parse_same('{"same": 1}', [OLD]), OLD)
        self.assertEqual(parse_same('{"same": 0}', [OLD]), "")
        for bad in ('{"same": 2}', '{"same": true}', '{"same": 1, "why": ""}', "重复", '{"same": "1"}'):
            with self.subTest(bad), self.assertRaises(ValueError):
                parse_same(bad, [OLD])

    def _host(self, text, same=0, **old):
        host = Host([reply(text)], same)
        host.dynamic_log.record({"time": "2026-01-01 10:00", "text": OLD, **old})
        return host

    def test_reworded_repeat_is_not_posted(self):
        host = self._host("打字机敲起来真助眠", same=1)
        run(host, human_initiated=True)
        self.assertEqual(len(host.dynamic_log.entries()), 1)
        self.assertIn(OLD, host.checks[0])

    def test_literal_repeat_does_not_ask_the_model(self):
        host = self._host(OLD + "。")
        run(host, human_initiated=True)
        self.assertEqual((len(host.dynamic_log.entries()), host.checks), (1, []))

    def test_different_or_failed_check_still_posts(self):
        for same in (0, RuntimeError("超时")):
            with self.subTest(same):
                host = self._host("中午的面坨了，还是吃完了", same=same)
                run(host, human_initiated=True)
                self.assertEqual(len(host.dynamic_log.entries()), 2)

    def test_summaries_are_not_compared(self):
        host = self._host("打字机敲起来真助眠", same=1, daily_summary=True)
        run(host, human_initiated=True)
        self.assertEqual((len(host.dynamic_log.entries()), host.checks), (2, []))

    def test_same_link_enters_the_pool_once(self):
        host = Host([])
        post = DynamicPost(host)
        idea = {"kind": "转述", "source": "search", "title": "新闻", "angle": "a", "summary": "b", "link": "https://e.com/a"}
        self.assertTrue(post.collect({"key": "search:1", **idea}))
        self.assertIsNone(post.collect({"key": "search:2", **idea}))
        host = Host([])
        host.dynamic_log.record({"time": "2026-01-01 10:00", "text": "说过", "link": "https://e.com/a/"})
        self.assertIsNone(DynamicPost(host).collect({"key": "search:3", **idea}))

    def test_posted_video_is_no_longer_material(self):
        host = Host([])
        watched = [{"time": NOW, "bvid": bvid, "title": title, "review": "有意思", "content_summary": "内容"}
                   for bvid, title in (("BV1", "修打字机"), ("BV2", "煮面教程"))]
        host.activity_logs = types.SimpleNamespace(watch=types.SimpleNamespace(recent=lambda: watched))
        host.dynamic_log.record({"time": NOW, "text": "x", "bvid": "BV1"})
        text = "\n".join(asyncio.run(DynamicPost(host).grounding_context()))
        self.assertNotIn("修打字机", text)
        self.assertIn("煮面教程", text)


class ClockTests(unittest.TestCase):
    def test_hint_has_date_weekday_and_time(self):
        self.assertEqual(clock_hint(datetime(2026, 12, 22, 14, 35)), "现在是12月22日 星期二 14:35，下午")
        self.assertTrue(clock_hint(datetime(2026, 12, 22, 0, 5)).endswith("深夜"))


class FestivalTests(unittest.TestCase):
    def test_festival_first_and_only_once(self):
        host = Host([reply("过年好，饺子包多了"), reply("别的")], config={"DYNAMIC_POST_CHANCE": 35})
        host.dynamic_log.record({"time": NOW, "text": "早上发的"})  # 间隔没到，也照发节日的
        DynamicPost(host).collect({"key": "BV1", "kind": "分享", "source": "proactive", "title": "某视频",
                                   "angle": "a", "summary": "b"})
        post = run(host, "春节")
        self.assertEqual(host.dynamic_log.entries()[-1]["festival"], "春节")
        self.assertIn("\n今天是春节，可以发点春节相关的\n", host.prompts[0])
        self.assertNotIn("某视频", host.prompts[0])
        self.assertEqual(len(host.pool.pending()), 1)
        self.assertEqual(post.festival_due(), "")

    def test_chance_zero_stays_silent(self):
        host = Host([reply("过年好")], config={"DYNAMIC_POST_CHANCE": 0})
        run(host, "春节")
        self.assertEqual(host.dynamic_log.entries(), [])


if __name__ == "__main__":
    unittest.main()
