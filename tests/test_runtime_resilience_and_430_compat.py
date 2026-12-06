"""Regression tests for AstrBot 4.30 config compat, startup provider wait / memo_review resilience,
video data URI channel precheck, and offloaded/cached keyed_json SQLite access.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import threading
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
from core.storage.keyed_json import KeyedDocs, StateDocs, guard_main_thread_sync_sqlite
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
        # Explicit modalities without video -> rejected
        p_img_only = _FakeProvider("p1", {"type": "openai_chat_completion", "modalities": ["text", "image"]})
        self.assertIsNotNone(_astrbot_provider_video_rejection(p_img_only))

        # Native Google GenAI adapter -> rejected before hitting media_utils ValueError
        p_gemini = ProviderGoogleGenAI("p2", {"type": "googlegenai_chat_completion", "modalities": ["text", "image", "video"]})
        self.assertIsNotNone(_astrbot_provider_video_rejection(p_gemini))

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


class KeyedJsonAsyncOffloadAndCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bilibot-offload-")
        self.db = os.path.join(self.dir, "bilibot.sqlite3")
        self.opened = []

    def tearDown(self):
        for docs in self.opened:
            docs.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def test_whole_doc_aread_awrite_run_off_main_thread(self):
        docs = StateDocs(self.dir, STATE_FILES)
        docs.connect(self.db)
        self.opened.append(docs)

        main_tid = threading.get_ident()
        observed_tids: list[int] = []
        orig_write = docs.daily_plan.write

        def tracked_write(data):
            observed_tids.append(threading.get_ident())
            return orig_write(data)

        docs.daily_plan.write = tracked_write
        await docs.daily_plan.awrite({"date": "2026-12-07", "slots": 3})
        self.assertEqual(len(observed_tids), 1)
        self.assertNotEqual(observed_tids[0], main_tid, "SQLite write must run in worker executor, not event loop thread")

        # Async read returns deepcopy and does not mutate cache
        val = await docs.daily_plan.aread({})
        self.assertEqual(val, {"date": "2026-12-07", "slots": 3})
        val["slots"] = 999
        self.assertEqual(docs.daily_plan.read({})["slots"], 3)

        # Delete updates both SQLite and cache
        await docs.daily_plan.adelete()
        self.assertEqual(await docs.daily_plan.aread({}), {})

    async def test_keyed_doc_aupdate_runs_off_main_thread_and_persists(self):
        docs = KeyedDocs(self.dir, PEOPLE_FILES)
        docs.connect(self.db)
        self.opened.append(docs)

        main_tid = threading.get_ident()
        tids: list[int] = []

        def bump(data):
            tids.append(threading.get_ident())
            return {**data, "u1": int(data.get("u1", 0)) + 1}

        updated = await docs.affection.aupdate(bump, {})
        self.assertEqual(updated, {"u1": 1})
        self.assertNotEqual(tids[0], main_tid)
        # Re-open DB to verify write-through durability
        docs.close()
        reopened = KeyedDocs(self.dir, PEOPLE_FILES)
        reopened.connect(self.db)
        self.opened.append(reopened)
        self.assertEqual(reopened.affection.read({}), {"u1": 1})

    async def test_main_thread_sync_sqlite_guard_blocks_direct_io_and_allows_executor(self):
        docs = StateDocs(self.dir, STATE_FILES)
        docs.connect(self.db)
        self.opened.append(docs)

        # Default (off): zero interference
        docs.daily_plan.write({"default": True})

        # Enabled (raise): direct sync SQLite on running event loop main thread is intercepted
        with guard_main_thread_sync_sqlite("raise"):
            with self.assertRaises(RuntimeError):
                docs.daily_plan.write({"blocked": True})
            with self.assertRaises(RuntimeError):
                docs.daily_plan.delete()
            docs.daily_plan._invalidate_cache()
            with self.assertRaises(RuntimeError):
                docs.daily_plan.read({})

            # Async thread-executor APIs pass 100% cleanly under raise mode
            await docs.daily_plan.awrite({"offloaded": True})
            self.assertEqual(await docs.daily_plan.aread({}), {"offloaded": True})
            await docs.daily_plan.adelete()
            self.assertEqual(await docs.daily_plan.aread({}), {})

        # Env var opt-in also activates the guard
        prev_env = os.environ.get("BILIBOT_GUARD_SYNC_SQLITE_MAIN_THREAD")
        os.environ["BILIBOT_GUARD_SYNC_SQLITE_MAIN_THREAD"] = "raise"
        try:
            with self.assertRaises(RuntimeError):
                docs.daily_plan.write({"blocked_via_env": True})
            await docs.daily_plan.awrite({"env_offloaded": True})
            self.assertEqual(await docs.daily_plan.aread({}), {"env_offloaded": True})
        finally:
            if prev_env is None:
                os.environ.pop("BILIBOT_GUARD_SYNC_SQLITE_MAIN_THREAD", None)
            else:
                os.environ["BILIBOT_GUARD_SYNC_SQLITE_MAIN_THREAD"] = prev_env


if __name__ == "__main__":
    unittest.main()
