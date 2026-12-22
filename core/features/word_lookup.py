"""每晚查生词：白天回复时没看懂的词（``domain/word_book.py``）逐个联网搜，再让总结模型看是不是梗。

排在每晚的记忆清理后面，先把很久没人说的梗删掉。搜不到、模型没回或格式不对的，留到明晚再查。
"""
from __future__ import annotations

import json
from typing import Any

from astrbot.api import logger

from ..infra.host_view import HostView
from ..infra.text import repair_llm_json
from ..security.redact import wrap_untrusted

WORD_KEYS = {"word", "is_meme", "meaning", "origin"}

WORD_LOOKUP_PROMPT = """网友跟 Bot 聊天时说了下面这些词，Bot 当时没看懂，这里是搜到的资料。看看每个词是不是网上在用的梗、黑话或缩写。

heard 是当时的原话，search 是搜到的资料。搜到的可能是同名的别的东西，对照原话看。

每个词写：
- word：原样复制
- is_meme：是梗、黑话、缩写填 true；普通词、人名、作品名，或者从资料里看不出意思，填 false
- meaning：是什么意思，什么时候会这么说，60字以内
- origin：从哪来的，40字以内；资料里没有就留空
is_meme 是 false 时，meaning 和 origin 留空。

只输出 JSON：{"words":[{"word":"","is_meme":true,"meaning":"","origin":""}]}

"""


def parse_word_lookup(raw: Any, asked: list[str]) -> dict[str, dict[str, Any]]:
    """字段严格对上才收，否则抛 ValueError。"""
    try:
        value = json.loads(repair_llm_json(str(raw or "")))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_word_lookup_json") from exc
    if not isinstance(value, dict) or set(value) != {"words"} or not isinstance(value["words"], list):
        raise ValueError("word_lookup_schema_mismatch")
    results: dict[str, dict[str, Any]] = {}
    for item in value["words"]:
        if not isinstance(item, dict) or set(item) != WORD_KEYS or not isinstance(item["is_meme"], bool):
            raise ValueError("word_lookup_item_mismatch")
        meaning, origin = str(item["meaning"] or "").strip()[:100], str(item["origin"] or "").strip()[:60]
        if item["word"] not in asked:
            raise ValueError("word_lookup_unknown_word")
        if item["is_meme"] and not meaning:
            raise ValueError("word_lookup_missing_meaning")
        results[item["word"]] = {"is_meme": item["is_meme"], "meaning": meaning, "origin": origin}
    return results


class WordLookup(HostView):
    HOST_API = frozenset({"models", "personality", "web_search", "word_book"})

    async def run(self) -> str:
        """清掉不火的、查今天的生词；返回一句给日志和命令看的结果，没事做返回空串。"""
        book = self.word_book
        if not book.enabled:
            return ""
        book.adopt(self.personality.state().get("memes"))
        lines = []
        stale = book.forget_stale()
        if stale:
            lines.append(f"忘掉 {len(stale)} 个很久没人说的梗")
        pending = book.state()["pending"]
        if pending and book.learning:
            learned = await self._look_up(pending)
            lines.append(f"查了 {len(pending)} 个生词，学会 {len(learned)} 个梗" + (f"：{'、'.join(learned)}" if learned else ""))
        return "；".join(lines)

    async def run_safe(self) -> str:
        try:
            result = await self.run()
        except Exception as exc:
            logger.warning(f"[BiliBot] 查生词失败，明晚再试: {exc}")
            return ""
        if result:
            logger.info(f"[BiliBot] 📖 {result}")
        return result

    async def _look_up(self, pending: list[dict[str, Any]]) -> list[str]:
        asked = [item["word"] for item in pending]
        material = []
        for item in pending:
            try:
                found = await self.web_search._web_search(f"{item['word']} 是什么梗 什么意思")
            except Exception as exc:
                logger.debug(f"[BiliBot] 生词搜索失败: {exc}")
                found = ""
            if found:
                material.append({"word": item["word"], "heard": item.get("seen", ""), "search": str(found)[:800]})
        results: dict[str, dict[str, Any]] = {}
        if material:
            raw = await self.models._summary_llm_call(
                WORD_LOOKUP_PROMPT + wrap_untrusted(json.dumps(material, ensure_ascii=False), "word_material"), max_tokens=1200,
            )
            try:
                results = parse_word_lookup(raw, [item["word"] for item in material])
            except ValueError as exc:
                logger.warning(f"[BiliBot] 查生词的结果不能用，明晚再试: {exc}")
        return self.word_book.finish(asked, results)
