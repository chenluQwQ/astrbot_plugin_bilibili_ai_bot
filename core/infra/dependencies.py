"""启动后查一遍用到才加载的依赖，缺了在后台补装（#138）。

``aiohttp-socks``、``lunardate`` 用到时才 import，``yt-dlp`` 当命令跑：缺了插件照样加载成功，
AstrBot 只在导入报 ``ModuleNotFoundError`` 时才补装，所以不会管它们。

- 用 AstrBot 自己的安装器：镜像、版本约束跟着它的配置，和它装别的插件排同一把锁，不会撞在一起
- 那把锁也管插件导入，刚启动就装会让后面的插件等着，所以等 ``WAIT_SECONDS`` 秒再装
- 每次启动只试一次；失败写清原因和手动安装的命令，不影响插件运行
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import tempfile

from astrbot.api import logger

from ..network import redact_proxy_error
from .host_view import HostView

WAIT_SECONDS = 60
REQUIREMENTS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "requirements.txt")
# 包名 → import 用的模块名
LAZY = {"aiohttp-socks": "aiohttp_socks", "lunardate": "lunardate", "yt-dlp": "yt_dlp"}


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def requirement_lines(names, path: str = REQUIREMENTS_FILE) -> list[str]:
    """``requirements.txt`` 里这几个包的原行（带版本要求）；没写的只用包名。"""
    lines = {}
    with open(path, encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            name = re.split(r"[\[<>=!~; ]", line, maxsplit=1)[0].lower()
            lines[name] = line
    return [lines.get(name, name) for name in names]


class Dependencies(HostView):
    """一个插件一个：后台任务记在这里。"""

    HOST_API = frozenset({"config", "processes"})

    def __init__(self, host):
        super().__init__(host)
        self._task = None

    def missing(self) -> list[str]:
        return [name for name, module in LAZY.items()
                if not _installed(module) and not (name == "yt-dlp" and self.processes._find_command(name))]

    def start(self):
        missing = self.missing()
        if not missing:
            return None
        logger.warning(f"[BiliBot] 缺少依赖：{'、'.join(missing)}。{WAIT_SECONDS} 秒后在后台补装，不影响插件启动")
        self._task = asyncio.create_task(self._install())
        return self._task

    def cancel(self):
        if self._task is not None:
            self._task.cancel()

    async def _install(self):
        await asyncio.sleep(WAIT_SECONDS)
        missing = self.missing()  # 等的时候可能已经被 AstrBot 装上了
        if not missing:
            return
        lines = requirement_lines(missing)
        by_hand = "pip install " + " ".join(f'"{line}"' for line in lines)
        try:
            await self._run_installer(lines)
        except Exception as exc:
            reason = redact_proxy_error(exc, self.config)[:300]
            logger.error(f"[BiliBot] 依赖没装上（这次启动不再试）：{reason}。可以在 AstrBot 的 Python 环境里手动装：{by_hand}")
            return
        left = self.missing()
        if left:
            logger.error(f"[BiliBot] 安装跑完了，但还是找不到 {'、'.join(left)}。可以手动装：{by_hand}")
        else:
            logger.info(f"[BiliBot] 依赖补装好了：{'、'.join(missing)}")

    @staticmethod
    async def _run_installer(lines):
        from astrbot.core import pip_installer
        handle, path = tempfile.mkstemp(suffix="_bilibot_requirements.txt")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write("\n".join(lines) + "\n")
            await pip_installer.install(requirements_path=path)
        finally:
            os.remove(path)
