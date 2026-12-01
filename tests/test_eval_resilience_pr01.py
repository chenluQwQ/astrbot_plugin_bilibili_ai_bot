"""Regression tests for LLM/vision resilience, cache protection, and reply protocol:
- Deep LLM fallback provider chain (>3 fallbacks)
- Vision circuit breaker, multimodal fallback filtering, and video/mp4 rejection guard
- Summary-failure analysis_basis downgrade, cache poison prevention, and rewatch recovery
- Proactive browse early abort when LLM circuit is OPEN
- Bilingual (Chinese + English) FEEDBACK_KINDS in output_protocol
- Private-poll -509 backoff on message handling + wrapped cause + non-empty exception_detail
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from test_autonomous_ranges import _install_astrbot_stub

_install_astrbot_stub()

import core.features.private_poll as private_poll_module
from core.domain.memos import REWATCH_NOTE, Memos
from core.domain.private_inbox import PrivateInbox
from core.domain.video_watch import VideoWatch
from core.features._watch_round import PROACTIVE_WATCH, _WatchRound
from core.features._watch_video import WatchVideo
from core.infra.llm import CircuitState
from core.infra.vision import Vision, classify_vision_rejection
from core.output_protocol import ReplyProtocolError, parse_reply_envelope
from core.settings import Settings
from core.video_diagnostics import exception_detail, get_call_diagnostic
from llm_fakes import LegacyModels
from private_parts import PrivateParts
from proactive_parts import ProactiveParts
from reply_owners import HostFile
from video_parts import VideoParts


class _HttpError(RuntimeError):
    def __init__(self, msg, status_code):
        super().__init__(msg)
        self.status_code = status_code


class _FallbackCtx:
    def __init__(self, primary, fallbacks, available, outcomes, providers_cfg=None):
        self.primary = primary
        self.fallbacks = fallbacks
        self.available = available
        self.outcomes = dict(outcomes)
        self.providers_cfg = providers_cfg or []
        self.calls = []

    def get_using_provider(self):
        return types.SimpleNamespace(meta=lambda: types.SimpleNamespace(id=self.primary))

    def get_all_providers(self):
        return [types.SimpleNamespace(meta=lambda pid=pid: types.SimpleNamespace(id=pid)) for pid in self.available]

    def get_config(self):
        cfg = {"agent_runner": {"config": {"model": {"fallback_provider_ids": list(self.fallbacks)}}}}
        if self.providers_cfg:
            cfg["provider"] = self.providers_cfg
        return cfg

    async def llm_generate(self, **kwargs):
        pid = kwargs["chat_provider_id"]
        self.calls.append(pid)
        item = self.outcomes.get(pid, "ok")
        if isinstance(item, list):
            item = item.pop(0) if item else "ok"
        if isinstance(item, Exception):
            raise item
        return types.SimpleNamespace(completion_text=item)


class _LLMBot(LegacyModels):
    def __init__(self, context, **config):
        self.config = {"LLM_CIRCUIT_FAILURE_THRESHOLD": 2, "LLM_CIRCUIT_COOLDOWN_SECONDS": 120, **config}
        self.context = context


class DeepFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_reaches_fifth_fallback_provider_beyond_old_cap_of_three(self):
        fallbacks = ["fb-1", "fb-2", "fb-3", "fb-4", "fb-5"]
        outcomes = {
            "primary": _HttpError("503 down", 503),
            "fb-1": ConnectionError("refused 1"),
            "fb-2": ConnectionError("refused 2"),
            "fb-3": ConnectionError("refused 3"),
            "fb-4": _HttpError("502 gateway", 502),
            "fb-5": "escaped via 5th fallback",
        }
        ctx = _FallbackCtx("primary", fallbacks, ["primary", *fallbacks], outcomes)
        bot = _LLMBot(ctx, LLM_PROVIDER_ID="")
        result = await bot._llm_call("hello")
        self.assertEqual(result, "escaped via 5th fallback")
        self.assertEqual(ctx.calls, ["primary", "fb-1", "fb-2", "fb-3", "fb-4", "fb-5"])
        self.assertEqual(bot._llm_gateway().circuit.failures, 0)


class VisionResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_vision_falls_back_to_multimodal_provider_skipping_text_only(self):
        ctx = _FallbackCtx(
            "vision-primary",
            ["text-only", "vision-backup"],
            ["vision-primary", "text-only", "vision-backup"],
            {
                "vision-primary": ConnectionError("connect failed"),
                "text-only": "should not be called",
                "vision-backup": "看到了画面",
            },
            providers_cfg=[
                {"id": "text-only", "modalities": ["text", "tool_use"]},
                {"id": "vision-backup", "modalities": ["text", "image"]},
            ],
        )
        host = types.SimpleNamespace(
            config={"LLM_CIRCUIT_FAILURE_THRESHOLD": 2, "LLM_CIRCUIT_COOLDOWN_SECONDS": 60},
            settings=Settings({"LLM_CIRCUIT_FAILURE_THRESHOLD": 2, "LLM_CIRCUIT_COOLDOWN_SECONDS": 60}),
            context=ctx,
        )
        vision = Vision(host)
        frame = [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
            {"type": "text", "text": "描述"},
        ]
        result = await vision._astrbot_multimodal_generate("vision-primary", frame)
        self.assertEqual(result, "看到了画面")
        self.assertEqual(ctx.calls, ["vision-primary", "vision-backup"])
        self.assertEqual(vision.circuit.failures, 0)

    async def test_vision_circuit_opens_after_repeated_transient_failures(self):
        ctx = _FallbackCtx(
            "vision-primary",
            [],
            ["vision-primary"],
            {"vision-primary": [ConnectionError("down 1"), ConnectionError("down 2"), "late"]},
        )
        host = types.SimpleNamespace(
            config={"LLM_CIRCUIT_FAILURE_THRESHOLD": 2, "LLM_CIRCUIT_COOLDOWN_SECONDS": 120},
            settings=Settings({"LLM_CIRCUIT_FAILURE_THRESHOLD": 2, "LLM_CIRCUIT_COOLDOWN_SECONDS": 120}),
            context=ctx,
        )
        vision = Vision(host)
        frame = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}, {"type": "text", "text": "看"}]
        self.assertIsNone(await vision._astrbot_multimodal_generate("vision-primary", frame))
        self.assertIsNone(await vision._astrbot_multimodal_generate("vision-primary", frame))
        self.assertEqual(vision.circuit.state(), CircuitState.OPEN)
        self.assertGreater(vision.circuit_open_remaining(), 0)
        # Third call must short-circuit without hitting context.llm_generate again.
        self.assertIsNone(await vision._astrbot_multimodal_generate("vision-primary", frame))
        self.assertEqual(len(ctx.calls), 2)
        self.assertEqual(get_call_diagnostic().get("stage"), "circuit")

    async def test_video_mp4_rejection_is_guarded_without_tripping_circuit(self):
        wrapped = RuntimeError("wrapper")
        wrapped.__cause__ = ValueError("Invalid image file: data URI mime='video/mp4' payload_len=1024")
        self.assertEqual(classify_vision_rejection(wrapped), "unsupported")

        ctx = _FallbackCtx(
            "vision-primary",
            [],
            ["vision-primary"],
            {"vision-primary": [wrapped, wrapped]},
        )
        host = types.SimpleNamespace(
            config={"LLM_CIRCUIT_FAILURE_THRESHOLD": 1, "LLM_CIRCUIT_COOLDOWN_SECONDS": 120},
            settings=Settings({"LLM_CIRCUIT_FAILURE_THRESHOLD": 1, "LLM_CIRCUIT_COOLDOWN_SECONDS": 120}),
            context=ctx,
        )
        vision = Vision(host)
        mp4 = [{"type": "image_url", "image_url": {"url": "data:video/mp4;base64,AAAA"}}, {"type": "text", "text": "看视频"}]
        self.assertIsNone(await vision._astrbot_multimodal_generate("vision-primary", mp4))
        self.assertEqual(len(ctx.calls), 1)
        self.assertEqual(vision.circuit.state(), CircuitState.CLOSED)
        # Second call with same rejected (provider, shape) skips cleanly with zero upload.
        self.assertIsNone(await vision._astrbot_multimodal_generate("vision-primary", mp4))
        self.assertEqual(len(ctx.calls), 1)
        self.assertEqual(get_call_diagnostic().get("rejection"), "unsupported")


class VideoCacheAndSummaryFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_subtitle_summary_failure_downgrades_basis_and_does_not_poison_cache(self):
        class _Probe(VideoParts):
            def __init__(self):
                self.config = {"VIDEO_VISUAL_ANALYSIS_POLICY": "when_text_insufficient"}
                self.files = {}
                self.bili_videos = types.SimpleNamespace(
                    _get_video_oid=AsyncMock(return_value=11),
                    _get_video_tags=AsyncMock(return_value=[]),
                    _get_video_subtitles=AsyncMock(return_value="这是一段完整字幕内容"),
                )
                self.bili_comments = types.SimpleNamespace(_get_hot_comments=AsyncMock(return_value=[]))
                self.models = types.SimpleNamespace(
                    _summary_llm_call=AsyncMock(side_effect=['{"relevant": true}', None]),
                    _llm_call=AsyncMock(return_value=None),
                )
                self.seen_videos = types.SimpleNamespace(record=AsyncMock(return_value=None))
                self.memories = types.SimpleNamespace(records=[])
                self.vision = types.SimpleNamespace(_get_video_vision_client=lambda: None)

            def _load_json(self, path, default=None):
                return self.files.get(path, default if default is not None else {})

            def _save_json(self, path, data):
                self.files[path] = data

        probe = _Probe()
        info = {"bvid": "BV1uwcsekE71", "cid": 22, "title": "舞蹈第1课", "up_name": "肉肉", "desc": "", "tname": "舞蹈"}
        text = await probe.video_watch._analyze_video_with_vision(info)
        self.assertIn("舞蹈第1课", text)
        self.assertEqual(info["analysis_basis"], "summary_failed")
        # Must NOT poison video_memory cache.
        self.assertEqual(probe.memory_docs.video_memory.read({}), {})

    async def test_cached_video_memory_ignores_legacy_poisoned_entries(self):
        class _Probe(VideoParts):
            def __init__(self, cached):
                self.config = {}
                self.files = {}
                self.memories = types.SimpleNamespace(records=[])
                self.memory_docs.video_memory.write(cached)

            def _load_json(self, path, default=None):
                return self.files.get(path, default if default is not None else {})

            def _save_json(self, path, data):
                self.files[path] = data

        poisoned = {
            "BV1POISON001": {
                "bvid": "BV1POISON001", "title": "舞蹈第1课", "owner_name": "肉肉",
                "analysis": "视频《舞蹈第1课》，UP主：肉肉", "summary": "视频《舞蹈第1课》，UP主：肉肉",
                "analysis_basis": "subtitles", "content_analyzed": True, "time": "2026-12-01 15:06",
            },
            "BV1POISON002": {
                "bvid": "BV1POISON002", "title": "祈雨", "owner_name": "UP",
                "analysis": "视频《祈雨》，UP主：UP", "summary": "视频《祈雨》，UP主：UP",
                "analysis_basis": "metadata", "content_analyzed": False, "time": "2026-12-01 15:06",
            },
            "BV1POISON003": {
                "bvid": "BV1POISON003", "title": "总结挂了", "owner_name": "UP",
                "analysis": "视频《总结挂了》，UP主：UP",
                "analysis_basis": "summary_failed", "content_analyzed": False, "time": "2026-12-01 15:06",
            },
        }
        probe = _Probe(poisoned)
        for bv in poisoned:
            self.assertIsNone(probe.video_watch._cached_video_memory(bv), bv)

    async def test_summary_failed_does_not_mark_seen_and_schedules_rewatch(self):
        pool = Memos.in_memory()
        marked = []
        watch_log_rows = []
        memo_tool = types.SimpleNamespace(enabled=lambda: True, _memos=lambda: pool)
        host = types.SimpleNamespace(
            config={},
            settings=Settings({}),
            bili_videos=types.SimpleNamespace(_get_video_oid=AsyncMock(return_value=1), _get_video_info=AsyncMock(return_value={})),
            seen_videos=types.SimpleNamespace(mark=AsyncMock(side_effect=lambda *a, **k: marked.append(a[0])), forget=AsyncMock()),
            memo_tool=memo_tool,
            activity_logs=types.SimpleNamespace(watch=types.SimpleNamespace(append=lambda e: (watch_log_rows.append(e), watch_log_rows)[1])),
            video_watch=types.SimpleNamespace(
                _analyze_video_with_vision=AsyncMock(side_effect=lambda info: (info.__setitem__("analysis_basis", "summary_failed"), "视频《课》，UP主：UP")[1]),
            ),
            video_evaluate=types.SimpleNamespace(
                video_watch=types.SimpleNamespace(video_route=lambda: None),
                comment_watch_request=AsyncMock(return_value=None),
                _evaluate_video=AsyncMock(side_effect=lambda info, _desc: (info.__setitem__("_evaluation_diagnostic", {"stage": "model_request", "reason": "总结失败"}), None)[1]),
            ),
            bili_comments=types.SimpleNamespace(_get_hot_comments=AsyncMock(return_value=[])),
            bili_auth=types.SimpleNamespace(),
            bili_users=types.SimpleNamespace(),
            dynamic_post=types.SimpleNamespace(),
            json_store=types.SimpleNamespace(),
            memory_docs=types.SimpleNamespace(),
            memory_writer=types.SimpleNamespace(),
            outward_actions=types.SimpleNamespace(),
            owner_recommend=types.SimpleNamespace(),
            processed_keys=types.SimpleNamespace(),
            _owner_last_recommended_at=0.0,
            _owner_recommended_bvids=set(),
        )
        watch_round = _WatchRound(
            policy=PROACTIVE_WATCH, watch_log=[], watched_bvids=set(), commented_videos=set(),
            external_memory={}, daily_comment_limit=1, per_video_comment=1, is_manual=False,
            recommend_ledger={}, owner_recommend_count=0,
        )
        ok = await WatchVideo(host)._watch_one_video(watch_round, {"bvid": "BV1SUMMARY01", "title": "课", "up_name": "UP"})
        self.assertFalse(ok)
        self.assertEqual(marked, [])
        self.assertEqual(len(pool.pending()), 1)
        self.assertEqual(pool.pending()[0]["note"], REWATCH_NOTE)
        self.assertEqual(watch_log_rows[0]["analysis_basis"], "summary_failed")
        self.assertFalse(watch_log_rows[0]["content_analyzed"])


class ProactiveBrowseCircuitAbortTests(unittest.IsolatedAsyncioTestCase):
    async def test_proactive_browse_aborts_immediately_when_llm_circuit_open(self):
        bot = ProactiveParts()
        bot.config = {"PROACTIVE_VIDEO_COUNT": 3, "PROACTIVE_DAILY_LIMIT": 10}
        bot.models = types.SimpleNamespace(circuit_open_remaining=lambda _purpose=None: 95.0)
        bot.environment._get_environment_status = lambda: {"features": {"proactive_video_media": True}}
        bot.seen_videos.bvids = AsyncMock(return_value=set())
        bot.proactive_browse._collect_proactive_candidates = AsyncMock(return_value=[
            {"bvid": "BV1OPEN00001", "title": "一", "up_name": "U1", "up_mid": "1"},
            {"bvid": "BV1OPEN00002", "title": "二", "up_name": "U2", "up_mid": "2"},
        ])
        bot.taste._get_taste_tids = lambda: [1]
        bot.watch_video._reserve_proactive_watch = AsyncMock(return_value=types.SimpleNamespace(success=True))
        bot.watch_video._watch_one_video = AsyncMock(return_value=False)
        bot.now_doing = types.SimpleNamespace(report=lambda *_a, **_k: None, finish=lambda *_a: None)
        bot.proactive_browse._post_video_dynamic = AsyncMock()
        bot.owner_recommend._load_owner_recommendation_state = lambda _wl: ({}, 0)
        bot.memory_docs.external_memory.read = lambda default=None: {}
        bot.processed_keys.commented_video.all = lambda: set()
        bot.activity_logs.watch.recent = lambda: []
        bot.activity_logs.proactive.recent = lambda: []

        await bot.proactive_browse._run_proactive_inner(max_watch=3)
        bot.watch_video._reserve_proactive_watch.assert_not_awaited()
        bot.watch_video._watch_one_video.assert_not_awaited()


class FeedbackKindsAndDiagnosticsTests(unittest.TestCase):
    def test_output_protocol_accepts_english_and_chinese_feedback_kinds(self):
        cases = [
            ("建议", "suggestion"),
            ("纠正", "correction"),
            ("批评", "criticism"),
            ("suggestion", "suggestion"),
            ("Correction", "correction"),
            ("CRITICISM", "criticism"),
        ]
        for raw_kind, expected in cases:
            with self.subTest(kind=raw_kind):
                payload = {
                    "decision": "reply", "reply": "收到啦", "score_delta": 0,
                    "impression": "", "user_facts": [],
                    "feedback": {"kind": raw_kind, "about": "语气", "next_time": "自然点"},
                    "tool_request": {"name": "none", "query": ""},
                }
                parsed = parse_reply_envelope(json.dumps(payload, ensure_ascii=False), channel="comment")
                self.assertEqual(parsed["signals"]["feedback_type"], expected)
        bad = {
            "decision": "reply", "reply": "收到", "score_delta": 0,
            "impression": "", "user_facts": [],
            "feedback": {"kind": "praise", "about": "语气", "next_time": "继续"},
            "tool_request": {"name": "none", "query": ""},
        }
        with self.assertRaises(ReplyProtocolError):
            parse_reply_envelope(json.dumps(bad, ensure_ascii=False), channel="comment")

    def test_exception_detail_expands_empty_message_cause(self):
        class ConnectError(Exception):
            pass

        err = ConnectError("")
        err.__cause__ = ConnectionRefusedError("127.0.0.1 refused sk-secret123")
        detail = exception_detail(err, {})
        self.assertIn("ConnectError", detail)
        self.assertIn("ConnectionRefusedError", detail)
        self.assertNotIn("sk-secret123", detail)


class PrivatePollRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_poll_509_during_message_handling_backs_off_and_stops_batch(self):
        now_val = [5000.0]

        class _Bot(PrivateParts):
            def __init__(self, state_file):
                self.config = {
                    "DEDE_USER_ID": "999",
                    "ENABLE_PRIVATE_MESSAGES": True,
                    "PRIVATE_MESSAGE_POLL_INTERVAL": 60,
                    "PRIVATE_MESSAGE_IDLE_POLL_INTERVAL": 180,
                    "PRIVATE_MESSAGE_ACTIVE_WINDOW": 600,
                }
                self.files = {}
                self.private_inbox = PrivateInbox(HostFile(self, state_file))
                self.handled = []

            def _load_json(self, path, default=None):
                return self.files.get(path, [] if default is None else default)

            def _save_json(self, path, data):
                self.files[path] = data

        with tempfile.TemporaryDirectory() as folder:
            bot = _Bot(str(Path(folder) / "priv.json"))
            msgs = [
                {"msg_key": "m1", "msg_seqno": 1, "sender_uid": "101", "timestamp": int(time.time()), "content": "hi1"},
                {"msg_key": "m2", "msg_seqno": 2, "sender_uid": "102", "timestamp": int(time.time()), "content": "hi2"},
            ]
            bot.private_poll._poll_private_inbox = AsyncMock(return_value=msgs)

            async def handle(msg, _domains):
                bot.handled.append(msg["msg_key"])
                raise RuntimeError("发私信失败 code=-509 请求过于频繁")

            bot.private_reply = types.SimpleNamespace(
                _handle_private_message=handle,
                _private_runtime_event=lambda m: types.SimpleNamespace(priority=1, occurred_at=m["timestamp"], key=m["msg_key"]),
            )
            with patch("core.infra.bili.http.time.monotonic", lambda: now_val[0]), \
                    patch.object(private_poll_module.time, "monotonic", lambda: now_val[0]), \
                    patch.object(private_poll_module.random, "uniform", return_value=0.0):
                await bot.private_poll._poll_private_messages()
            # Must stop after m1 triggers -509 and back off >= 600s without touching m2.
            self.assertEqual(bot.handled, ["m1"])
            self.assertGreaterEqual(bot.private_poll._private_message_backoff_seconds, 600)
            self.assertGreaterEqual(bot.private_poll._private_message_next_poll_at, now_val[0] + 600)
            self.assertEqual(bot.bili_http.rate_limit_seq, 1)


if __name__ == "__main__":
    unittest.main()
