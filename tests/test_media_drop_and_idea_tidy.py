"""AstrBot 删掉图片/视频只用文字重试时不收回答；QQ 命令不被分享解析抢走；动态池子跟着设置清理。"""
import ast
import pathlib
import time
import types
import unittest

# 先导入它：它会装上假的 astrbot 模块。
import test_autonomous_ranges  # noqa: F401

from core.features.dynamic_post import DynamicPost
from core.features.share import _COMMAND_WORD
from core.infra.vision import Vision, _image_mime
from core.video_diagnostics import get_call_diagnostic
from test_dynamic_ideas import PostHost

ANSWER = "视频里有一只猫在弹钢琴"


class ProviderOpenAIOfficial:
    """照 AstrBot 的同名通道：内容是 list 时，附件报错就删掉图片、只用文字重试，不抛错。"""

    def __init__(self, error=None):
        self.error = error
        self.prompt = None

    def answer(self, prompt):
        self.prompt = prompt
        if self.error is None:
            return ANSWER
        if isinstance(prompt, list) and any(part.get("type") == "image_url" for part in prompt):
            return "照着标题编的"
        raise self.error


class ProviderOpenRouter(ProviderOpenAIOfficial):
    pass


class ProviderOpenAIResponses(ProviderOpenAIOfficial):
    """只认 text 和 image_url，别的直接丢掉；附件报错时删掉所有带 image_url 键的部分再试。"""

    def __init__(self, error=None):
        super().__init__(error)
        self.sent = []

    def answer(self, prompt):
        self.prompt = prompt
        parts = [part for part in prompt if part.get("type") in ("text", "image_url")]
        self.sent.append(parts)
        if self.error is not None and any(part["type"] == "image_url" for part in parts):
            parts = [part for part in parts if "image_url" not in part] or [{"type": "text", "text": "[图片]"}]
            self.sent.append(parts)
        return ANSWER


class ProviderGoogleGenAI:
    prompt = None

    def answer(self, prompt):
        self.prompt = prompt
        return ANSWER


class _BadRequest(Exception):
    status_code = 400


class _Host:
    def __init__(self, provider):
        self.config = {}
        self.settings = {}

        class _Context:
            def get_provider_by_id(self, provider_id):
                return provider

            async def llm_generate(self, **kwargs):
                return types.SimpleNamespace(completion_text=provider.answer(kwargs["prompt"]))

        self.context = _Context()


FRAME = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
         {"type": "text", "text": "描述画面"}]


class MediaDropTests(unittest.IsolatedAsyncioTestCase):
    async def _rejected(self, message, provider_cls=ProviderOpenAIOfficial):
        vision = Vision(_Host(provider_cls(_BadRequest(message))))
        self.assertIsNone(await vision._astrbot_multimodal_generate("p/vision", FRAME))
        return get_call_diagnostic().get("rejection")

    async def test_attachment_error_is_raised_instead_of_answered_from_text(self):
        for message in ("Error code: 400 - invalid_attachment: cannot read",
                        "Error code: 400 - The model is not a VLM (Vision Language Model). Please use text-only prompts."):
            self.assertEqual(await self._rejected(message), "unsupported", message)

    async def test_channels_built_on_the_openai_one_are_covered(self):
        self.assertEqual(await self._rejected("invalid_attachment", ProviderOpenRouter), "unsupported")

    async def test_moderation_is_not_a_model_capability(self):
        self.assertEqual(await self._rejected("Error code: 400 - invalid image: content moderated"), "other")

    async def test_normal_answer_passes_with_the_same_parts(self):
        provider = ProviderOpenAIOfficial()
        self.assertEqual(await Vision(_Host(provider))._astrbot_multimodal_generate("p/vision", FRAME), ANSWER)
        self.assertEqual(list(provider.prompt), FRAME)

    async def test_responses_channel_never_retries_with_only_the_title(self):
        provider = ProviderOpenAIResponses(_BadRequest("invalid_attachment"))
        await Vision(_Host(provider))._astrbot_multimodal_generate("p/vision", FRAME)
        self.assertEqual(provider.sent[-1], [{"type": "text", "text": "[图片]"}])
        self.assertNotIn("image_url", FRAME[1])

    async def test_responses_channel_does_not_send_video_it_would_drop(self):
        uri = "data:video/mp4;base64,AAAA"
        for part in ({"type": "video_url", "video_url": {"url": uri}},
                     {"type": "file", "file": {"filename": "a.mp4", "file_data": uri}}):
            provider = ProviderOpenAIResponses()
            result = await Vision(_Host(provider))._astrbot_multimodal_generate("p/vision", [part, FRAME[1]])
            self.assertIsNone(result)
            self.assertEqual(provider.sent, [])
            self.assertEqual(get_call_diagnostic().get("rejection"), "unsupported")

    async def test_channels_that_only_take_a_list_still_get_one(self):
        for provider in (ProviderOpenAIResponses(), ProviderGoogleGenAI()):
            self.assertEqual(await Vision(_Host(provider))._astrbot_multimodal_generate("p/vision", FRAME), ANSWER)
            self.assertIsInstance(provider.prompt, list)

    async def test_text_only_call_is_left_alone(self):
        provider = ProviderOpenAIOfficial()
        await Vision(_Host(provider))._astrbot_multimodal_generate("p/vision", [{"type": "text", "text": "hi"}])
        self.assertIsInstance(provider.prompt, list)

    def test_plugin_never_imports_its_own_logging(self):
        """插件市场的要求：日志只用 astrbot.api 的 logger。"""
        root = pathlib.Path(__file__).resolve().parent.parent
        files = [root / "main.py", *sorted((root / "core").rglob("*.py"))]
        found = []
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
                if any(name.split(".")[0] in ("logging", "loguru") for name in names):
                    found.append(f"{path.relative_to(root)}:{node.lineno}")
        self.assertEqual(found, [])

    def test_image_mime_from_header(self):
        import base64
        self.assertEqual(_image_mime(base64.b64encode(b"\x89PNG\r\n\x1a\n0000").decode()), "image/png")
        self.assertEqual(_image_mime(base64.b64encode(b"RIFF0000WEBPVP8 ").decode()), "image/webp")
        self.assertEqual(_image_mime(base64.b64encode(b"GIF89a000000").decode()), "image/gif")
        self.assertEqual(_image_mime(base64.b64encode(b"\xff\xd8\xff\xe0").decode()), "image/jpeg")


class ShareCommandWordTests(unittest.TestCase):
    def test_commands_after_prefix_stripped_are_skipped(self):
        for text in ("bili测试查询 BV1xx411c7mD", "biliUMO", "bili解析", "bili性格回滚 2"):
            self.assertTrue(_COMMAND_WORD.match(text), text)

    def test_links_and_chat_are_not_commands(self):
        for text in ("bilibili.com/video/BV1xx411c7mD", "BV1xx411c7mD 好看", "b23.tv/abc", "bili上有个视频BV1xx"):
            self.assertFalse(_COMMAND_WORD.match(text), text)

    def test_every_registered_command_matches(self):
        import pathlib
        import re
        main = (pathlib.Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
        names = re.findall(r'filter\.command\("([^"]+)"', main)
        self.assertTrue(names)
        for name in names:
            self.assertTrue(_COMMAND_WORD.match(name), name)


def _idea(pool, key, kind="分享", source="proactive"):
    return pool.add(key=key, kind=kind, source=source, title=key, angle="想说的", now=time.time())


class IdeaTidyTests(unittest.TestCase):
    def test_turning_off_from_video_drops_video_ideas_keeps_external(self):
        host = PostHost([], {"DYNAMIC_FROM_VIDEO": False})
        _idea(host.pool, "BV1")
        _idea(host.pool, "ep:9", source="bangumi")
        _idea(host.pool, "feed:x", kind="转述", source="feed")
        DynamicPost(host).tidy_ideas()
        states = {item["key"]: (item["state"], item["reason"]) for item in host.pool.all()}
        self.assertEqual(states["BV1"][0], "dropped")
        self.assertIn("看完视频", states["BV1"][1])
        self.assertEqual(states["ep:9"][0], "dropped")
        self.assertEqual(states["feed:x"][0], "pending")

    def test_custom_topics_without_a_kind_drop_that_kind(self):
        host = PostHost([], {"DYNAMIC_TOPICS": ["吐槽：具体的事", "日常：作息"]})
        _idea(host.pool, "BV1", kind="分享")
        _idea(host.pool, "BV2", kind="吐槽")
        offered = DynamicPost(host)._offered_ideas()
        self.assertEqual([item["key"] for item in offered], ["BV2"])

    def test_free_text_topics_do_not_filter(self):
        host = PostHost([], {"DYNAMIC_TOPICS": ["随便聊聊"]})
        _idea(host.pool, "BV1", kind="分享")
        self.assertEqual(len(DynamicPost(host)._offered_ideas()), 1)


class MediaHeavyNoteTests(unittest.TestCase):
    def _post(self, entries):
        host = PostHost([])
        for entry in entries:
            host.dynamic_log.record({"time": "2026-11-20 10:00", **entry})
        return DynamicPost(host)

    def test_note_when_most_recent_posts_are_about_videos(self):
        post = self._post([{"text": "这个视频笑死", "bvid": "BV1"}, {"text": "《某番》第三集"},
                           {"text": "今天下雨"}, {"text": "看了个视频"}])
        note = post._media_heavy_note()
        self.assertIn("4 条动态里有 3 条", note)

    def test_no_note_when_mixed(self):
        post = self._post([{"text": "这个视频笑死", "bvid": "BV1"}, {"text": "今天下雨"}, {"text": "晚饭吃面"}])
        self.assertEqual(post._media_heavy_note(), "")

    def test_weekly_and_comment_sync_do_not_count(self):
        post = self._post([{"text": "视频1", "comment_sync": True}, {"text": "视频2", "weekly": True},
                           {"text": "视频3", "bvid": "BV3"}])
        self.assertEqual(post._media_heavy_note(), "")


if __name__ == "__main__":
    unittest.main()
