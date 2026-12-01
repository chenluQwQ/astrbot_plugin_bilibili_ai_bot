"""Tests for optional zero-hard-dependency companion ecosystem bridge (companion.bilibot-bridge.v1).

Verifies both:
1. 100% standalone behavior with zero peer plugins loaded.
2. Full bridged behavior with mocked companion, external memory, and illustration plugins.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock

from test_webui_interest import _install_astrbot_stub

_install_astrbot_stub()
if "astrbot.api.event" not in sys.modules:
    _ev = ModuleType("astrbot.api.event")

    class _MessageChain:
        def __init__(self):
            self.chain = []

        def message(self, text):
            self.chain.append(text)
            return self

    _ev.MessageChain = _MessageChain
    sys.modules["astrbot.api.event"] = _ev

from core.app import BotApp
from core.domain.mood import Mood
from core.extensions import BiliBotCompanionExtensionAPI
from core.features._outward_actions import OutwardActions
from core.features._tell_owner import TellOwner
from core.features._watch_video import WatchVideo
from core.features.summaries import Summaries
from core.infra.companion_bridge import (
    ACTIVITY_REGISTRY_ATTR,
    ACTIVITY_SCHEMA,
    BRIDGE_SCHEMA,
    COMPANION_PLUGIN_ID,
    MEMORY_PLUGIN_ID,
    NAI_PLUGIN_ID,
    SOURCE_SURFACE,
    STATUS_SCHEMA,
    CompanionBridge,
    sanitize_public_role_projection,
)
from core.infra.image_gen import ImageGen
from core.infra.models import Models
from core.lifecycle.schedule_rules import ScheduleRules
from core.runner import Runner
from core.storage.json_file import JsonFile


class _FakeSettings:
    def __init__(self, values=None):
        self._values = dict(values or {})

    def get(self, key, default=None):
        return self._values.get(key, default)

    def int(self, key, default=0, *, minimum=None, maximum=None):
        raw = self._values.get(key, default)
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = int(default)
        if minimum is not None:
            val = max(minimum, val)
        if maximum is not None:
            val = min(maximum, val)
        return val


class _FakeActivityRegistry:
    def __init__(self):
        self.items = {}
        self._seq = 0

    def register(self, provider_id, **kwargs):
        self._seq += 1
        reg_id = f"reg-{self._seq}:{provider_id}"
        self.items[reg_id] = {"provider_id": provider_id, **kwargs}
        return reg_id

    def unregister(self, reg_id):
        return self.items.pop(reg_id, None) is not None


class _FakeContext:
    def __init__(self, stars=None, *, activity_registry=None):
        self._stars = dict(stars or {})
        self.sent_messages = []
        if activity_registry is not None:
            setattr(self, ACTIVITY_REGISTRY_ATTR, activity_registry)

    def get_registered_star(self, plugin_id):
        return self._stars.get(plugin_id)

    def get_all_stars(self):
        return list(self._stars.values())

    async def send_message(self, umo, chain):
        self.sent_messages.append((umo, chain))


def _make_star(name, star_cls, *, activated=True):
    return SimpleNamespace(name=name, star_cls=star_cls, activated=activated)


class CompanionBridgeStandaloneTests(unittest.IsolatedAsyncioTestCase):
    """Prove BiliBot works 100% cleanly standalone with zero external plugins."""

    async def test_standalone_bridge_is_silent_noop(self):
        ctx = _FakeContext()
        host = SimpleNamespace(
            context=ctx,
            settings=_FakeSettings({"ENABLE_COMPANION_BRIDGE": True, "ENABLE_MOOD": True}),
            config={},
        )
        bridge = CompanionBridge(host)

        self.assertFalse(bridge.is_companion_active())
        self.assertIsNone(await bridge.refresh_role_projection())
        self.assertIsNone(bridge.synced_mood())
        self.assertIsNone(bridge.synced_asleep())
        self.assertEqual(await bridge.persona_projection_block(), "")
        self.assertEqual(
            bridge.register_external_activities(
                host, run_proactive=lambda c, r: None, run_bangumi=lambda c, r: None, is_ready=lambda: True
            ),
            [],
        )
        coord = await bridge.coordinate_owner_share({"kind": "video_share", "bvid": "BV1xx411c7mD"})
        self.assertEqual(coord, {"handled": False, "deferred": False, "reason": "unavailable"})
        synced = await bridge.sync_experience("video_watch", title="测试视频", bvid="BV1xx411c7mD")
        self.assertEqual(synced, {"synced": False, "reason": "unavailable"})
        self.assertFalse(bridge.can_delegate_image_gen())
        self.assertIsNone(await bridge.delegate_image_generation("a sunset"))

    async def test_standalone_stop_event_policy(self):
        ctx = _FakeContext()
        for mode, expected in (("auto", True), ("always", True), ("never", False)):
            host = SimpleNamespace(
                context=ctx,
                settings=_FakeSettings({"BILI_SHARE_PRIVATE_STOP_EVENT": mode}),
            )
            host.companion_bridge = CompanionBridge(host)
            app = BotApp(host)
            self.assertEqual(app.should_stop_private_share_event(), expected, mode)

    async def test_standalone_mood_and_schedule_unaffected(self):
        with tempfile.TemporaryDirectory() as tmp:
            mood_file = JsonFile(Path(tmp) / "mood.json")
            settings = _FakeSettings({"ENABLE_MOOD": True, "SLEEP_START": 2, "SLEEP_END": 8})
            mood = Mood(mood_file, lambda: bool(settings.get("ENABLE_MOOD")), external_mood=lambda: None)
            label, guidance = mood.today()
            self.assertTrue(label)
            self.assertTrue(guidance)

            rules = ScheduleRules(lambda: settings, external_asleep=lambda: None)
            self.assertTrue(rules.sleep_window().is_asleep(datetime(2026, 12, 2, 3, 0)))
            self.assertFalse(rules.sleep_window().is_asleep(datetime(2026, 12, 2, 14, 0)))

    async def test_standalone_qq_share_and_tell_owner_fall_back_to_qq(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _FakeContext()
            settings = _FakeSettings(
                {
                    "ENABLE_COMPANION_BRIDGE": True,
                    "OWNER_QQ_UMO": "aiocqhttp:FriendMessage:10001",
                    "ENABLE_TELL_OWNER": True,
                    "TELL_OWNER_DAILY_LIMIT": 2,
                    "TELL_OWNER_GAP_HOURS": 1,
                }
            )
            host = SimpleNamespace(
                context=ctx,
                settings=settings,
                event_runtime=None,
                mood=SimpleNamespace(today=lambda: ("🌙 平静如常", "正常")),
                roles=SimpleNamespace(is_owner=lambda uid: False),
                states=SimpleNamespace(tell_owner=JsonFile(Path(tmp) / "tell_owner.json")),
            )
            host.companion_bridge = CompanionBridge(host)

            outward = OutwardActions(host)
            ok = await outward._send_owner_recommend_qq("这个很有意思", "BV1xx411c7mD")
            self.assertTrue(ok)
            self.assertEqual(len(ctx.sent_messages), 1)

            tell = TellOwner(host)
            sent = await tell.maybe_tell(
                {"mood": "开心", "text": "刚刚遇到一条很有梗的评论"},
                uid="42",
                username="路人甲",
                content="哈哈哈哈太真实了",
                channel="comment",
                now=1700000000.0,
            )
            self.assertTrue(sent)
            self.assertEqual(len(ctx.sent_messages), 2)


class CompanionBridgeEcosystemTests(unittest.IsolatedAsyncioTestCase):
    """Prove full optional integration when companion, memory, and illustration plugins exist."""

    async def test_role_projection_sanitization_and_sync(self):
        dirty = {
            "role_name": "测试角色",
            "persona_summary": "喜欢看动漫与科技视频的轻松性格",
            "speaking_style": "自然简短，不端着",
            "location_brief": "在家休息",
            "mood": "playful",
            "is_sleeping": True,
            "dnd_active": False,
            "private_chat_history": "SECRET PRIVATE TRANSCRIPT",
            "owner_qq": "123456789",
            "SESSDATA": "secret_cookie",
        }
        clean = sanitize_public_role_projection(dirty)
        self.assertIsNotNone(clean)
        self.assertEqual(clean["schema"], BRIDGE_SCHEMA)
        self.assertEqual(clean["mood_pair"], ("😏 有点皮", "偶尔多一点调侃。"))
        self.assertTrue(clean["is_sleeping"])
        self.assertNotIn("private_chat_history", clean)
        self.assertNotIn("owner_qq", clean)
        self.assertNotIn("SESSDATA", clean)

        companion_api = SimpleNamespace(get_public_role_projection=AsyncMock(return_value=dirty))
        ctx = _FakeContext(
            stars={COMPANION_PLUGIN_ID: _make_star(COMPANION_PLUGIN_ID, SimpleNamespace(extension_api=companion_api))}
        )
        settings = _FakeSettings(
            {
                "ENABLE_COMPANION_BRIDGE": True,
                "COMPANION_SYNC_PERSONA_MOOD": True,
                "COMPANION_FOLLOW_REST_SCHEDULE": True,
                "ENABLE_MOOD": True,
                "SLEEP_START": 2,
                "SLEEP_END": 8,
                "USE_ASTRBOT_PERSONA": False,
                "CUSTOM_SYSTEM_PROMPT": "基础系统设定",
                "BILI_SHARE_PRIVATE_STOP_EVENT": "auto",
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            host = SimpleNamespace(
                context=ctx,
                settings=settings,
                config={},
                states=SimpleNamespace(mood=JsonFile(Path(tmp) / "mood.json")),
                llm=SimpleNamespace(),
            )
            bridge = CompanionBridge(host)
            host.companion_bridge = bridge

            # Auto stop-event policy yields to companion so replies are not hijacked
            app = BotApp(host)
            self.assertFalse(app.should_stop_private_share_event())
            settings._values["BILI_SHARE_PRIVATE_STOP_EVENT"] = "always"
            self.assertTrue(app.should_stop_private_share_event())

            # Refresh projection & verify prompt/mood/sleep sync
            block = await bridge.persona_projection_block()
            self.assertIn("喜欢看动漫与科技视频", block)
            self.assertNotIn("SECRET PRIVATE TRANSCRIPT", block)

            models = Models(host)
            prompt = await models._get_system_prompt()
            self.assertIn("基础系统设定", prompt)
            self.assertIn("陪伴角色公开状态投影", prompt)

            mood = Mood(host.states.mood, lambda: bool(settings.get("ENABLE_MOOD")), external_mood=bridge.synced_mood)
            self.assertEqual(mood.today(), ("😏 有点皮", "偶尔多一点调侃。"))

            rules = ScheduleRules(lambda: settings, external_asleep=bridge.synced_asleep)
            # Even at 14:00 (outside local 2..8 sleep), companion is_sleeping=True pauses scheduling
            self.assertTrue(rules.sleep_window().is_asleep(datetime(2026, 12, 2, 14, 0)))

            # Turning off bridge immediately reverts to standalone behavior
            settings._values["ENABLE_COMPANION_BRIDGE"] = False
            self.assertFalse(rules.sleep_window().is_asleep(datetime(2026, 12, 2, 14, 0)))
            self.assertEqual(await bridge.persona_projection_block(), "")

    async def test_extension_api_status_contract_and_no_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = SimpleNamespace(
                _running=True,
                bili_http=SimpleNamespace(_has_cookie=lambda: True),
                settings=_FakeSettings(
                    {
                        "SESSDATA": "TOP_SECRET_COOKIE",
                        "DEDE_USER_ID": "998877",
                        "OWNER_MID": "112233",
                        "ENABLE_PROACTIVE": True,
                        "ENABLE_BANGUMI": True,
                        "ENABLE_COMPANION_BRIDGE": True,
                    }
                ),
                now_doing=SimpleNamespace(prompt=lambda: "正在看视频"),
                activity_logs=SimpleNamespace(
                    watch=SimpleNamespace(on_day=lambda day: [{"bvid": "BV1xx411c7mD"}]),
                    bangumi=SimpleNamespace(on_day=lambda day: []),
                    dynamic=SimpleNamespace(on_day=lambda day: [{"text": "动态1"}]),
                ),
                mood=SimpleNamespace(today=lambda: ("☀️ 心情不错", "语气稍微轻快一点。")),
            )
            api = BiliBotCompanionExtensionAPI(host)
            status = api.companion_v2_status()
            self.assertEqual(status["schema"], STATUS_SCHEMA)
            self.assertEqual(status["plugin_id"], "astrbot_plugin_bilibili_ai_bot")
            self.assertIs(status["enabled"], True)
            self.assertIs(status["runtime_ready"], True)
            self.assertEqual(set(status.keys()), {"schema", "plugin_id", "enabled", "runtime_ready"})
            # Scalar contract only + zero secret leakage
            serialized = repr(status) + repr(api.activity_snapshot())
            self.assertNotIn("TOP_SECRET_COOKIE", serialized)
            self.assertNotIn("998877", serialized)
            self.assertNotIn("112233", serialized)

    async def test_external_activity_registration_receipt_and_cleanup(self):
        registry = _FakeActivityRegistry()
        ctx = _FakeContext(activity_registry=registry)
        host = SimpleNamespace(
            context=ctx,
            settings=_FakeSettings(
                {"ENABLE_COMPANION_BRIDGE": True, "COMPANION_REGISTER_ACTIVITIES": True}
            ),
        )
        bridge = CompanionBridge(host)

        async def _fake_proactive(c, req):
            return bridge.build_activity_receipt("completed", "看了 2 个视频", ["视频A（8分）"])

        async def _fake_bangumi(c, req):
            return bridge.build_activity_receipt("completed", "追了 1 集番剧", ["测试番 第1话"])

        regs = bridge.register_external_activities(
            host, run_proactive=_fake_proactive, run_bangumi=_fake_bangumi, is_ready=lambda: True
        )
        self.assertEqual(len(regs), 2)
        self.assertEqual(len(registry.items), 2)

        provider_ids = {item["provider_id"] for item in registry.items.values()}
        self.assertEqual(provider_ids, {"bilibot.proactive_browse", "bilibot.bangumi"})

        receipt = await _fake_proactive(ctx, SimpleNamespace(budget_minutes=10))
        self.assertEqual(receipt["schema"], ACTIVITY_SCHEMA)
        self.assertEqual(receipt["state"], "completed")
        self.assertEqual(receipt["items"], ["视频A（8分）"])

        removed = bridge.unregister_external_activities()
        self.assertEqual(removed, 2)
        self.assertEqual(len(registry.items), 0)

    async def test_late_companion_load_lazily_registers_activities_once_without_log_spam(self):
        """Simulate alphabetical load order where bilibili_ai_bot starts before private_companion."""
        from unittest.mock import patch

        # Boot without private_companion loaded yet (no registry on context)
        ctx = _FakeContext(activity_registry=None)
        host = SimpleNamespace(
            _running=True,
            context=ctx,
            settings=_FakeSettings(
                {"ENABLE_COMPANION_BRIDGE": True, "COMPANION_REGISTER_ACTIVITIES": True}
            ),
            bili_http=SimpleNamespace(_has_cookie=lambda: True),
            activity_logs=SimpleNamespace(
                watch=SimpleNamespace(on_day=lambda d: [], recent=lambda: []),
                bangumi=SimpleNamespace(on_day=lambda d: [], recent=lambda: []),
            ),
            activities=SimpleNamespace(_run_activity_now=lambda kind, **kw: None),
        )
        bridge = CompanionBridge(host)
        host.companion_bridge = bridge
        runner = Runner(host)

        with patch("core.infra.companion_bridge.logger") as mock_logger:
            # 1. Startup misses companion because it has not loaded yet — zero log spam
            runner._register_companion_activities()
            self.assertEqual(bridge._activity_registrations, [])
            await runner._sync_companion_bridge_tick()
            await runner._sync_companion_bridge_tick()
            self.assertEqual(bridge._activity_registrations, [])
            mock_logger.info.assert_not_called()
            mock_logger.warning.assert_not_called()

            # 2. private_companion finishes loading 24s later and attaches its activity registry
            registry = _FakeActivityRegistry()
            setattr(ctx, ACTIVITY_REGISTRY_ATTR, registry)

            # 3. Next main_loop tick lazily registers both activities and logs ONCE
            await runner._sync_companion_bridge_tick()
            self.assertEqual(len(bridge._activity_registrations), 2)
            provider_ids = {item["provider_id"] for item in registry.items.values()}
            self.assertEqual(provider_ids, {"bilibot.proactive_browse", "bilibot.bangumi"})
            self.assertEqual(mock_logger.info.call_count, 1)

            # 4. Subsequent ticks do NOT re-register or log again
            await runner._sync_companion_bridge_tick()
            await runner._sync_companion_bridge_tick()
            self.assertEqual(len(registry.items), 2)
            self.assertEqual(mock_logger.info.call_count, 1)

            # 5. If private_companion hot-reloads with a fresh registry, re-registers cleanly once
            reloaded_registry = _FakeActivityRegistry()
            setattr(ctx, ACTIVITY_REGISTRY_ATTR, reloaded_registry)
            await runner._sync_companion_bridge_tick()
            self.assertEqual(len(registry.items), 0)
            self.assertEqual(len(reloaded_registry.items), 2)
            self.assertEqual(mock_logger.info.call_count, 2)

            # 6. Clean teardown unregisters from the active registry
            self.assertEqual(bridge.unregister_external_activities(), 2)
            self.assertEqual(len(reloaded_registry.items), 0)

    async def test_main_loop_lazily_registers_activities_when_companion_loads_mid_run(self):
        """Drive Runner.main_loop() end-to-end across ticks as private_companion loads."""
        from unittest.mock import patch

        ctx = _FakeContext(activity_registry=None)
        late_registry = _FakeActivityRegistry()
        ticks = 0

        class _FakeScheduler:
            def phase(self, _now):
                return "awake"

            async def tick(self, _now):
                nonlocal ticks
                ticks += 1
                if ticks == 1:
                    # private_companion finishes booting after tick 1
                    setattr(ctx, ACTIVITY_REGISTRY_ATTR, late_registry)
                elif ticks >= 3:
                    host._running = False

        host = SimpleNamespace(
            _running=True,
            context=ctx,
            settings=_FakeSettings(
                {
                    "ENABLE_COMPANION_BRIDGE": True,
                    "COMPANION_REGISTER_ACTIVITIES": True,
                    "POLL_INTERVAL": 0,
                }
            ),
            bili_http=SimpleNamespace(_has_cookie=lambda: True),
            activity_logs=SimpleNamespace(
                watch=SimpleNamespace(on_day=lambda d: [], recent=lambda: []),
                bangumi=SimpleNamespace(on_day=lambda d: [], recent=lambda: []),
            ),
            activities=SimpleNamespace(
                _scheduler=lambda: _FakeScheduler(),
                _run_activity_now=lambda kind, **kw: None,
            ),
        )
        bridge = CompanionBridge(host)
        host.companion_bridge = bridge
        runner = Runner(host)

        with patch("core.infra.companion_bridge.logger") as mock_logger:
            runner._register_companion_activities()
            self.assertEqual(bridge._activity_registrations, [])
            await runner.main_loop()
            self.assertEqual(ticks, 3)
            self.assertEqual(len(bridge._activity_registrations), 2)
            self.assertEqual(
                {item["provider_id"] for item in late_registry.items.values()},
                {"bilibot.proactive_browse", "bilibot.bangumi"},
            )
            self.assertEqual(mock_logger.info.call_count, 1)

    async def test_coordinated_share_dnd_and_ledger_dedup(self):
        submitted = []

        async def _submit(body):
            submitted.append(body)
            return {"accepted": True, "reason": "queued_in_companion"}

        # Case 1: Companion DND active -> deferred, zero QQ spam
        dnd_api = SimpleNamespace(
            get_public_role_projection=AsyncMock(return_value={"dnd_active": True}),
            submit_proactive_share_candidate=_submit,
        )
        ctx = _FakeContext(
            stars={COMPANION_PLUGIN_ID: _make_star(COMPANION_PLUGIN_ID, SimpleNamespace(extension_api=dnd_api))}
        )
        settings = _FakeSettings(
            {
                "ENABLE_COMPANION_BRIDGE": True,
                "COMPANION_COORDINATE_SHARE": True,
                "OWNER_QQ_UMO": "aiocqhttp:FriendMessage:10001",
                "ENABLE_TELL_OWNER": True,
                "TELL_OWNER_DAILY_LIMIT": 2,
                "TELL_OWNER_GAP_HOURS": 1,
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            host = SimpleNamespace(
                context=ctx,
                settings=settings,
                event_runtime=None,
                mood=SimpleNamespace(today=lambda: ("🌙 平静如常", "正常")),
                roles=SimpleNamespace(is_owner=lambda uid: False),
                states=SimpleNamespace(tell_owner=JsonFile(Path(tmp) / "tell_owner.json")),
            )
            host.companion_bridge = CompanionBridge(host)
            outward = OutwardActions(host)
            tell = TellOwner(host)

            self.assertFalse(await outward._send_owner_recommend_qq("推荐视频", "BV1dnd000001"))
            self.assertFalse(
                await tell.maybe_tell(
                    {"mood": "开心", "text": "有人夸了视频"},
                    uid="88",
                    username="观众",
                    content="好评",
                    channel="comment",
                    now=1700000000.0,
                )
            )
            self.assertEqual(ctx.sent_messages, [])
            self.assertEqual(submitted, [])

            # Case 2: Companion awake & accepts delivery -> handled=True, zero duplicate QQ send
            dnd_api.get_public_role_projection = AsyncMock(return_value={"dnd_active": False, "is_sleeping": False})
            host.companion_bridge.invalidate_projection()

            self.assertTrue(await outward._send_owner_recommend_qq("推荐视频", "BV1ok0000002"))
            self.assertTrue(
                await tell.maybe_tell(
                    {"mood": "开心", "text": "有人夸了视频"},
                    uid="88",
                    username="观众",
                    content="好评",
                    channel="comment",
                    now=1700000000.0,
                )
            )
            self.assertEqual(ctx.sent_messages, [])
            self.assertEqual(len(submitted), 2)
            self.assertEqual(submitted[0]["source_surface"], SOURCE_SURFACE)
            self.assertEqual(submitted[0]["kind"], "video_share")
            self.assertEqual(submitted[1]["kind"], "tell_owner")

    async def test_memory_experience_sync_idempotent_with_source_surface(self):
        recorded = []

        async def _record(payload):
            recorded.append(payload)

        mem_plugin = SimpleNamespace(extension_api=SimpleNamespace(record_external_experience=_record))
        ctx = _FakeContext(stars={MEMORY_PLUGIN_ID: _make_star(MEMORY_PLUGIN_ID, mem_plugin)})
        host = SimpleNamespace(
            context=ctx,
            settings=_FakeSettings({"ENABLE_COMPANION_BRIDGE": True, "COMPANION_SYNC_MEMORY": True}),
        )
        bridge = CompanionBridge(host)

        first = await bridge.sync_experience(
            "video_watch",
            title="手绘动画幕后",
            summary="讲解原画流程",
            score=9.0,
            mood="开心",
            review="分镜讲解很扎实",
            bvid="BV1mem000001",
            occurred_at="2026-12-02 12:30",
        )
        dup = await bridge.sync_experience(
            "video_watch",
            title="手绘动画幕后",
            summary="讲解原画流程",
            bvid="BV1mem000001",
            occurred_at="2026-12-02 12:35",
        )
        daily = await bridge.sync_experience(
            "daily_summary",
            title="2026-12-02 B站生活小结",
            summary="今天看了两部喜欢的动画短片。",
            occurred_at="2026-12-02",
        )
        self.assertTrue(first["synced"])
        self.assertFalse(dup["synced"])
        self.assertEqual(dup["reason"], "duplicate")
        self.assertTrue(daily["synced"])
        self.assertEqual(len(recorded), 2)
        self.assertEqual(recorded[0]["source_surface"], "bilibili")
        self.assertEqual(recorded[0]["metadata"]["source_surface"], "bilibili")
        self.assertEqual(recorded[0]["external_event_id"], "bili:watch:BV1mem000001:2026-12-02")
        self.assertEqual(recorded[1]["external_event_id"], "bili:daily_summary:2026-12-02")

    async def test_real_memory_companion_keyword_only_record_persona_life(self):
        captured = []

        class _RealMemoryCompanionBridge:
            async def record_persona_life(self, *, content: str, **kwargs):
                captured.append((content, kwargs))
                return kwargs.get("memory_id") or "ok"

        mem_plugin = SimpleNamespace(memory_companion=_RealMemoryCompanionBridge())
        ctx = _FakeContext(stars={"MemoryCompanion": _make_star("MemoryCompanion", mem_plugin)})
        host = SimpleNamespace(
            context=ctx,
            settings=_FakeSettings({"ENABLE_COMPANION_BRIDGE": True, "COMPANION_SYNC_MEMORY": True}),
        )
        bridge = CompanionBridge(host)
        res = await bridge.sync_experience(
            "video_watch",
            title="咖啡手冲指南",
            summary="讲了水温和研磨度",
            score=8.5,
            mood="开心",
            review="挺实用的",
            bvid="BV1real000001",
            occurred_at="2026-12-02 15:00",
        )
        self.assertTrue(res["synced"])
        self.assertEqual(len(captured), 1)
        content, kwargs = captured[0]
        self.assertIn("咖啡手冲指南", content)
        self.assertEqual(kwargs["source_plugin"], "astrbot_plugin_bilibili_ai_bot")
        self.assertEqual(kwargs["memory_id"], "bili:watch:BV1real000001:2026-12-02")
        self.assertEqual(kwargs["metadata"]["source_surface"], "bilibili")
        self.assertNotIn("bilibili", kwargs["tags"])

    async def test_external_activity_receipt_survives_capped_200_row_watch_log(self):
        import asyncio

        today = datetime.now().strftime("%Y-%m-%d")

        class _CappedWatchLog:
            def __init__(self):
                self._rows = [
                    {"time": f"{today} 09:{i // 60:02d}", "bvid": f"BV1OLD{i:06d}", "title": f"旧视频{i}", "score": 7.0}
                    for i in range(200)
                ]

            def recent(self):
                return list(self._rows[-200:])

            def on_day(self, day):
                return [r for r in self._rows[-200:] if str(r.get("time", "")).startswith(day)]

            def append_new(self, row):
                self._rows.append(row)
                self._rows = self._rows[-200:]

        watch_log = _CappedWatchLog()
        registry = _FakeActivityRegistry()
        ctx = _FakeContext(activity_registry=registry)

        async def _fake_watch():
            watch_log.append_new({"time": f"{today} 18:30", "bvid": "BV1NEW000001", "title": "刚看完的新视频", "score": 9.0})

        host = SimpleNamespace(
            _running=True,
            context=ctx,
            settings=_FakeSettings({"ENABLE_COMPANION_BRIDGE": True, "COMPANION_REGISTER_ACTIVITIES": True}),
            bili_http=SimpleNamespace(_has_cookie=lambda: True),
            activity_logs=SimpleNamespace(watch=watch_log, bangumi=SimpleNamespace(on_day=lambda d: [], recent=lambda: [])),
            activities=SimpleNamespace(_run_activity_now=lambda kind, **kw: asyncio.create_task(_fake_watch())),
        )
        host.companion_bridge = CompanionBridge(host)
        runner = Runner(host)
        runner._register_companion_activities()
        entry = next(v for v in registry.items.values() if v["provider_id"] == "bilibot.proactive_browse")
        receipt = await entry["execute"](ctx, SimpleNamespace(budget_minutes=10))
        self.assertEqual(receipt["state"], "completed")
        self.assertEqual(len(receipt["items"]), 1)
        self.assertIn("刚看完的新视频", receipt["items"][0])

    async def test_nai_image_delegation_copies_safely_and_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_img = Path(tmp) / "peer_output.png"
            src_img.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")

            async def _gen(owner, request):
                return {"handled": True, "image_path": str(src_img)}

            nai_plugin = SimpleNamespace(extension_api=SimpleNamespace(generate_for_companion=_gen))
            ctx = _FakeContext(stars={NAI_PLUGIN_ID: _make_star(NAI_PLUGIN_ID, nai_plugin)})
            settings = _FakeSettings(
                {
                    "ENABLE_COMPANION_BRIDGE": True,
                    "COMPANION_DELEGATE_IMAGE_GEN": True,
                    "IMAGE_GEN_BACKEND": "nai_plugin",
                }
            )
            host = SimpleNamespace(context=ctx, settings=settings, bili_http=None)
            host.companion_bridge = CompanionBridge(host)
            images = ImageGen(host)

            self.assertTrue(images.is_ready())
            out_path = await images.generate("cherry blossoms at dusk")
            self.assertIsNotNone(out_path)
            self.assertTrue(os.path.isfile(out_path))
            # Returned path is a separate temp copy so caller os.remove() never deletes peer's file
            self.assertNotEqual(os.path.abspath(out_path), os.path.abspath(src_img))
            os.remove(out_path)
            self.assertTrue(src_img.is_file())

            # When peer plugin is absent, is_ready() is False and generate() degrades cleanly to None
            ctx._stars.clear()
            self.assertFalse(images.is_ready())
            self.assertIsNone(await images.generate("cherry blossoms at dusk"))


if __name__ == "__main__":
    unittest.main()
