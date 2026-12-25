"""QQ 里让 Bot 解析 B站分享：走和自动解析同一条管线（``features/share.py``），触发方式记作 llm。

AstrBot 给每次工具调用限时（默认 120 秒），到点会把还在下载的视频一起掐掉。所以先等一小会儿，没发完就留在后台接着发，
发成了再把 Bot 叫起来接着说。没发成不用叫，原因已经发到聊天里了。
"""
import asyncio

from astrbot.api import logger
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool, ToolExecResult
from astrbot.core.astr_agent_context import AstrAgentContext
from pydantic import Field
from pydantic.dataclasses import dataclass


SEND_INLINE_WAIT = 30
SENT_NOTICE = (
    "（插件通知，不是对方发来的消息）刚才在后台下载的视频已经发到这个聊天里了，不用再发一次。"
    "可以顺着刚才的对话说一句；对方当时还让你做别的，可以接着做。没看过这个视频的话，先不评价内容。"
)


def build(kit):
    app = kit.app
    plugin = kit.plugin
    app.share_send_tasks = set()

    def finish_send(task):
        app.share_send_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning(f"[BiliBot] 工具发视频出错: {task.exception()}")

    @dataclass
    class ParseBiliShareTool(FunctionTool[AstrAgentContext]):
        name: str = "bili_parse_video"
        description: str = (
            "Parse a Bilibili video link, short link, or BV ID and directly send it to the current "
            "chat: parse card plus original video in groups, just the original video in private "
            "chats. Use when the user explicitly asks "
            "to parse or send a Bilibili video. Do not call it merely because a quoted message "
            "contains a Bilibili link; the user's current message must show parse intent."
        )
        parameters: dict = Field(default_factory=lambda: {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Bilibili URL/BV ID; use 'recent' when the user means the video above",
                },
            },
            "required": [],
        })

        async def call(self, context: ContextWrapper[AstrAgentContext], **kwargs) -> ToolExecResult:
            if not plugin.settings.get("ENABLE_BILI_SHARE_PARSE"):
                return "B站视频解析总开关已关闭，管理员可用 /bili开关 解析 开启。"
            if not plugin.settings.get("BILI_SHARE_PARSE_LLM_TRIGGER_ENABLED"):
                return "LLM解析触发已关闭，管理员可用 /bili开关 LLM解析 开启。"
            target = str(kwargs.get("target", "") or "").strip()
            event = getattr(getattr(context, "context", None), "event", None)
            if event is None:
                return "当前工具调用没有关联聊天事件，无法直接发送解析结果。"
            # 工具仅在 LLM 已判断用户有解析意图后调用；此时才读取引用正文。
            event_text = app.collect_share_text(event, include_reply=True)
            target = f"{target}\n{event_text}" if target else event_text

            # 出错都会发一条说明（show_errors）；一条都没经过这里，是视频已经由 OneBot 直接发出去了。
            sent = asyncio.Event()
            in_background = asyncio.Event()

            async def send():
                async for result in app.handle_share(
                    event,
                    text_override=target,
                    trigger_mode="llm",
                    show_errors=True,
                    on_sent=sent.set,
                ):
                    await event.send(result)
                if in_background.is_set() and sent.is_set():
                    await app.wake_agent(event, SENT_NOTICE)

            task = asyncio.create_task(send())
            app.share_send_tasks.add(task)
            task.add_done_callback(finish_send)
            # asyncio.wait 超时或被取消都不会取消 task
            await asyncio.wait({task}, timeout=SEND_INLINE_WAIT)
            if not task.done():
                in_background.set()
                return "视频还在下载，好了会直接发到当前聊天。告诉对方稍等就好，不要重复调用这个工具，也不要说已经发了。"
            if task.cancelled():
                return "发送被中断了。"
            task.result()
            return "已直接发到当前聊天（视频，或者没发成的原因）；不要重复输出视频信息或链接。"

    return ParseBiliShareTool,
