"""Regression tests for AstrBot 4.30 config compat, startup provider wait / memo_review resilience,
video data URI channel precheck, and the keyed_json in-memory text cache.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

from test_autonomous_ranges import _install_astrbot_stub  # noqa: F401
from core.config import PEOPLE_FILES, STATE_FILES
from core.domain.memos import Memos
from core.features.memo_review import MemoReview
from core.infra.llm import LLMGateway
from core.infra.vision import Vision, _astrbot_provider_video_rejection, _has_video_data_uri
from core.runner import Runner
from core.storage.keyed_json import KeyedDocs, StateDocs
from video_parts import VideoParts


class _FakeProvider:
    def __init__(self, pid: str, config: dict | None = None):
        self._id = pid
        self.provider_config = config if config is not None else {}

    def meta(self):
        return types.SimpleNamespace(id=self._id)


class ProviderGoogleGenAI(_FakeProvider):
    """Simulates AstrBot's native Google GenAI adapter class name."""


class AstrBot430FallbackConfigTests(unittest.TestCase):
    def _gateway(self, cfg: dict, providers: list[_FakeProvider]) -> LLMGateway:
        by_id = {p.meta().id: p for p in providers}
        ctx = types.SimpleNamespace(
            get_config=lambda: cfg,
            get_all_providers=lambda: list(providers),
            get_provider_by_id=lambda pid: by_id.get(pid),
        )
        return LLMGateway(lambda: {}, lambda: ctx)

    def test_reads_fallback_provider_ids_from_astrbot_430_agent_section(self):
        provs = [_FakeProvider("primary"), _FakeProvider("fb_430_a"), _FakeProvider("fb_430_b")]
        cfg_430 = {
            "agent": {
                "runtime": "astrbot",
                "config": {"model": {"fallback_provider_ids": ["fb_430_a", "fb_430_b"]}},
            }
        }
        gw = self._gateway(cfg_430, provs)
        self.assertEqual(gw.resolve_fallback_providers("primary"), ["fb_430_a", "fb_430_b"])

    def test_falls_back_to_astrbot_429_agent_runner_section(self):
        provs = [_FakeProvider("primary"), _FakeProvider("fb_429")]
        cfg_429 = {
            "agent_runner": {
                "config": {"model": {"fallback_provider_ids": ["fb_429"]}},
            }
        }
        gw = self._gateway(cfg_429, provs)
        self.assertEqual(gw.resolve_fallback_providers("primary"), ["fb_429"])

    def test_empty_agent_section_still_falls_back_to_agent_runner(self):
        provs = [_FakeProvider("primary"), _FakeProvider("fb_legacy")]
        cfg_mixed = {
            "agent": {"config": {}},
            "agent_runner": {"config": {"model": {"fallback_provider_ids": ["fb_legacy"]}}},
        }
        gw = self._gateway(cfg_mixed, provs)
        self.assertEqual(gw.resolve_fallback_providers("primary"), ["fb_legacy"])


class ProviderReadyTests(unittest.TestCase):
    def _models(self, config, loaded):
        from core.infra.models import Models
        ctx = types.SimpleNamespace(
            get_using_provider=lambda: loaded.get("default"),
            get_provider_by_id=lambda pid: loaded.get(pid),
        )
        return Models(types.SimpleNamespace(config=config, context=ctx))

    def test_configured_provider_not_loaded_yet_is_not_ready(self):
        models = self._models({"LLM_PROVIDER_ID": "my_model"}, {})
        self.assertFalse(models.is_provider_ready())

    def test_configured_provider_loaded_is_ready(self):
        models = self._models({"LLM_PROVIDER_ID": "my_model"}, {"my_model": _FakeProvider("my_model")})
        self.assertTrue(models.is_provider_ready())

    def test_default_provider(self):
        self.assertFalse(self._models({}, {}).is_provider_ready())
        prov = _FakeProvider("astr_default")
        self.assertTrue(self._models({}, {"default": prov, "astr_default": prov}).is_provider_ready())


class StartupRaceAndMemoReviewResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_memo_review_defers_when_provider_not_ready_then_succeeds(self):
        memos = Memos.in_memory()
        self.addCleanup(memos.close)
        now_ts = datetime.now().timestamp()
        memos.add(kind="video", target="BV1Ab411c7X1", from_uid="1", from_name="甲", when="tomorrow", source="comment", now=now_ts)
        memos.add(kind="video", target="BV1Ab411c7X2", from_uid="2", from_name="乙", when="tomorrow", source="comment", now=now_ts)

        state = {"ready": False, "calls": 0}

        async def llm_call(prompt, **_kw):
            state["calls"] += 1
            return '{"drop":[{"id":2,"reason":"不想看了"}]}'

        async def get_sys():
            return "人设"

        host = types.SimpleNamespace(
            memo_tool=types.SimpleNamespace(enabled=lambda: True, _memos=lambda: memos),
            models=types.SimpleNamespace(
                is_provider_ready=lambda: state["ready"],
                _llm_call=llm_call,
                _get_system_prompt=get_sys,
            ),
            settings={},
        )
        review = MemoReview(host)

        # ProviderManager not initialized yet: must defer without calling LLM or marking reviewed
        await review.maybe_review()
        self.assertEqual(state["calls"], 0)
        self.assertEqual(len(memos.pending()), 2)

        # Once ProviderManager becomes ready, next tick succeeds cleanly
        state["ready"] = True
        await review.maybe_review()
        self.assertEqual(state["calls"], 1)
        self.assertEqual([m["id"] for m in memos.pending()], [1])

        # Already completed today: second call is a no-op
        await review.maybe_review()
        self.assertEqual(state["calls"], 1)

    async def test_memo_review_handles_none_llm_response_without_json_error_and_caps_retries(self):
        memos = Memos.in_memory()
        self.addCleanup(memos.close)
        memos.add(
            kind="video", target="BV1Ab411c7X1", from_uid="1", from_name="甲",
            when="tomorrow", source="comment", now=datetime.now().timestamp(),
        )
        calls = 0

        async def llm_returns_none(prompt, **_kw):
            nonlocal calls
            calls += 1
            return None

        async def get_sys():
            return "人设"

        host = types.SimpleNamespace(
            memo_tool=types.SimpleNamespace(enabled=lambda: True, _memos=lambda: memos),
            models=types.SimpleNamespace(
                is_provider_ready=lambda: True,
                _llm_call=llm_returns_none,
                _get_system_prompt=get_sys,
            ),
            settings={},
        )
        review = MemoReview(host)
        for _ in range(5):
            await review.maybe_review()
        # Bounded retries (3 attempts), never loops indefinitely and drops nothing
        self.assertEqual(calls, 3)
        self.assertEqual(len(memos.pending()), 1)

    async def test_runner_waits_for_provider_ready_before_first_tick(self):
        events: list[str] = []
        checks = {"n": 0}

        def is_ready():
            checks["n"] += 1
            return checks["n"] >= 3

        class _Scheduler:
            async def tick(self, _now):
                events.append("tick")
                host._running = False

            def phase(self, _now):
                return "asleep"

        host = types.SimpleNamespace(
            _running=True,
            models=types.SimpleNamespace(is_provider_ready=is_ready),
            activities=types.SimpleNamespace(_scheduler=lambda: _Scheduler()),
            settings=types.SimpleNamespace(get=lambda _k: 1),
        )
        runner = Runner(host)
        runner._PROVIDER_READY_POLL_INTERVAL = 0.01
        runner._PROVIDER_READY_TIMEOUT = 1.0

        await runner.main_loop()
        self.assertGreaterEqual(checks["n"], 3)
        self.assertEqual(events, ["tick"])


class VideoDataUriChannelPrecheckTests(unittest.IsolatedAsyncioTestCase):
    def test_detects_video_data_uri_parts(self):
        self.assertTrue(_has_video_data_uri([{"type": "image_url", "image_url": {"url": "data:video/mp4;base64,AA=="}}]))
        self.assertTrue(_has_video_data_uri([{"type": "video_url", "video_url": {"url": "data:video/webm;base64,AA=="}}]))
        self.assertTrue(_has_video_data_uri([{"type": "file", "file": {"file_data": "data:video/mp4;base64,AA=="}}]))
        self.assertFalse(_has_video_data_uri([{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]))
        self.assertFalse(_has_video_data_uri([{"type": "text", "text": "hello"}]))

    def test_provider_video_rejection_rules(self):
        # AstrBot 4.30 的 modalities 选项里没有 video：只勾了文本/图像的 OpenAI 兼容通道照样要试
        p_img_only = _FakeProvider("p1", {"type": "openai_chat_completion", "modalities": ["text", "image", "tool_use"]})
        self.assertIsNone(_astrbot_provider_video_rejection(p_img_only))

        # Native Google GenAI / Anthropic adapters -> rejected before hitting media_utils ValueError
        p_gemini = ProviderGoogleGenAI("p2", {"type": "googlegenai_chat_completion", "modalities": ["text", "image"]})
        self.assertIsNotNone(_astrbot_provider_video_rejection(p_gemini))
        p_claude = _FakeProvider("p5", {"type": "anthropic_chat_completion"})
        self.assertIsNotNone(_astrbot_provider_video_rejection(p_claude))

        # OpenAI-compatible gateway declaring video modality (or unset modalities) -> allowed to try
        p_openai_video = _FakeProvider("p3", {"type": "openai_chat_completion", "modalities": ["text", "image", "video"]})
        self.assertIsNone(_astrbot_provider_video_rejection(p_openai_video))
        p_openai_default = _FakeProvider("p4", {"type": "openai_chat_completion"})
        self.assertIsNone(_astrbot_provider_video_rejection(p_openai_default))

    async def test_precheck_skips_llm_generate_for_unsupported_channel_and_allows_frames(self):
        llm_calls: list[list[str]] = []
        provider = ProviderGoogleGenAI("gemini/native", {"type": "googlegenai_chat_completion"})

        class _Ctx:
            def get_provider_by_id(self, pid):
                return provider if pid == "gemini/native" else None

            async def llm_generate(self, **kwargs):
                llm_calls.append([p.get("type") for p in kwargs.get("prompt") or []])
                return types.SimpleNamespace(completion_text="frame ok")

        class _Probe(VideoParts):
            def __init__(self):
                self.config = {"VIDEO_VISION_FPS": 2}
                self.context = _Ctx()
                self.vision = Vision(self)

        bot = _Probe()
        with tempfile.TemporaryDirectory() as tmp:
            seg = Path(tmp) / "seg.mp4"
            seg.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
            res = await bot.video_watch._try_video_direct(
                str(seg), "描述", "gemini", "gemini/native", None, "", {}, ""
            )
        self.assertIsNone(res)
        # Crucial: llm_generate was NEVER called with video/mp4 data URI!
        self.assertEqual(llm_calls, [])
        # Normal JPEG frame images still go through llm_generate cleanly
        frame_res = await bot.vision._astrbot_multimodal_generate(
            "gemini/native",
            [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,/9j/"}},
                {"type": "text", "text": "describe"},
            ],
        )
        self.assertEqual(frame_res, "frame ok")
        self.assertEqual(llm_calls, [["image_url", "text"]])


class KeyedJsonCacheTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bilibot-cache-")
        self.db = os.path.join(self.dir, "bilibot.sqlite3")
        self.opened = []

    def tearDown(self):
        for docs in self.opened:
            docs.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _open(self, cls, files):
        docs = cls(self.dir, files)
        docs.connect(self.db)
        self.opened.append(docs)
        return docs

    def _count_selects(self, docs):
        seen = []
        docs._conn.set_trace_callback(lambda sql: seen.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
        return seen

    def test_reads_and_writes_do_not_query_after_connect(self):
        states = self._open(StateDocs, STATE_FILES)
        people = self._open(KeyedDocs, PEOPLE_FILES)
        state_selects = self._count_selects(states)
        people_selects = self._count_selects(people)
        states.daily_plan.write({"date": "2026-12-07"})
        self.assertEqual(states.daily_plan.read({}), {"date": "2026-12-07"})
        people.affection.update(lambda d: {**d, "u1": 3}, {})
        self.assertEqual(people.affection.read({}), {"u1": 3})
        self.assertEqual(state_selects, [])
        self.assertEqual(people_selects, [])

    def test_wal_enabled(self):
        states = self._open(StateDocs, STATE_FILES)
        self.assertEqual(states._conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")

    def test_returned_data_is_independent_of_cache(self):
        states = self._open(StateDocs, STATE_FILES)
        people = self._open(KeyedDocs, PEOPLE_FILES)
        states.daily_plan.write({"slots": [1]})
        got = states.daily_plan.read({})
        got["slots"].append(2)
        self.assertEqual(states.daily_plan.read({}), {"slots": [1]})
        people.affection.write({"u1": {"tags": ["a"]}})
        got = people.affection.read({})
        got["u1"]["tags"].append("b")
        self.assertEqual(people.affection.read({}), {"u1": {"tags": ["a"]}})

    def test_cache_matches_database_order_after_reopen(self):
        people = self._open(KeyedDocs, PEOPLE_FILES)
        people.affection.write({"a": 1, "b": 2, "c": 3})
        people.affection.write({"c": 30, "d": 4, "a": 10})  # b 删掉；a、c 留在原位；d 排最后
        cached = people.affection.read({})
        self.assertEqual(list(cached), ["a", "c", "d"])
        people.close()
        reopened = self._open(KeyedDocs, PEOPLE_FILES)
        self.assertEqual(list(reopened.affection.read({}).items()), list(cached.items()))

    def test_delete_and_reopen(self):
        states = self._open(StateDocs, STATE_FILES)
        states.daily_plan.write({"x": 1})
        states.daily_plan.delete()
        self.assertEqual(states.daily_plan.read({}), {})
        states.close()
        reopened = self._open(StateDocs, STATE_FILES)
        self.assertEqual(reopened.daily_plan.read({}), {})

    def test_failed_write_leaves_cache_consistent_with_database(self):
        people = self._open(KeyedDocs, PEOPLE_FILES)
        people.affection.write({"u1": 1})
        real = people._conn
        doc = people.affection

        class _Broken:
            def executemany(self, *a, **k):
                raise sqlite3.OperationalError("disk I/O error")

            def __getattr__(self, name):
                return getattr(real, name)

        doc._conn = _Broken()
        with self.assertRaises(sqlite3.OperationalError):
            doc.write({"u1": 2})
        doc._conn = real
        self.assertEqual(doc.read({}), {"u1": 1})


if __name__ == "__main__":
    unittest.main()
