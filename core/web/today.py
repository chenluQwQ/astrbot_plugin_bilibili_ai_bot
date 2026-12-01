"""「今天」页：某一天看过的视频、发过的评论、发的动态、看的番剧，和动态池子；写操作只有删自己的评论、作废不该再发的动态想法。

动态池子（``domain/dynamic_ideas.py``）：那天进池或状态变了的想法，看今天时再带上所有还在等的；
看今天时先把设置改过以后不该再发的作废（``DynamicPost.tidy_ideas``）。

都从活动日志按日期查（数据库里留 30 天）。评论另外查运行库的动作表：
QQ 工具发的评论只记在那里，发出去不知道成没成的也只在那里。
能删的评论是发的时候记下了 rpid 的（``own_comments`` 表）；更早的没记，删不了。"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from astrbot.api import logger
from astrbot.api.web import request
from ..app import app_of
from ..runtime import ActionRequest, EventPriority
from ..video_diagnostics import safe_detail
from ._common import _failure, _response

# 动作表里算「发评论」的几种：回复别人、看片时评论、QQ 工具评论
COMMENT_ACTION_KINDS = ("comment_reply", "proactive_comment", "tool_comment")

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_BVID = re.compile(r"BV[0-9A-Za-z]{10}")
_FAIL_STAGE_LABELS = {
    "content": "内容不足",
    "model_request": "模型请求失败",
    "evaluation_schema": "评价格式校验失败",
    "evaluation_exception": "评价异常",
}
_MEDIA_STAGE_LABELS = {
    "vision_config": "视觉配置",
    "download": "视频下载",
    "slice": "视频切片",
    "video_model": "视频直读",
    "frames": "视频截帧",
    "frame_model": "截帧识别",
    "vision": "画面分析",
    "subtitles": "字幕获取",
    "summary": "内容总结",
    "audio": "音轨检测",
    "analysis": "内容分析",
    "media": "媒体处理",
}
_REEVAL_BATCH_LIMIT = 10


def _clock(stamp: str) -> str:
    return str(stamp or "")[11:16]


def _app_config(app: Any) -> Any:
    try:
        return app.config
    except AttributeError:
        return None


def _video_diagnostic_summary(item: dict[str, Any], config: Any = None) -> dict[str, Any]:
    raw = item.get("diagnostic")
    detail = raw if isinstance(raw, dict) else {}
    stage = str(detail.get("stage") or "").strip()
    stage_label = _FAIL_STAGE_LABELS.get(stage, "评价失败" if not stage else stage)
    reason = safe_detail(detail.get("reason"), config, limit=240)
    media_errors_raw = detail.get("media_errors")
    media_errors: list[dict[str, str]] = []
    if isinstance(media_errors_raw, list):
        for err in media_errors_raw[-4:]:
            if not isinstance(err, dict):
                continue
            err_stage = str(err.get("stage") or "").strip()
            err_reason = safe_detail(err.get("reason"), config, limit=220)
            if not err_stage and not err_reason:
                continue
            media_errors.append({
                "stage": err_stage,
                "stage_label": _MEDIA_STAGE_LABELS.get(err_stage, err_stage),
                "reason": err_reason,
            })
    model_call = detail.get("model_call") if isinstance(detail.get("model_call"), dict) else {}
    model_name = safe_detail(model_call.get("provider") or model_call.get("model"), config, limit=100)
    call_stage = str(model_call.get("stage") or "").strip()
    missing_fields = [
        str(field) for field in (detail.get("missing_fields") or [])
        if str(field or "").strip()
    ][:12]
    elapsed = detail.get("elapsed_seconds")
    elapsed_seconds = float(elapsed) if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) else None
    analysis_basis = str(detail.get("analysis_basis") or item.get("analysis_basis") or "").strip()

    if not reason:
        if media_errors:
            reason = media_errors[-1]["reason"]
        else:
            reason = "旧记录未保存具体失败原因，可点击「重新评价」重试"

    compact = {
        "stage": stage,
        "stage_label": stage_label,
        "reason": reason[:240],
        "analysis_basis": analysis_basis,
        "model": model_name[:100],
        "model_stage": call_stage,
        "elapsed_seconds": elapsed_seconds,
        "media_errors": media_errors,
        "missing_fields": missing_fields,
    }
    return {
        "fail_stage": stage_label,
        "fail_reason": compact["reason"],
        "diagnostic": compact,
    }


def _video(item: dict[str, Any], config: Any = None) -> dict[str, Any]:
    failed = item.get("evaluation_status") == "failed"
    bvid = str(item.get("bvid") or "")
    diag = _video_diagnostic_summary(item, config=config) if failed else None
    return {
        "time": _clock(item.get("time")),
        "bvid": bvid,
        "title": str(item.get("title") or ""),
        "up_name": str(item.get("up_name") or ""),
        "score": None if failed else item.get("score"),
        "score_reason": str(item.get("score_reason") or ""),
        "mood": "" if failed else str(item.get("mood") or ""),
        "review": str(item.get("review") or ""),
        "actions": [str(action) for action in item.get("actions") or []],
        "tname": str(item.get("tname") or ""),
        "analysis_basis": str(item.get("analysis_basis") or ""),
        "content_analyzed": bool(item.get("content_analyzed")) if "content_analyzed" in item else (not failed),
        "failed": failed,
        "fail_stage": diag["fail_stage"] if diag else "",
        "fail_reason": diag["fail_reason"] if diag else "",
        "diagnostic": diag["diagnostic"] if diag else None,
        "can_reevaluate": bool(failed and _BVID.fullmatch(bvid)),
    }


def _reply(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "time": _clock(item.get("time")),
        "kind": "reply",
        "text": str(item.get("reply") or ""),
        "to_user": str(item.get("username") or ""),
        "to_text": str(item.get("content") or ""),
        "bvid": str(item.get("bvid") or ""),
        "title": str(item.get("video_title") or ""),
        "result": "sent",
        "rpid": str(item.get("own_rpid") or ""),
    }


def _video_comment(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "time": _clock(item.get("time")),
        "kind": "bangumi" if item.get("type") == "bangumi" else "video",
        "text": str(item.get("comment") or ""),
        "to_user": "",
        "to_text": "",
        "bvid": str(item.get("bvid") or ""),
        "title": str(item.get("title") or ""),
        "result": "sent",
        "rpid": str(item.get("own_rpid") or ""),
    }


def _action_comment(row: dict[str, Any]) -> dict[str, Any]:
    try:
        meta = json.loads(row.get("digest") or "{}")
    except (TypeError, ValueError):
        meta = {}  # 存的时候截到 500 字，太长的会截坏
    meta = meta if isinstance(meta, dict) else {}
    kind = {"comment_reply": "reply", "tool_comment": "tool"}.get(str(row.get("kind")), "video")
    target = str(row.get("target_id") or "")
    return {
        "time": datetime.fromtimestamp(float(row.get("created_at") or 0)).strftime("%H:%M"),
        "kind": kind,
        "text": str(meta.get("text") or ""),
        "to_user": "",
        "to_text": "",
        "bvid": target if target.startswith("BV") else "",
        "title": str(meta.get("title") or ""),
        "result": "unknown" if row.get("state") == "unknown" else "sent",
        "rpid": "",
        "action_key": str(row.get("key") or ""),
    }


async def _comments(plugin: Any, day: str, replies: list, proactive: list) -> list[dict[str, Any]]:
    comments = [_reply(item) for item in replies if item.get("channel") not in {"private", "live"}]
    comments += [_video_comment(item) for item in proactive]
    layered = app_of(plugin).layered_runtime
    if layered is not None and layered.is_open:
        start = datetime.strptime(day, "%Y-%m-%d")
        try:
            rows = await layered.actions_between(
                COMMENT_ACTION_KINDS, start.timestamp(), (start + timedelta(days=1)).timestamp()
            )
        except Exception as exc:
            logger.warning(f"[BiliBot WebUI] 读评论动作失败: {exc}")
            rows = []
        # 发成了的回复和看片评论日志里已经有了；QQ 工具的只在动作表里
        comments += [
            _action_comment(row) for row in rows
            if row.get("state") == "unknown" or (row.get("kind") == "tool_comment" and row.get("state") == "succeeded")
        ]
        await _mark_deletable(layered, comments)
    for item in comments:
        item.pop("action_key", None)
        item.setdefault("deletable", False)
        item.setdefault("delete_state", "")
    comments.sort(key=lambda item: item["time"])
    return comments


async def _mark_deletable(layered: Any, comments: list[dict[str, Any]]) -> None:
    """对上 ``own_comments``：有行的才能删；``delete_state`` 是上次删的结果，删成了是 ``succeeded``。"""
    try:
        own = await layered.own_comments(
            rpids=[item["rpid"] for item in comments],
            action_keys=[item.get("action_key", "") for item in comments],
        )
    except Exception as exc:
        logger.warning(f"[BiliBot WebUI] 读自己的评论失败: {exc}")
        return
    by_key = {row["action_key"]: row for row in own.values() if row.get("action_key")}
    for item in comments:
        row = own.get(item["rpid"]) or by_key.get(item.get("action_key", ""))
        if row is None:
            continue
        item["rpid"] = str(row["rpid"])
        item["deletable"] = True
        item["delete_state"] = "succeeded" if row.get("deleted_at") else str(row.get("delete_state") or "")


def _dynamic(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "time": _clock(item.get("time")),
        "text": str(item.get("text") or ""),
        "has_image": bool(item.get("has_image")),
        "kind": "comment_sync" if item.get("comment_sync") else "repost" if item.get("repost") else str(item.get("kind") or ""),
        "bvid": str(item.get("bvid") or ""),
        "title": str(item.get("video_title") or ""),
        "link": str(item.get("link") or ""),
    }


IDEA_SOURCES = {
    "proactive": "看视频", "special_follow": "特别关注", "bangumi": "追番",
    "feed": "站外订阅", "search": "站外搜索", "dynamic_watch": "关注动态",
}


def _stamp(value: Any, day: str) -> str:
    """同一天只写时分，别的日子带上月日。"""
    try:
        moment = datetime.fromtimestamp(float(value))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return moment.strftime("%H:%M") if moment.strftime("%Y-%m-%d") == day else moment.strftime("%m-%d %H:%M")


def _idea(item: dict[str, Any], day: str) -> dict[str, Any]:
    key = str(item.get("key") or "")
    return {
        "id": item.get("id"),
        "kind": str(item.get("kind") or ""),
        "source": IDEA_SOURCES.get(str(item.get("source") or ""), str(item.get("source") or "")),
        "title": str(item.get("title") or ""),
        "up_name": str(item.get("up_name") or ""),
        "angle": str(item.get("angle") or ""),
        "bvid": key if key.startswith("BV") else "",
        "link": str(item.get("link") or ""),
        "state": str(item.get("state") or ""),
        "reason": str(item.get("reason") or ""),
        "created": _stamp(item.get("created_at"), day),
        "changed": "" if item.get("state") == "pending" else _stamp(item.get("state_at"), day),
    }


def _ideas(plugin: Any, day: str, is_today: bool) -> list[dict[str, Any]]:
    post = getattr(app_of(plugin), "dynamic_post", None)
    if post is None:
        return []
    if is_today:
        try:
            post.tidy_ideas()
        except Exception as exc:
            logger.warning(f"[BiliBot WebUI] 清理动态池子出错（照常列出）: {exc}")
    try:
        start = datetime.strptime(day, "%Y-%m-%d").timestamp()
        rows = post.idea_pool().touched(start, start + 86400, with_pending=is_today)
    except Exception as exc:
        logger.warning(f"[BiliBot WebUI] 读动态池子出错（不影响别的）: {exc}")
        return []
    return [_idea(item, day) for item in rows]


def _bangumi(item: dict[str, Any]) -> dict[str, Any]:
    failed = item.get("evaluation_status") == "failed"
    return {
        "time": _clock(item.get("time")),
        "title": str(item.get("title") or ""),
        "season_id": str(item.get("season_id") or ""),
        "ep_index": str(item.get("ep_index") or ""),
        "ep_title": str(item.get("ep_title") or ""),
        "score": None if failed else item.get("score"),
        "mood": "" if failed else str(item.get("mood") or ""),
        "review": str(item.get("review") or ""),
        "comment": "" if failed else str(item.get("comment") or ""),
        # 旧记录没有这个字段，是 None：不知道发没发，页面就不标
        "comment_posted": None if failed else item.get("comment_posted"),
        "failed": failed,
        "fail_reason": str(item.get("fail_reason") or "") if failed else "",
    }


async def handle_get_today(plugin: Any):
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        day = str(request.query.get("date", "") or "").strip() or today
        if not _DATE.fullmatch(day):
            return _failure("日期格式应为 YYYY-MM-DD")
        app = app_of(plugin)
        cfg = _app_config(app)
        logs = app.activity_logs
        shown = (logs.watch, logs.reply, logs.proactive, logs.dynamic, logs.bangumi)
        return _response({
            "date": day,
            "today": today,
            "days": sorted(set().union(*(log.days() for log in shown)) | {today}, reverse=True),
            "videos": [_video(item, config=cfg) for item in logs.watch.on_day(day)],
            "comments": await _comments(plugin, day, logs.reply.on_day(day), logs.proactive.on_day(day)),
            "dynamics": [_dynamic(item) for item in logs.dynamic.on_day(day)],
            "bangumi": [_bangumi(item) for item in logs.bangumi.on_day(day)],
            "ideas": _ideas(plugin, day, day == today),
        })
    except Exception as exc:
        logger.exception(f"[BiliBot WebUI] today failed: {exc}")
        return _failure(str(exc), 500)


async def handle_delete_comment(plugin: Any):
    """删一条自己发的评论。走统一行为调度（算进全局每分钟、每天的次数）；
    结果未知不重试，页面让人去B站看。删成了只在 ``own_comments`` 标已删除。"""
    try:
        body = await request.json(default={})
        rpid = str((body or {}).get("rpid") or "").strip()
        if not rpid.isdigit():
            return _failure("rpid 无效")
        app = app_of(plugin)
        layered = app.layered_runtime
        if layered is None or not layered.is_open:
            return _failure("运行库没打开，删不了", 503)
        row = (await layered.own_comments(rpids=[rpid])).get(rpid)
        if row is None:
            return _failure("没找到这条评论的记录（更早发的没记编号，删不了）", 404)
        if row.get("deleted_at"):
            return _response({"rpid": rpid, "delete_state": "succeeded"}, "已经删过了")
        reason = {"text": ""}

        async def delete():
            ok, reason["text"] = await app.delete_comment(int(row["oid"]), int(row["type"]), int(rpid))
            return ok

        outcome = await app.event_runtime.execute(
            ActionRequest(
                key=f"comment_delete:{rpid}",
                kind="comment_delete",
                event_key=f"bilibili:webui:comment_delete:{rpid}",
                target_id=rpid,
                priority=EventPriority.DIRECT_MENTION,
                metadata={"webui": True, "oid": str(row["oid"]), "type": int(row["type"])},
            ),
            delete,
        )
        if outcome.success:
            await layered.mark_own_comment_deleted(rpid, "succeeded")
            return _response({"rpid": rpid, "delete_state": "succeeded"},
                             "B站说已经删过了" if reason["text"] == "already" else "已删除")
        if outcome.state == "unknown":
            await layered.mark_own_comment_deleted(rpid, "unknown")
            return _response({"rpid": rpid, "delete_state": "unknown"}, "结果未知，请到 B站确认")
        if outcome.state in {"queued", "running"}:
            return _response({"rpid": rpid, "delete_state": ""}, "已经在删了，等一下再刷新")
        if str(outcome.reason).startswith("budget_exhausted:"):
            return _failure("今天对外动作的次数用完了，没有删", 429)
        await layered.mark_own_comment_deleted(rpid, "failed")
        why = {"cookie": "Cookie 失效了", "risk": "被B站限制了（可能是风控）", "error": "请求出错"}.get(
            reason["text"], reason["text"] or str(outcome.reason))
        return _failure(f"删除失败：{why}", 502)
    except Exception as exc:
        logger.exception(f"[BiliBot WebUI] delete comment failed: {exc}")
        return _failure(str(exc), 500)


async def handle_reevaluate_video(plugin: Any):
    """清理失败缓存并重新评价单个失败视频，或批量重评某天全部失败视频。"""
    try:
        body = await request.json(default={})
        payload = body if isinstance(body, dict) else {}
        scope = str(payload.get("scope") or "single").strip().lower()
        today = datetime.now().strftime("%Y-%m-%d")
        day = str(payload.get("date") or "").strip() or today
        if not _DATE.fullmatch(day):
            return _failure("日期格式应为 YYYY-MM-DD")
        force_rewatch = bool(payload.get("force_rewatch"))
        app = app_of(plugin)
        cfg = _app_config(app)
        running = app.reevaluating_bvids

        if scope == "day":
            failed_rows = [
                item for item in app.activity_logs.watch.on_day(day)
                if isinstance(item, dict) and item.get("evaluation_status") == "failed"
            ]
            seen: set[str] = set()
            targets: list[str] = []
            for item in failed_rows:
                bv = str(item.get("bvid") or "").strip()
                if _BVID.fullmatch(bv) and bv not in seen:
                    seen.add(bv)
                    targets.append(bv)
            if not targets:
                return _response({"scope": "day", "date": day, "total": 0, "succeeded": 0, "failed": 0, "skipped": 0, "items": []}, "这天没有需要重评的失败视频")
            targets = targets[:_REEVAL_BATCH_LIMIT]
            items = []
            succeeded = 0
            failed_count = 0
            skipped = 0
            for bv in targets:
                if bv in running:
                    skipped += 1
                    items.append({"bvid": bv, "ok": False, "skipped": True, "message": "正在重评中"})
                    continue
                running.add(bv)
                try:
                    res = await app.reevaluate_today_video(bv, day=day, force_rewatch=force_rewatch)
                finally:
                    running.discard(bv)
                entry = res.get("entry")
                items.append({
                    "bvid": bv,
                    "ok": bool(res.get("ok")),
                    "reused_cache": bool(res.get("reused_cache")),
                    "message": str(res.get("message") or ""),
                    "video": _video(entry, config=cfg) if isinstance(entry, dict) else None,
                })
                if res.get("ok"):
                    succeeded += 1
                else:
                    failed_count += 1
            summary_msg = f"批量重评完成：成功 {succeeded} 个，失败 {failed_count} 个" + (f"，跳过 {skipped} 个" if skipped else "")
            return _response({
                "scope": "day",
                "date": day,
                "total": len(targets),
                "succeeded": succeeded,
                "failed": failed_count,
                "skipped": skipped,
                "items": items,
            }, summary_msg)

        bvid = str(payload.get("bvid") or "").strip()
        if not _BVID.fullmatch(bvid):
            return _failure("BV 号无效")
        if bvid in running:
            return _failure("这个视频正在重新评价中，请稍候", 409)
        running.add(bvid)
        try:
            res = await app.reevaluate_today_video(bvid, day=day, force_rewatch=force_rewatch)
        finally:
            running.discard(bvid)
        entry = res.get("entry")
        video_view = _video(entry, config=cfg) if isinstance(entry, dict) else None
        if res.get("ok"):
            return _response({
                "scope": "single",
                "bvid": bvid,
                "date": day,
                "ok": True,
                "reused_cache": bool(res.get("reused_cache")),
                "video": video_view,
            }, f"重新评价完成（{res.get('score')}/10）")
        return _response({
            "scope": "single",
            "bvid": bvid,
            "date": day,
            "ok": False,
            "reused_cache": bool(res.get("reused_cache")),
            "message": str(res.get("message") or "重新评价仍未成功"),
            "video": video_view,
        }, str(res.get("message") or "重新评价仍未成功"))
    except Exception as exc:
        logger.exception(f"[BiliBot WebUI] reevaluate video failed: {exc}")
        return _failure(str(exc), 500)
