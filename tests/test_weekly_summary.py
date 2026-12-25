import asyncio
from datetime import datetime
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from itself import itself
from summary_parts import summary_parts


ROOT = Path(__file__).resolve().parents[1]


class _Logger:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


def _load_weekly_module(temp_dir):
    package_name = "weekly_test_core"
    package = sys.modules.setdefault(package_name, types.ModuleType(package_name))
    package.__path__ = [str(ROOT / "core")]

    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = sys.modules.setdefault("astrbot.api", types.ModuleType("astrbot.api"))
    api.logger = _Logger()
    astrbot.api = api

    config_name = f"{package_name}.config"
    config = types.ModuleType(config_name)
    for name in (
        "WATCH_LOG_FILE",
        "BANGUMI_WATCH_LOG_FILE",
        "DYNAMIC_LOG_FILE",
        "PROACTIVE_LOG_FILE",
        "WEEKLY_SUMMARY_FILE",
        "DAILY_SUMMARY_FILE",
        "PREFERENCE_STATE_FILE",
        "MEMORY_FILE",
        "MEMORY_SYNC_STATE_FILE",
    ):
        setattr(config, name, str(Path(temp_dir) / f"{name.lower()}.json"))
    config.TEMP_IMAGE_DIR = str(Path(temp_dir) / "images")
    sys.modules[config_name] = config

    # 上一个测试临时目录里的路径不能留着
    for name in [n for n in sys.modules if n.startswith((f"{package_name}.features", f"{package_name}.infra", f"{package_name}.domain"))]:
        del sys.modules[name]
    return types.SimpleNamespace(
        SummaryParts=summary_parts(package_name),
        SummaryImage=importlib.import_module(f"{package_name}.infra.summary_image").SummaryImage,
    )


class WeeklySummaryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.module = _load_weekly_module(self.temp_dir.name)
        self.bot = self.module.SummaryParts()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_excerpt_removes_account_identifiers_and_urls(self):
        excerpt = self.bot.activity_digest._weekly_excerpt(
            "[2026-08-16 12:00] 用户123456(小明)说：看看这个 https://example.com/a | Bot回复：好 UID:9988"
        )
        self.assertNotIn("123456", excerpt)
        self.assertNotIn("9988", excerpt)
        self.assertNotIn("https://", excerpt)
        self.assertIn("观众说：", excerpt)

    def test_live_heading_is_parsed_as_its_own_section(self):
        summary = """📅 周报 | 08.09 ~ 08.16
━━━━━━━━━━━━
视频2个 · 直播1场

📺 视频
看了一个很有意思的灯塔短片。

🎙️ 直播
有人聊到配乐，顺着说了两句。

✍️ 碎碎念
这周留下来的都是小片段。"""
        stats, sections = self.bot.summary_image._parse_weekly_sections(summary)
        self.assertEqual(stats, "视频2个 · 直播1场")
        self.assertEqual([title for title, _body in sections], ["视频", "直播", "碎碎念"])

    def test_long_report_renders_without_exceeding_canvas_limit(self):
        if not self.bot.summary_image._find_weekly_font():
            self.skipTest("系统未安装可渲染中文的字体")
        body = "这是用于检查自动换行和极端长文本裁切的内容。" * 80
        sections = "\n\n".join(
            f"{heading}\n{body}"
            for heading in ("📺 视频", "🎬 追番", "🎙️ 直播", "💬 评论区", "📢 动态", "✍️ 碎碎念")
        )
        summary = f"📅 周报 | 08.09 ~ 08.16\n━━━━━━━━━━━━\n视频30个 · 番剧11集 · 动态3条 · 互动7次 · 直播2场\n\n{sections}"
        path = self.bot.summary_image._render_weekly_summary_image(summary)
        self.assertIsNotNone(path)
        self.assertTrue(Path(path).exists())

        from PIL import Image

        with Image.open(path) as image:
            self.assertEqual(image.width, 1080)
            self.assertLess(image.height, 4000)

    def test_daily_render_uses_daily_filename(self):
        if not self.bot.summary_image._find_weekly_font():
            self.skipTest("系统未安装可渲染中文的字体")
        path = self.bot.summary_image._render_weekly_summary_image("今天看了一段轻松的动画，记住了结尾那句台词。", report_kind="daily")
        self.assertIsNotNone(path)
        self.assertTrue(Path(path).name.startswith("daily_summary_"))
        from PIL import Image

        with Image.open(path) as image:
            self.assertEqual(image.width, 1080)
            self.assertLess(image.height, 1000)

    def test_lines_do_not_start_with_punctuation_or_split_words(self):
        if not self.bot.summary_image._find_weekly_font():
            self.skipTest("系统未安装可渲染中文的字体")
        from PIL import Image, ImageDraw

        image = self.bot.summary_image
        draw, font = ImageDraw.Draw(Image.new("RGB", (8, 8))), image._load_weekly_font(34)
        text = "他说「GPU-accelerated」是显卡加速的意思，我查了一遍才敢回，结果他早就知道了。《潮汐》也看了，挺好看的。" * 3
        for width in range(300, 700, 34):
            lines = image._wrap_weekly_text(draw, text, font, width)
            self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", ""))
            self.assertFalse([line for line in lines if line[0] in "，。」》" or line[-1] in "「《"], (width, lines))
            self.assertEqual(sum("GPU-accelerated" in line for line in lines), 3)

    def test_diary_sentence_with_a_middle_dot_is_not_taken_for_stats(self):
        text = "看了一个视频，讲《海·风》的，动态也发了一条。"
        self.assertEqual(self.bot.summary_image._parse_weekly_sections(text), ("", [("本周摘要", text)]))

    def test_kaomoji_survives_and_missing_glyphs_are_dropped(self):
        image = self.bot.summary_image
        self.assertEqual(image._clean_weekly_render_text("好耶(´▽`)，用 `ls` **看看**"), "好耶(´▽`)，用 ls 看看")
        if not image._find_weekly_font():
            self.skipTest("系统未安装可渲染中文的字体")
        self.assertEqual(image._drop_missing_glyphs("好\ue123耶", image._load_weekly_font(34)), "好耶")

    def test_prompt_requires_selection_instead_of_recounting(self):
        module = self.module

        class Bot(module.SummaryParts):
            models = itself

            def __init__(self):
                self.config = {}
                self.prompt = ""

            def _collect_weekly_data(self, days=7):
                return {
                    "videos": [{"title": "灯塔", "up_name": "某UP", "score": 8, "mood": "平静", "review": "结尾的雾号很有意思"}],
                    "bangumi": [],
                    "dynamics": [],
                    "proactive_comments": [],
                    "chat_count": 1,
                    "active_users": [("123456", 1)],
                    "chat_highlights": ["观众说：结尾是什么意思？ | Bot回复：像是在等下一班船。"],
                    "live_events": [],
                }

            async def _get_system_prompt(self):
                return "测试人设"

            async def _llm_call(self, prompt, **_kwargs):
                self.prompt = prompt
                return "📅 周报 | 08.09 ~ 08.16\n视频1个 · 互动1次\n\n📺 视频\n记住了灯塔结尾的雾号。\n\n✍️ 碎碎念\n这一周很安静。"

        bot = Bot()
        bot.activity_digest._collect_weekly_data = bot._collect_weekly_data
        result = asyncio.run(bot.summaries._generate_weekly_summary())
        self.assertIsNotNone(result)
        # 日记版：素材是一条条事情加当时的感想，不再有 emoji 栏目模板和取舍步骤。
        self.assertIn("用第一人称写这一周的周记", bot.prompt)
        self.assertIn("《灯塔》", bot.prompt)
        self.assertIn("结尾的雾号很有意思", bot.prompt)
        self.assertNotIn("📌", bot.prompt)
        self.assertNotIn("找出2-4个", bot.prompt)
        self.assertNotIn("123456", bot.prompt)

    def test_data_style_lists_records_without_calling_model(self):
        module = self.module

        class Bot(module.SummaryParts):
            models = itself

            def __init__(self):
                self.config = {"WEEKLY_SUMMARY_STYLE": "data"}
                self.called = False

            def _collect_weekly_data(self, days=7):
                return {
                    "videos": [
                        {"title": "灯塔", "up_name": "某UP", "score": 8, "review": "结尾的雾号很有意思", "tname": "纪录片"},
                        {"title": "开箱", "up_name": "乙", "score": 3, "review": "一般", "tname": "纪录片"},
                        {"title": "坏的", "evaluation_status": "failed"},
                    ],
                    "bangumi": [], "dynamics": [{"text": "周报", "weekly": True}], "proactive_comments": [],
                    "chat_count": 2, "active_users": [("123456", 2)],
                    "chats": [{"user_id": "123456"}, {"user_id": "123456"}],
                    "chat_highlights": ["观众说：私事"], "live_events": [],
                }

            async def _get_system_prompt(self):
                return "测试人设"

            async def _llm_call(self, prompt, **_kwargs):
                self.called = True
                return "不该用到"

        bot = Bot()
        bot.activity_digest._collect_weekly_data = bot._collect_weekly_data
        result = asyncio.run(bot.summaries._generate_weekly_summary())
        self.assertFalse(bot.called)
        self.assertIn("看完 2 个，平均 5.5 分；没看成 1 个", result)
        self.assertIn("分最高：《灯塔》，UP 某UP，8 分，结尾的雾号很有意思", result)
        self.assertIn("看得多的分区：纪录片 2", result)
        self.assertIn("回了 2 次，和 1 个人聊过", result)
        self.assertNotIn("📢", result)  # 只有周报自己那条动态，不算
        self.assertNotIn("123456", result)
        self.assertNotIn("私事", result)

    def test_new_editorial_headings_are_parsed(self):
        summary = """📅 周报 | 08.16 ~ 08.23
━━━━━━━━━━━━
视频3个 · 互动1次

📌 本周切片
灯塔结尾的雾号，比解释剧情更让人记得住。

🎢 意外与反差
本来想看科普，最后却被旧建筑的空镜留下了。

🧭 兴趣坐标
还不能算稳定偏好，但废墟与老建筑值得继续找。"""
        stats, sections = self.bot.summary_image._parse_weekly_sections(summary)
        self.assertEqual(stats, "视频3个 · 互动1次")
        self.assertEqual(
            [title for title, _body in sections],
            ["本周切片", "意外与反差", "兴趣坐标"],
        )

    def test_missing_cjk_font_falls_back_to_text_delivery(self):
        with mock.patch.object(self.module.SummaryImage, "_find_weekly_font", return_value=None):
            path = self.bot.summary_image._render_weekly_summary_image("📌 本周切片\n这里应该显示中文。")
        self.assertIsNone(path)

    def test_bundled_cjk_font_is_a_valid_fallback(self):
        bundled = ROOT / "assets" / "fonts" / "NotoSansSC-VF.otf"
        self.assertTrue(bundled.is_file())
        self.assertTrue(self.bot.summary_image._weekly_font_has_chinese(str(bundled)))

        self.bot.config = {}
        with mock.patch.object(
            self.bot.summary_image,
            "_weekly_font_has_chinese",
            side_effect=lambda path: Path(path) == bundled,
        ):
            selected = self.bot.summary_image._find_weekly_font()
        self.assertEqual(Path(selected), bundled)

    def test_structured_daily_summary_keeps_video_signals_without_private_text(self):
        data = self.bot.activity_digest._empty_activity_data()
        data["videos"] = [{
            "time": "2026-08-20 20:00",
            "bvid": "BV-test",
            "title": "灯塔短片",
            "up_name": "某UP",
            "tname": "动画",
            "score": 8.6,
            "score_reason": "雾号与构图很有余味",
            "mood": "平静",
            "review": "结尾没有解释完，反而更像梦。",
            "preference_signals": [{
                "type": "theme", "value": "灯塔", "polarity": "curious",
                "strength": 0.8, "evidence": "结尾留下悬念",
            }],
            "search_keywords": ["灯塔动画短片"],
        }]
        data["chat_count"] = 1
        data["chat_highlights"] = []
        structured = self.bot.activity_digest._build_structured_activity_summary(
            data,
            period_key="2026-08-20",
            preferences=[],
            feedback=[],
        )
        encoded = str(structured)
        self.assertEqual(structured["counts"]["videos"], 1)
        self.assertEqual(structured["video_highlights"][0]["score"], 8.6)
        self.assertEqual(structured["high_score_partitions"][0]["name"], "动画")
        self.assertEqual(structured["frequent_high_score_ups"][0]["name"], "某UP")
        self.assertEqual(structured["mood_distribution"][0], {"mood": "平静", "count": 1})
        self.assertEqual(structured["preference_evidence"][0]["value"], "灯塔")
        self.assertIn("灯塔动画短片", structured["search_keywords"])
        self.assertNotIn("user_id", encoded)

    def test_private_chat_text_is_not_used_as_weekly_highlight(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.bot._memory = [{
            "memory_type": "chat", "time": now, "user_id": "42",
            "source": "bilibili_private", "text": "这是一段私信原文",
        }]
        self.bot.json_store._load_json = lambda _path, default: default
        data = self.bot.activity_digest._collect_weekly_data()
        self.assertEqual(data["chat_count"], 1)
        self.assertEqual(data["chat_highlights"], [])


if __name__ == "__main__":
    unittest.main()
