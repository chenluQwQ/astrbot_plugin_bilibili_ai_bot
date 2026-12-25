"""#107：QQ 里主人问「今天看了什么」，要能拿到自己在 B站看过的视频。"""
import types
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from core.settings import Settings
from command_modules import load as load_command_module
from test_audit_fixes_main import Event


def _stamp(**delta):
    return (datetime.now() - timedelta(**delta)).strftime("%Y-%m-%d %H:%M")


def _app(config, watch_log, memories=()):
    blocks = []
    app = types.SimpleNamespace(
        settings=Settings({"OWNER_MID": "10001", **config}),
        maybe_trigger_proactive_from_llm=AsyncMock(),
        inject_recent_group_share=MagicMock(return_value=False),
        qq_bindings=lambda: {"20002": "10001"},
        cross_platform_activity_context=lambda: "",
        inject_context_block=lambda req, block: blocks.append(block),
        memory_api=types.SimpleNamespace(get_recent_memories=MagicMock(return_value=list(memories))),
        watch_log=lambda: list(watch_log),
    )
    return app, blocks


class SelfWatchContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.qq_context = load_command_module("qq_context")
        self.log = [
            {"time": _stamp(days=5), "title": "很久以前的", "up_name": "A", "score": 6},
            {"time": _stamp(hours=3), "title": "失败的一条", "evaluation_status": "failed", "score": 0},
            {"time": _stamp(hours=2), "title": "潮汐科普", "up_name": "示例UP", "score": 8, "review": "动画很直观"},
        ]

    async def test_owner_gets_recent_watched_videos_in_safe_share(self):
        # 只设了模式、没设旧开关（直接改配置文件的情况），也要注入
        app, blocks = _app({"MEMORY_ISOLATION_MODE": "safe_share"}, self.log)
        await self.qq_context.inject_bili_memory(app, Event("今天看了什么", admin=True), types.SimpleNamespace())
        self.assertEqual(len(blocks), 1)
        self.assertIn("潮汐科普", blocks[0])
        self.assertIn("8/10", blocks[0])
        self.assertIn("动画很直观", blocks[0])
        self.assertNotIn("失败的一条", blocks[0])
        self.assertNotIn("很久以前的", blocks[0])

    async def test_isolated_mode_shares_nothing(self):
        app, blocks = _app({"MEMORY_ISOLATION_MODE": "isolated"}, self.log)
        await self.qq_context.inject_bili_memory(app, Event("今天看了什么", admin=True), types.SimpleNamespace())
        self.assertEqual(blocks, [])

    async def test_non_admin_gets_nothing(self):
        app, blocks = _app({"MEMORY_ISOLATION_MODE": "safe_share"}, self.log)
        await self.qq_context.inject_bili_memory(app, Event("今天看了什么", admin=False), types.SimpleNamespace())
        self.assertEqual(blocks, [])


class OwnerFeedbackHintTests(unittest.IsolatedAsyncioTestCase):
    """#108：分享后问过主人喜不喜欢，主人回话时要提示模型可以记下来。"""

    def _run(self, umo, admin=True):
        qq_context = load_command_module("qq_context")
        app, blocks = _app({"OWNER_QQ_UMO": "aiocqhttp:FriendMessage:20002"}, [])
        app.qq_bindings = lambda: {}  # 没做 B站绑定也要提示
        app.owner_feedback_hint = lambda: "HINT"
        event = Event("挺好看的", admin=admin)
        event.unified_msg_origin = umo
        return qq_context, app, blocks, event

    async def test_hint_in_owner_session(self):
        qq_context, app, blocks, event = self._run("aiocqhttp:FriendMessage:20002")
        await qq_context.inject_bili_memory(app, event, types.SimpleNamespace())
        self.assertEqual(blocks, ["HINT"])

    async def test_own_wakeup_is_not_treated_as_the_owner_talking(self):
        qq_context, app, blocks, event = self._run("aiocqhttp:FriendMessage:20002")
        event.source_id = "astrbot_plugin_bilibili_ai_bot"
        await qq_context.inject_bili_memory(app, event, types.SimpleNamespace())
        self.assertEqual(blocks, [])

    async def test_no_hint_elsewhere_or_for_non_admin(self):
        for umo, admin in (("aiocqhttp:GroupMessage:1", True), ("aiocqhttp:FriendMessage:20002", False)):
            qq_context, app, blocks, event = self._run(umo, admin)
            await qq_context.inject_bili_memory(app, event, types.SimpleNamespace())
            self.assertEqual(blocks, [])


class OwnerFeedbackHintTextTests(unittest.TestCase):
    def test_hint_only_while_pending(self):
        from core.features._owner_feedback import OwnerFeedback, PENDING_SECONDS
        state = {"pending": {"bvid": "BV1xxxxxxxxx", "title": "潮汐", "ts": 1000.0}}
        fb = OwnerFeedback.__new__(OwnerFeedback)
        fb._file = types.SimpleNamespace(read=lambda default=None: state)
        self.assertIn("bili_owner_feedback", fb.hint(now=1000.0 + 60))
        self.assertIn("潮汐", fb.hint(now=1000.0 + 60))
        self.assertEqual(fb.hint(now=1000.0 + PENDING_SECONDS + 1), "")
        state["pending"] = {}
        self.assertEqual(fb.hint(now=1000.0), "")


class JsonBomTests(unittest.TestCase):
    def test_bom_file_reads(self):
        import tempfile, os
        from core.storage.json_file import JsonFile
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "bindings.json")
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write('{"20002": "10001"}')
            self.assertEqual(JsonFile(path).read({}), {"20002": "10001"})
            self.assertTrue(os.path.exists(path))
