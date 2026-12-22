"""「记忆与关系」页的「学会的梗」：只读，数据在性格演化的状态里（``domain/personality.py``）。

现在留着的在 ``memes``，以前学过的从历史快照里捡（最多 12 份快照，再早的没有了）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from astrbot.api import logger
from ..app import app_of
from ..domain.personality import meme_is_active
from ..infra.search import web_search_ready
from ._common import _failure, _response, _safe_display_text


def _texts(value: Any, count: int, limit: int) -> list[str]:
    items = value if isinstance(value, list) else []
    return [text for text in (_safe_display_text(item, max_chars=limit) for item in items[:count] if item) if text]


def _meme(item: dict[str, Any], today: str) -> dict[str, Any]:
    return {
        "phrase": _safe_display_text(item.get("phrase"), max_chars=30),
        "meaning": _safe_display_text(item.get("meaning"), max_chars=100),
        "contexts": _texts(item.get("contexts"), 3, 50),
        "avoid": _safe_display_text(item.get("avoid"), max_chars=100),
        "seen": _texts(item.get("seen"), 2, 80),
        "learned_at": str(item.get("learned_at") or "")[:10],
        "expires_at": str(item.get("expires_at") or "")[:10],
        "active": meme_is_active(item, today),
    }


def list_memes(state: dict[str, Any], today: str) -> list[dict[str, Any]]:
    """在用的在前，过期的在后，各按学会的日期新到旧；同一个梗在几份快照里只算一条。"""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    snapshots = [state, *reversed(state.get("history") or [])]
    for snap in snapshots:
        for item in snap.get("memes") or []:
            if isinstance(item, dict) and str(item.get("phrase") or "").strip():
                found.setdefault((str(item["phrase"]), str(item.get("learned_at") or "")), item)
    memes = [_meme(item, today) for item in found.values()]
    memes.sort(key=lambda meme: (meme["active"], meme["learned_at"]), reverse=True)
    return memes


def _why_not_learning(settings: Any) -> str:
    """学梗跑不起来的原因；都开着返回空串。"""
    if not settings.get("ENABLE_MEME_LEARNING"):
        return "学梗没开"
    if not settings.get("ENABLE_PERSONALITY_EVOLUTION"):
        return "学梗跟着「每周更新近期状态」跑，那个没开"
    if not settings.get("ENABLE_WEB_SEARCH") or not web_search_ready(settings):
        return "学梗要联网查意思，联网搜索没开或没配好"
    return ""


async def handle_get_memes(plugin: Any):
    try:
        app = app_of(plugin)
        state = app.personality.state()
        return _response({
            "memes": list_memes(state, datetime.now().strftime("%Y-%m-%d")),
            "blocked": _why_not_learning(app.settings),
            "last_run": str(state.get("last_evolve") or ""),
        })
    except Exception as exc:
        logger.exception(f"[BiliBot WebUI] memes failed: {exc}")
        return _failure(str(exc), 500)
