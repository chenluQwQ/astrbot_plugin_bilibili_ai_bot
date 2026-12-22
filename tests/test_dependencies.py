"""启动后补装用到才加载的依赖（#138）：缺了才装、只试一次、失败不抛并写清手动命令。"""
import asyncio
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

import test_autonomous_ranges  # noqa: F401  装上假的 astrbot 模块
from core.infra import dependencies
from core.infra.dependencies import LAZY, Dependencies, requirement_lines


class DependencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.have = set(LAZY.values())
        self.install = AsyncMock(side_effect=self._install)
        self.requested = []
        core = types.ModuleType("astrbot.core")
        core.pip_installer = types.SimpleNamespace(install=self.install)
        for patcher in (patch.object(dependencies, "_installed", lambda name: name in self.have),
                        patch.object(dependencies, "WAIT_SECONDS", 0),
                        patch.dict(sys.modules, {"astrbot.core": core})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.command = None
        self.deps = Dependencies(types.SimpleNamespace(
            config={}, processes=types.SimpleNamespace(_find_command=lambda _name: self.command)))

    async def _install(self, requirements_path):
        with open(requirements_path, encoding="utf-8") as file:
            self.requested = file.read().split()
        self.have = set(LAZY.values())

    async def test_nothing_missing_does_nothing(self):
        self.assertIsNone(self.deps.start())
        self.install.assert_not_awaited()

    async def test_installs_only_the_missing_ones_with_their_versions(self):
        self.have = {"yt_dlp"}
        with patch.object(dependencies, "logger") as logger:
            await self.deps.start()
        self.assertEqual(self.requested, requirement_lines(["aiohttp-socks", "lunardate"]))
        self.assertTrue(all(">=" in line for line in self.requested))
        self.assertIn("依赖补装好了", logger.info.call_args[0][0])

    async def test_yt_dlp_command_is_enough(self):
        self.have.discard("yt_dlp")
        self.command = "/usr/bin/yt-dlp"
        self.assertIsNone(self.deps.start())

    async def test_failure_is_logged_once_with_the_manual_command(self):
        self.have.discard("lunardate")
        self.install.side_effect = RuntimeError("连不上镜像")
        with patch.object(dependencies, "logger") as logger:
            await self.deps.start()
        message = logger.error.call_args[0][0]
        self.assertIn("连不上镜像", message)
        self.assertIn('pip install "lunardate', message)
        self.assertEqual(self.install.await_count, 1)

    async def test_already_installed_while_waiting(self):
        self.have.discard("lunardate")
        task = self.deps.start()
        self.have.add("lunardate")
        await task
        self.install.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
