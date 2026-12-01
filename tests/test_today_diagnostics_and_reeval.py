"""Regression tests for Today page failure diagnostics and re-evaluation:
- Today API exposes sanitized Chinese diagnostic summary for failed normal videos
- ActivityLog.replace_latest updates failed entries in-place (both JSON and SQLite)
- POST /today/video/reevaluate clears poisoned state and re-evaluates single or day failed videos
- Today WebUI renders failure diagnostics and one-click re-evaluate controls
"""
from __future__ import annotations

import json
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

from activity_parts import ListLog
from test_webui_interest import _install_astrbot_stub

_install_astrbot_stub()

from core.features.watch_on_request import WatchOnRequest
from core.settings import Settings
from core.storage.activity_log import ActivityLogs
from core.web import today

TODAY = datetime.now().strftime("%Y-%m-%d")
ROOT = Path(__file__).resolve().parents[1]


def _ask(date=""):
    today.request = types.SimpleNamespace(query={"date": date} if date else {})


def _post(body):
    async def _json(default=None):
        return body

    today.request = types.SimpleNamespace(query={}, json=_json)


class TodayVideoDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_today_video_exposes_diagnostic_summary_and_can_reevaluate(self):
        failed_row = {
            "time": f"{TODAY} 15:06",
            "bvid": "BV1uwcsekE71",
            "title": "舞蹈第1课",
            "up_name": "肉肉",
            "score": 0,
            "mood": "未知",
            "comment": "评价失败",
            "evaluation_status": "failed",
            "analysis_basis": "summary_failed",
            "content_analyzed": False,
            "diagnostic": {
                "stage": "model_request",
                "reason": "模型服务连续失败后正在冷却，约 19 秒后自动探测",
                "analysis_basis": "summary_failed",
                "elapsed_seconds": 0.15,
                "model_call": {"provider": "default-chat", "stage": "circuit"},
                "media_errors": [
                    {"stage": "frame_model", "reason": "ConnectError: ConnectionRefusedError"},
                    {"stage": "summary", "reason": "模型服务连续失败后正在冷却"},
                ],
                "missing_fields": [],
            },
        }
        ok_row = {
            "time": f"{TODAY} 22:50",
            "bvid": "BV1Ufs261EDK",
            "title": "好片",
            "up_name": "UP",
            "score": 8.2,
            "mood": "开心",
            "review": "节奏好舒服",
            "evaluation_status": "succeeded",
            "analysis_basis": "subtitles",
            "content_analyzed": True,
        }
        activity_logs = types.SimpleNamespace(
            watch=ListLog([failed_row, ok_row]),
            reply=ListLog([]),
            proactive=ListLog([]),
            dynamic=ListLog([]),
            bangumi=ListLog([]),
        )
        plugin = types.SimpleNamespace(app=types.SimpleNamespace(layered_runtime=None, activity_logs=activity_logs))
        _ask(TODAY)
        resp = await today.handle_get_today(plugin)
        self.assertEqual(resp["status"], "ok")
        videos = resp["data"]["videos"]
        self.assertEqual(len(videos), 2)

        bad = videos[0]
        self.assertTrue(bad["failed"])
        self.assertTrue(bad["can_reevaluate"])
        self.assertEqual(bad["fail_stage"], "模型请求失败")
        self.assertIn("冷却", bad["fail_reason"])
        self.assertEqual(bad["diagnostic"]["model"], "default-chat")
        self.assertEqual(bad["diagnostic"]["media_errors"][0]["stage_label"], "截帧识别")
        self.assertEqual(bad["diagnostic"]["media_errors"][1]["stage_label"], "内容总结")

        good = videos[1]
        self.assertFalse(good["failed"])
        self.assertFalse(good["can_reevaluate"])
        self.assertEqual(good["fail_stage"], "")
        self.assertIsNone(good["diagnostic"])


class ActivityLogReplaceLatestTests(unittest.TestCase):
    def test_replace_latest_works_in_json_and_sqlite_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = ActivityLogs(tmp)
            logs.watch.append({"time": f"{TODAY} 15:01", "bvid": "BV1REPLACE01", "evaluation_status": "failed", "score": 0})
            ok = logs.watch.replace_latest(
                lambda row: row.get("bvid") == "BV1REPLACE01" and row.get("evaluation_status") == "failed",
                {"time": f"{TODAY} 15:01", "bvid": "BV1REPLACE01", "evaluation_status": "succeeded", "score": 7.5},
                day=TODAY,
            )
            self.assertTrue(ok)
            rows = logs.watch.on_day(TODAY)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["score"], 7.5)

            # Connect SQLite and verify in-place replacement there as well.
            db_path = str(Path(tmp) / "bilibot.sqlite3")
            logs.connect(db_path)
            try:
                logs.watch.append({"time": f"{TODAY} 15:06", "bvid": "BV1REPLACE02", "evaluation_status": "failed", "score": 0})
                ok2 = logs.watch.replace_latest(
                    lambda row: row.get("bvid") == "BV1REPLACE02" and row.get("evaluation_status") == "failed",
                    {"time": f"{TODAY} 15:06", "bvid": "BV1REPLACE02", "evaluation_status": "succeeded", "score": 8.4},
                    day=TODAY,
                )
                self.assertTrue(ok2)
                day_rows = logs.watch.on_day(TODAY)
                by_bv = {r["bvid"]: r for r in day_rows}
                self.assertEqual(len(day_rows), 2)
                self.assertEqual(by_bv["BV1REPLACE02"]["evaluation_status"], "succeeded")
                self.assertEqual(by_bv["BV1REPLACE02"]["score"], 8.4)
            finally:
                logs.close()


class ReevaluateFlowAndEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_reevaluate_clears_poisoned_cache_and_updates_watch_log_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            logs = ActivityLogs(tmp)
            logs.watch.append({
                "time": f"{TODAY} 15:06", "bvid": "BV1uwcsekE71", "title": "舞蹈第1课",
                "up_name": "肉肉", "score": 0, "mood": "未知", "comment": "评价失败",
                "evaluation_status": "failed", "analysis_basis": "subtitles",
                "diagnostic": {"stage": "model_request", "reason": "冷却中"},
            })
            mem_store = {
                "BV1uwcsekE71": {
                    "bvid": "BV1uwcsekE71", "title": "舞蹈第1课", "owner_name": "肉肉",
                    "analysis": "视频《舞蹈第1课》，UP主：肉肉", "analysis_basis": "subtitles",
                    "content_analyzed": True,
                }
            }
            forgotten = []
            marked = []
            saved_mem = []

            async def analyze(info):
                info["analysis_basis"] = "subtitles"
                return "完整的舞蹈教学分析：先讲律动再拆动作。"

            host = types.SimpleNamespace(
                activity_logs=logs,
                memory_docs=types.SimpleNamespace(
                    video_memory=types.SimpleNamespace(
                        read=lambda default=None: dict(mem_store),
                        write=lambda data: (mem_store.clear(), mem_store.update(data)),
                    ),
                ),
                bili_videos=types.SimpleNamespace(
                    _get_video_oid=AsyncMock(return_value=123),
                    _get_video_info=AsyncMock(return_value={
                        "bvid": "BV1uwcsekE71", "title": "舞蹈第1课", "owner_name": "肉肉",
                        "owner_mid": "42", "tname": "舞蹈", "desc": "教学", "duration": 300, "pic": "", "cid": 9,
                    }),
                ),
                json_store=types.SimpleNamespace(),
                seen_videos=types.SimpleNamespace(
                    forget=AsyncMock(side_effect=lambda bvids: forgotten.extend(bvids)),
                    mark=AsyncMock(side_effect=lambda bvid, *_a, **_k: marked.append(bvid)),
                ),
                settings=Settings({"ENABLE_VIDEO_LONG_TERM_MEMORY": True}),
                video_watch=types.SimpleNamespace(
                    _cached_video_memory=lambda _bv: None,  # poisoned cache rejected by PR-01
                    _clip_media_text=lambda text, limit: str(text or "")[:limit],
                    _analyze_video_with_vision=AsyncMock(side_effect=analyze),
                ),
                video_evaluate=types.SimpleNamespace(
                    _evaluate_video=AsyncMock(return_value={
                        "score": 8.5, "mood": "专注", "review": "拆解动作很清楚，新手跟着练不会懵。",
                        "impression": "干货舞蹈课", "partition": "舞蹈",
                        "preference_signals": [], "search_keywords": [],
                    }),
                ),
                memory_writer=types.SimpleNamespace(
                    _save_self_memory_record=AsyncMock(side_effect=lambda *a, **k: saved_mem.append(a[0])),
                ),
            )
            worker = WatchOnRequest(host)
            res = await worker.reevaluate_failed_video("BV1uwcsekE71", day=TODAY)
            self.assertTrue(res["ok"])
            self.assertFalse(res["reused_cache"])
            self.assertEqual(res["score"], 8.5)
            self.assertIn("BV1uwcsekE71", forgotten)
            self.assertIn("BV1uwcsekE71", marked)
            self.assertEqual(saved_mem, ["webui_reeval:BV1uwcsekE71"])
            day_rows = logs.watch.on_day(TODAY)
            self.assertEqual(len(day_rows), 1)
            self.assertEqual(day_rows[0]["evaluation_status"], "succeeded")
            self.assertEqual(day_rows[0]["score"], 8.5)
            self.assertNotIn("diagnostic", day_rows[0])

    async def test_endpoint_single_batch_validation_and_409_guard(self):
        calls = []

        async def fake_reeval(bvid, *, day="", force_rewatch=False):
            calls.append((bvid, day, force_rewatch))
            return {
                "ok": True, "bvid": bvid, "reused_cache": False, "score": 7.6,
                "entry": {"time": f"{day} 15:01", "bvid": bvid, "title": "片", "score": 7.6, "mood": "开心", "evaluation_status": "succeeded"},
            }

        watch = ListLog([
            {"time": f"{TODAY} 15:01", "bvid": "BV1BATCH0001", "evaluation_status": "failed"},
            {"time": f"{TODAY} 15:06", "bvid": "BV1BATCH0002", "evaluation_status": "failed"},
            {"time": f"{TODAY} 22:50", "bvid": "BV1OK0000001", "evaluation_status": "succeeded", "score": 8},
        ])
        app = types.SimpleNamespace(
            activity_logs=types.SimpleNamespace(watch=watch),
            reevaluating_bvids=set(),
            reevaluate_today_video=fake_reeval,
        )
        plugin = types.SimpleNamespace(app=app)

        # Bad BV rejected
        _post({"bvid": "not-a-bv"})
        bad = await today.handle_reevaluate_video(plugin)
        self.assertEqual(bad["status"], "error")

        # Concurrent 409 guard
        app.reevaluating_bvids.add("BV1BATCH0001")
        _post({"bvid": "BV1BATCH0001", "date": TODAY})
        busy = await today.handle_reevaluate_video(plugin)
        self.assertEqual(busy["status"], "error")
        app.reevaluating_bvids.clear()

        # Single reeval
        _post({"bvid": "BV1BATCH0001", "date": TODAY, "force_rewatch": True})
        one = await today.handle_reevaluate_video(plugin)
        self.assertEqual(one["status"], "ok")
        self.assertTrue(one["data"]["ok"])
        self.assertEqual(calls[-1], ("BV1BATCH0001", TODAY, True))

        # Batch day reeval
        _post({"scope": "day", "date": TODAY})
        batch = await today.handle_reevaluate_video(plugin)
        self.assertEqual(batch["status"], "ok")
        self.assertEqual(batch["data"]["total"], 2)
        self.assertEqual(batch["data"]["succeeded"], 2)

    def test_today_diagnostic_summary_redacts_secrets_and_proxy_urls(self):
        cfg = {
            "PROXY_URL": "http://proxyuser:proxypass@127.0.0.1:7890",
            "SUMMARY_API_KEY": "sk-very-secret-key-9999",
        }
        leaky_row = {
            "time": f"{TODAY} 16:00",
            "bvid": "BV1LEAK000001",
            "title": "异常视频",
            "evaluation_status": "failed",
            "diagnostic": {
                "stage": "model_request",
                "reason": "ConnectError via http://proxyuser:proxypass@127.0.0.1:7890 Authorization: Bearer sk-very-secret-key-9999",
                "model_call": {"provider": "relay-sk-very-secret-key-9999", "stage": "request"},
                "media_errors": [
                    {"stage": "frame_model", "reason": "failed with Bearer tok_secret_abc and sk-rawtoken123456789012"},
                ],
            },
        }
        view = today._video(leaky_row, config=cfg)
        dumped = json.dumps(view, ensure_ascii=False)
        for secret in ("proxypass", "proxyuser", "sk-very-secret-key-9999", "tok_secret_abc", "sk-rawtoken123456789012"):
            self.assertNotIn(secret, dumped, f"Secret leaked in Today diagnostic summary: {secret}")

    def test_frontend_today_ui_contains_diagnostics_and_reeval_controls(self):
        app_js = (ROOT / "pages" / "bilibot" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "pages" / "bilibot" / "styles.css").read_text(encoding="utf-8")
        for token in ("today/video/reevaluate", "重新评价", "查看诊断详情", "重评失败视频", "renderTodayVideoDiagnostic"):
            self.assertIn(token, app_js, token)
        for cls in (".tl-reeval", ".tl-fail-box", ".tl-diag"):
            self.assertIn(cls, css, cls)


if __name__ == "__main__":
    unittest.main()
