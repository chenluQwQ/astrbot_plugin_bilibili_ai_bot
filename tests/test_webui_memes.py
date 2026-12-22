"""「学会的梗」页面接口：学会的按最近见到排，带上等着查的词；没在学时说明原因。"""
import tempfile
import types
import unittest
from pathlib import Path

from test_webui_interest import _install_astrbot_stub

_install_astrbot_stub()

from core.domain.word_book import WordBook
from core.storage.json_file import JsonFile
from core.web import memes

ALL_ON = {"ENABLE_MEME_LEARNING": True, "ENABLE_WEB_SEARCH": True, "WEB_SEARCH_BACKEND": "tavily", "WEB_SEARCH_API_KEY": "k"}
STATE = {
    "learned": [
        {"word": "旧的", "meaning": "a", "origin": "", "seen": "", "learned_at": "2026-12-01", "last_seen": "2026-12-02"},
        {"word": "新的", "meaning": "b", "origin": "c", "seen": "原话", "learned_at": "2026-12-01", "last_seen": "2026-12-20"},
    ],
    "pending": [{"word": "生词", "seen": "说了生词", "date": "2026-12-22", "tries": 0}], "last_run": "2026-12-21 03:05",
}


class MemesTests(unittest.IsolatedAsyncioTestCase):
    async def fetch(self, state=STATE, settings=ALL_ON):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        file = JsonFile(Path(folder.name) / "word_book.json")
        file.write(state)
        host = types.SimpleNamespace(word_book=WordBook(file, lambda: settings), settings=settings, config={})
        return (await memes.handle_get_memes(host))["data"]

    async def test_lists_learned_and_waiting_words(self):
        data = await self.fetch()
        self.assertEqual([item["word"] for item in data["memes"]], ["新的", "旧的"])
        self.assertEqual(data["pending"], [{"word": "生词", "seen": "说了生词"}])
        self.assertEqual((data["blocked"], data["last_run"]), ("", "2026-12-21 03:05"))

    async def test_empty(self):
        data = await self.fetch(state={})
        self.assertEqual((data["memes"], data["pending"]), ([], []))

    async def test_says_why_it_is_not_learning(self):
        for key, word in (("ENABLE_MEME_LEARNING", "学梗没开"), ("ENABLE_WEB_SEARCH", "联网搜索")):
            with self.subTest(key):
                self.assertIn(word, (await self.fetch(settings={**ALL_ON, key: False}))["blocked"])


if __name__ == "__main__":
    unittest.main()
