"""视频直读回的记录格式不对时，这一段改用截帧再看一次，不直接放弃。"""
import json
import os
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock

import test_autonomous_ranges  # noqa: F401  装上假的 astrbot 模块
from core.domain.video_watch import VideoWatch
from core.settings import Settings

GOOD = json.dumps({"timeline": [{"at": 16, "text": "一只猫"}], "impression": "猫", "audio": "听不到", "sensitive": False},
                  ensure_ascii=False)


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    async def _watch(self, direct, frames_reply):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "a.mp4")
        for name in (path, path + ".jpg"):
            with open(name, "wb") as file:
                file.write(b"x")
        self.generate = AsyncMock(return_value=frames_reply)
        watch = VideoWatch(types.SimpleNamespace(
            config={}, settings=Settings({"VIDEO_VISION_FORMAT": "openai"}),
            vision=types.SimpleNamespace(_astrbot_multimodal_generate=self.generate),
            video_files=types.SimpleNamespace(
                _extract_video_frames=AsyncMock(return_value=[path + ".jpg"]), _cleanup_video_artifacts=Mock())))
        watch._try_video_direct = AsyncMock(return_value=direct)
        watch._timed_subtitles = AsyncMock(return_value=[])
        info = {"title": "t"}
        return await watch._analyze_single_segment(path, info, "openai", "p", None, "m", offset=0, length=96), info

    async def test_bad_direct_reply_falls_back_to_frames(self):
        result, info = await self._watch("我看不到视频", GOOD)
        self.assertEqual((result["mode"], result["timeline"]), ("frames", [(16.0, "一只猫")]))
        self.assertEqual(info["_media_diagnostics"][0]["stage"], "video_model")

    async def test_good_direct_reply_needs_no_frames(self):
        result, _ = await self._watch(GOOD, "")
        self.assertEqual(result["mode"], "direct")
        self.generate.assert_not_awaited()

    async def test_both_bad_gives_up(self):
        result, _ = await self._watch("不是 JSON", "也不是 JSON")
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
