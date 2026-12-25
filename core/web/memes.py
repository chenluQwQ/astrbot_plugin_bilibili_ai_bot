"""「兴趣与梗」页的下半（学会的梗）：数据在生词本里（``domain/word_book.py``），能删学错的。"""
from __future__ import annotations

from typing import Any

from astrbot.api import logger
from astrbot.api.web import request
from ..app import app_of
from ..domain.word_book import KEEP_DAYS
from ..infra.search import web_search_ready
from ._common import _failure, _response, _safe_display_text


def _learned(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "word": _safe_display_text(item.get("word"), max_chars=30),
        "meaning": _safe_display_text(item.get("meaning"), max_chars=100),
        "origin": _safe_display_text(item.get("origin"), max_chars=60),
        "seen": _safe_display_text(item.get("seen"), max_chars=80),
        "learned_at": str(item.get("learned_at") or "")[:10],
        "last_seen": str(item.get("last_seen") or "")[:10],
    }


def _why_not_learning(settings: Any) -> str:
    """学梗跑不起来的原因；都开着返回空串。"""
    if not settings.get("ENABLE_MEME_LEARNING"):
        return "学梗没开"
    if not web_search_ready(settings):
        return "学梗要联网查意思，联网搜索没开或没配好"
    return ""


async def handle_get_memes(plugin: Any):
    try:
        app = app_of(plugin)
        state = app.word_book.state()
        learned = sorted(map(_learned, state["learned"]), key=lambda item: (item["last_seen"], item["learned_at"]), reverse=True)
        return _response({
            "memes": learned,
            "pending": [
                {"word": _safe_display_text(item.get("word"), max_chars=30), "seen": _safe_display_text(item.get("seen"), max_chars=80)}
                for item in state["pending"]
            ],
            "blocked": _why_not_learning(app.settings),
            "last_run": str(state.get("last_run") or ""),
            "keep_days": KEEP_DAYS,
        })
    except Exception as exc:
        logger.exception(f"[BiliBot WebUI] memes failed: {exc}")
        return _failure(str(exc), 500)


async def handle_delete_meme(plugin: Any):
    """删掉学错的梗，或者今晚不用查的词。"""
    try:
        body = await request.json(default={})
        word = str((body or {}).get("word") or "").strip()
        if not word:
            return _failure("没说要删哪个词")
        if not app_of(plugin).word_book.forget(word):
            return _failure("没有这个词，可能已经删了", 404)
        return _response({"word": word}, "删掉了")
    except Exception as exc:
        logger.exception(f"[BiliBot WebUI] meme delete failed: {exc}")
        return _failure(str(exc), 500)
