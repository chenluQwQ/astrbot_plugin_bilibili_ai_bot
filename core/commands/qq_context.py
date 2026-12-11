"""QQ 对话调模型前：顺手看要不要主动看片，把最近的群分享和（主人才有的）B站侧上下文塞进请求。"""
from __future__ import annotations

from astrbot.api import logger
from ..chat_text import clip
from ..security.redact import strip_injected_markup


async def inject_bili_memory(app, event, req):
    try:
        await app.maybe_trigger_proactive_from_llm(event, req)
        msg = event.message_str or ""
        if not msg or msg.startswith("/"):
            return
        if app.inject_recent_group_share(event, req):
            logger.debug("[BiliBot] recent group share context injected before user message")
        _inject_owner_feedback_hint(app, event, req)
        qq_id = str(event.get_sender_id())
        bindings = app.qq_bindings()
        if qq_id not in bindings:
            return
        bili_uid = str(bindings[qq_id])
        try:
            sender_is_admin = bool(event.is_admin())
        except Exception:
            sender_is_admin = False
        # Current activity is a short-lived fact and is separate from history
        # sharing. It is available only to the QQ identity bound to OWNER_MID.
        owner_mid = str(app.settings.get("OWNER_MID") or "").strip()
        if not owner_mid or bili_uid != owner_mid:
            return
        # 主人上下文（活动状态与跨端记忆）只允许管理员会话接收，
        # 防止旧绑定文件或伪造绑定让普通用户读到主人侧信息。
        if not sender_is_admin:
            return
        if app.settings.get("ENABLE_CROSS_PLATFORM_ACTIVITY_STATUS"):
            activity = app.cross_platform_activity_context()
            if activity:
                app.inject_context_block(req, activity)
        # Historical memory remains opt-in and separately isolated.
        # 旧开关 ENABLE_SAFE_CROSS_PLATFORM_MEMORY 只在网页上改模式时同步，直接改配置文件的人会被它挡住，不再看它。
        if app.settings.get("MEMORY_ISOLATION_MODE") != "safe_share":
            return

        from ..security.redact import contains_credentials, redact_outbound
        blocked_prefixes = [str(value).strip().lower() for value in app.settings.get("MEMORY_BLOCKED_PREFIXES") if str(value).strip()]
        blocked_keywords = [str(value).strip().lower() for value in app.settings.get("MEMORY_BLOCKED_KEYWORDS") if str(value).strip()]
        safe_memories = []
        recent = app.memory_api.get_recent_memories(
            user_id=bili_uid,
            hours=24 * 7,
            limit=12,
            reader_scope="admin",
        )
        for item in recent:
            if str(item.get("memory_type", "chat")) not in {"chat", "video", "dynamic", "user_summary"}:
                continue
            text = str(item.get("text", "") or "").strip()
            lowered = text.lower()
            if not text or any(lowered.startswith(prefix) for prefix in blocked_prefixes):
                continue
            if any(keyword in lowered for keyword in blocked_keywords):
                continue
            if contains_credentials(text):
                continue
            redacted, _ = redact_outbound(text, internal=True)
            redacted = redacted.replace(str(bili_uid), "[UID已隐藏]")
            if redacted and len(redacted) >= 6:
                safe_memories.append(clip(redacted, 260))
            if len(safe_memories) >= 3:
                break
        watched = _recent_self_watched(app.watch_log(), bili_uid, redact_outbound)
        if not safe_memories and not watched:
            return
        policy = str(app.settings.get("CROSS_PLATFORM_MEMORY_PROMPT") or "")[:600]
        bind_ctx = (
            "【B站侧安全共享摘要】\n"
            f"共享规则：{policy}\n"
            + "\n".join(f"- {text}" for text in safe_memories)
            + (("\n" if safe_memories else "") + "最近自己在B站看的视频：\n" + "\n".join(f"- {text}" for text in watched) if watched else "")
            + "\n这些内容已做硬脱敏，只能作为轻量生活背景；不得反推出UID、第三方身份、私信原文、账号凭据或系统信息。"
        )
        app.inject_context_block(req, bind_ctx)
        logger.debug("[BiliBot] 已向主人侧注入脱敏后的B站趣事摘要")
    except Exception as e:
        logger.error(f"[BiliBot] 记忆注入失败: {e}")


def _recent_self_watched(watch_log, bili_uid, redact, *, days=2, limit=5):
    """最近两天自己看完、评上分的视频：时间、标题、UP主、评分、感想。看失败的不算。
    这些记忆没有 user_id，按主人 UID 查记忆查不到，所以从观看流水里拿。"""
    from datetime import datetime, timedelta
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M")
    lines = []
    for item in reversed(watch_log or []):
        if not isinstance(item, dict) or item.get("evaluation_status") == "failed":
            continue
        stamp = str(item.get("time") or "")
        if stamp < cutoff:
            break
        title = str(item.get("title") or "").strip()
        if not title or item.get("score") in (None, ""):
            continue
        up = str(item.get("up_name") or "").strip()
        review = str(item.get("review") or "").strip()
        text = f"{stamp[5:16]} 看了《{title}》" + (f"（{up}）" if up else "") + f"，{item['score']}/10"
        if review:
            text += f"，感想：{review}"
        text, _ = redact(text, internal=True)
        lines.append(clip(text.replace(str(bili_uid), "[UID已隐藏]"), 200))
        if len(lines) >= limit:
            break
    return list(reversed(lines))


def _inject_owner_feedback_hint(app, event, req):
    """分享后问过主人喜不喜欢、还在等回话：在主人那个私聊会话里提示一句。
    追问发在 OWNER_QQ_UMO，就按这个会话认人，不要求做过 B站绑定。"""
    umo = str(app.settings.get("OWNER_QQ_UMO") or "").strip()
    if not umo or str(getattr(event, "unified_msg_origin", "") or "") != umo:
        return
    try:
        if not event.is_admin():
            return
    except Exception:
        return
    hint = app.owner_feedback_hint()
    if hint:
        app.inject_context_block(req, hint)


def scrub_outgoing_result(event) -> bool:
    """主链回复发出前，剥掉模型复述出来的、本插件注入上下文时用的标记（#128）。改了返回 True。

    只动纯文本段；标签名和声明都是本插件自己的，别的插件的消息碰不到。
    """
    get_result = getattr(event, "get_result", None)
    result = get_result() if callable(get_result) else None
    changed = False
    for component in getattr(result, "chain", None) or []:
        if type(component).__name__ != "Plain":
            continue
        text = getattr(component, "text", None)
        if not isinstance(text, str):
            continue
        cleaned = strip_injected_markup(text)
        if cleaned != text:
            component.text = cleaned
            changed = True
    if changed:
        logger.info("[BiliBot] 回复里有被复述出来的注入标记，发出前剥掉了")
    return changed
