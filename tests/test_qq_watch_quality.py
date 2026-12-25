"""QQ 里叫看的视频按发送的清晰度下，看完再发不用重下；别处看的照旧下最小的。"""
import types
import unittest
from unittest.mock import AsyncMock, MagicMock

from test_autonomous_ranges import _install_astrbot_stub

_install_astrbot_stub()

from core.features.watch_on_request import WatchOnRequest
from core.settings import Settings


class QQWatchQualityTests(unittest.IsolatedAsyncioTestCase):
    async def height_for(self, source, **config):
        seen = {}

        async def analyze(info):
            seen.update(info)
            info["analysis_basis"] = "metadata"
            return "看完了"

        host = types.SimpleNamespace(
            settings=Settings({"ENABLE_BILI_SHARE_PARSE": True, "ENABLE_VIDEO_LONG_TERM_MEMORY": False, **config}),
            memory_docs=types.SimpleNamespace(video_memory=types.SimpleNamespace(read=lambda default: {}, write=MagicMock())),
            activity_logs=MagicMock(), json_store=MagicMock(), memory_writer=MagicMock(),
            bili_videos=types.SimpleNamespace(
                _get_video_oid=AsyncMock(return_value=1),
                _get_video_info=AsyncMock(return_value={"bvid": "BV1TEST12345", "title": "t"})),
            seen_videos=types.SimpleNamespace(record=AsyncMock(return_value=None), mark=AsyncMock()),
            video_evaluate=types.SimpleNamespace(_evaluate_video=AsyncMock(return_value=None)),
            video_watch=types.SimpleNamespace(
                _analysis_has_subtitle_mismatch=lambda text: False,
                _cached_video_memory=lambda bvid: None, _compact_video_cache=lambda cache: False,
                _clip_media_text=lambda text, limit: str(text or "")[:limit], _analyze_video_with_vision=analyze),
        )
        result = await WatchOnRequest(host)._watch_video_and_save_memory("BV1TEST12345", memory_source=source)
        self.assertTrue(result["ok"], result)
        return seen.get("_share_height")

    async def test_only_qq_requests_use_the_send_quality(self):
        self.assertEqual(await self.height_for("tool_watch"), 720)
        self.assertEqual(await self.height_for("qq_share", BILI_SHARE_PARSE_VIDEO_MAX_HEIGHT=1080), 1080)
        self.assertIsNone(await self.height_for("comment_tool"))
        self.assertIsNone(await self.height_for("private_share"))
        self.assertIsNone(await self.height_for("tool_watch", BILI_SHARE_PARSE_SEND_VIDEO=False))
        self.assertIsNone(await self.height_for("tool_watch", ENABLE_BILI_SHARE_PARSE=False))


if __name__ == "__main__":
    unittest.main()
