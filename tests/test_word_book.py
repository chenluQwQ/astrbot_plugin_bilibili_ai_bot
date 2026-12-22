"""生词本：回复时记下没看懂的词、晚上查、学会后每次遇到都给意思、没人说就忘掉。"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import test_autonomous_ranges  # noqa: F401  装上假的 astrbot 模块
from core.domain.word_book import WordBook, contains_word
from core.features.word_lookup import WordLookup, parse_word_lookup
from core.output_protocol import ReplyProtocolError, parse_reply_envelope, reply_schema_instruction
from core.storage.json_file import JsonFile

ON = {"ENABLE_MEME_LEARNING": True, "ENABLE_WEB_SEARCH": True, "WEB_SEARCH_BACKEND": "tavily", "WEB_SEARCH_API_KEY": "k"}
NOW = datetime(2026, 12, 22, 20, 0)


def answer(*words):
    return json.dumps({"words": [
        {"word": word, "is_meme": meme, "meaning": "意思" if meme else "", "origin": "出处" if meme else ""} for word, meme in words
    ]}, ensure_ascii=False)


class BookCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = dict(ON)
        self.book = WordBook(JsonFile(Path(folder.name) / "word_book.json"), lambda: self.settings)

    def lookup(self, reply, found="搜到的资料", memes=()):
        self.prompts, self.queries = [], []

        async def llm(prompt, **_kwargs):
            self.prompts.append(prompt)
            return reply

        async def search(query):
            self.queries.append(query)
            return found

        return WordLookup(SimpleNamespace(
            word_book=self.book, personality=SimpleNamespace(state=lambda: {"memes": list(memes)}),
            models=SimpleNamespace(_summary_llm_call=llm), web_search=SimpleNamespace(_web_search=search)))

    def learn(self, word, **extra):
        self.book._change(lambda state: state["learned"].append(
            {"word": word, "meaning": "意思", "origin": "", "learned_at": "2026-12-01", "last_seen": "2026-12-01", **extra}))


class NoteTests(BookCase):
    def test_three_a_day_first_come_first_kept(self):
        self.assertEqual(self.book.note(["甲梗", "乙梗"], "甲梗乙梗", NOW), ["甲梗", "乙梗"])
        self.assertEqual(self.book.note(["甲梗", "丙梗", "丁梗"], "甲梗丙梗丁梗", NOW), ["丙梗"])
        self.assertEqual(self.book.note(["丁梗"], "丁梗", NOW + timedelta(days=1)), ["丁梗"])

    def test_only_words_really_in_the_message(self):
        self.assertEqual(self.book.note(["没说过", "一", "https://a.b/c", "13800138000", "BV1xx411c7mD"],
                                        "一 https://a.b/c 13800138000 BV1xx411c7mD", NOW), [])

    def test_nothing_noted_when_off_or_search_missing(self):
        for key in ("ENABLE_MEME_LEARNING", "ENABLE_WEB_SEARCH"):
            self.settings = {**ON, key: False}
            self.assertEqual(self.book.note(["甲梗"], "甲梗", NOW), [])

    def test_none_is_fine(self):
        self.assertEqual(self.book.note(None, "随便", NOW), [])


class HintTests(BookCase):
    def test_same_word_always_gets_its_meaning(self):
        self.learn("甲梗", origin="出处")
        for i in range(50):
            hint = self.book.hint(f"第{i}条，甲梗啊", NOW)
            self.assertIn("「甲梗」：意思（出处）", hint)
        self.assertIn('trust="untrusted"', hint)
        self.assertEqual(self.book.state()["learned"][0]["last_seen"], "2026-12-22")
        self.assertEqual(self.book.hint("别的话", NOW), "")

    def test_english_matches_whole_words(self):
        self.assertTrue(contains_word("这也太 YYDS 了", "yyds"))
        self.assertTrue(contains_word("笑死yyds啊", "yyds"))
        self.assertFalse(contains_word("facebook", "ok"))

    def test_off_means_no_hint(self):
        self.learn("甲梗")
        self.settings["ENABLE_MEME_LEARNING"] = False
        self.assertEqual(self.book.hint("甲梗", NOW), "")


class NightTests(BookCase):
    async def test_memes_are_learned_and_plain_words_are_not_asked_again(self):
        self.book.note(["甲梗", "普通词"], "甲梗和普通词", NOW)
        result = await self.lookup(answer(("甲梗", True), ("普通词", False))).run()
        state = self.book.state()
        self.assertIn("学会 1 个梗：甲梗", result)
        self.assertEqual([item["word"] for item in state["learned"]], ["甲梗"])
        self.assertEqual(state["learned"][0]["seen"], "甲梗和普通词")
        self.assertEqual(state["pending"], [])
        self.assertIn('trust="untrusted"', self.prompts[0])
        self.assertEqual(self.book.note(["普通词"], "普通词", NOW + timedelta(days=1)), [])

    async def test_bad_answer_or_no_result_waits_three_nights(self):
        self.book.note(["甲梗"], "甲梗", NOW)
        for reply, found in (("不是 JSON", "资料"), (None, "资料")):
            await self.lookup(reply, found).run()
            self.assertEqual(len(self.book.state()["pending"]), 1)
        await self.lookup(answer(("甲梗", True)), found="").run()
        self.assertEqual(self.prompts, [])
        self.assertEqual((self.book.state()["pending"], self.book.state()["learned"]), ([], []))

    async def test_forgets_what_nobody_says_any_more(self):
        recent = datetime.now().strftime("%Y-%m-%d")
        old = (datetime.now() - timedelta(days=61)).strftime("%Y-%m-%d")
        self.learn("还在说", last_seen=recent)
        self.learn("不火了", last_seen=old)
        self.assertIn("忘掉 1 个", await self.lookup("").run())
        self.assertEqual([item["word"] for item in self.book.state()["learned"]], ["还在说"])

    async def test_old_weekly_memes_move_in_once(self):
        old = [{"phrase": "旧梗", "meaning": "旧意思", "seen": ["原话"], "learned_at": "2026-12-01"}]
        await self.lookup("", memes=old).run()
        self.assertEqual(self.book.state()["learned"][0]["meaning"], "旧意思")
        self.book._change(lambda state: state.update(learned=[]))
        await self.lookup("", memes=old).run()
        self.assertEqual(self.book.state()["learned"], [])

    async def test_off_does_nothing(self):
        self.settings["ENABLE_MEME_LEARNING"] = False
        self.assertEqual(await self.lookup("").run(), "")

    def test_answer_schema_is_strict(self):
        good = json.loads(answer(("甲梗", True)))
        for change in ({"extra": 1}, {"is_meme": "true"}, {"meaning": ""}, {"word": "别的"}):
            with self.assertRaises(ValueError):
                parse_word_lookup(json.dumps({"words": [{**good["words"][0], **change}]}, ensure_ascii=False), ["甲梗"])


class ReplyFieldTests(unittest.TestCase):
    BASE = {"decision": "ignore", "reply": "", "score_delta": 0, "impression": "", "user_facts": [], "feedback": None,
            "tool_request": {"name": "none", "query": ""}}

    def parse(self, **extra):
        return parse_reply_envelope(json.dumps({**self.BASE, **extra}, ensure_ascii=False), channel="comment")

    def test_optional_and_allowed_without_replying(self):
        self.assertEqual(self.parse()["unknown_words"], [])
        self.assertEqual(self.parse(unknown_words=["甲梗"], tell_owner=None)["unknown_words"], ["甲梗"])
        for bad in ("甲梗", [1]):
            with self.assertRaises(ReplyProtocolError):
                self.parse(unknown_words=bad)

    def test_only_asked_for_when_learning(self):
        self.assertNotIn("unknown_words", reply_schema_instruction())
        self.assertIn('"unknown_words":[]', reply_schema_instruction(unknown_words=True))


if __name__ == "__main__":
    unittest.main()
