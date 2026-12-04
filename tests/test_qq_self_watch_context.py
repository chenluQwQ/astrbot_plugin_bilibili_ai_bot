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
