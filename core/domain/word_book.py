"""生词本：回复时没看懂的词先记在这里，晚上查过是梗就留下意思，以后对方再说同一个词就把意思给模型。

``word_book.json`` 只由这里读写：``pending`` 等着查的、``learned`` 学会的、``checked`` 查过不是梗的（不再查）。

- 回复 JSON 里可选的 ``unknown_words`` 交到 ``note``，不多调一次模型；词必须真的出现在对方原话里
- 一天最多记 ``DAILY_LIMIT`` 个，先到先记；查了 ``MAX_TRIES`` 晚都没结果就放弃
- 按词的原文匹配，出现就给意思，不抽签
- 一个梗 ``KEEP_DAYS`` 天没人再说就删掉（跟着每晚的记忆清理），以后又见到再重新学
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable

from ..infra.search import web_search_ready
from ..security.redact import wrap_untrusted

DAILY_LIMIT = 3
KEEP_DAYS = 60
MAX_TRIES = 3
WORD_LIMIT = 20
HINT_LIMIT = 3
_LINK_OR_NUMBER = re.compile(r"https?:|www\.|@|^[\d\W_]+$|\d{5,}|^(?:BV|av)\w+$", re.IGNORECASE)


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _key(word: Any) -> str:
    return _clean(word, 200).casefold()


def contains_word(text: Any, word: Any) -> bool:
    """英文、数字按整个词找（``ok`` 不算出现在 ``book`` 里），中文直接找。"""
    text, word = _key(text), _key(word)
    if len(word) < 2:
        return False
    head = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", word) else ""
    tail = r"(?![a-z0-9])" if re.search(r"[a-z0-9]$", word) else ""
    return re.search(head + re.escape(word) + tail, text) is not None


def _state(value: Any) -> dict[str, Any]:
    state = dict(value) if isinstance(value, dict) else {}
    for name in ("pending", "learned"):
        items = state.get(name)
        state[name] = [dict(item) for item in items if isinstance(item, dict) and item.get("word")] if isinstance(items, list) else []
    state["checked"] = dict(state["checked"]) if isinstance(state.get("checked"), dict) else {}
    state["noted"] = dict(state["noted"]) if isinstance(state.get("noted"), dict) else {}
    return state


class WordBook:
    def __init__(self, file, settings: Callable[[], Any]):
        self._file = file
        self._settings = settings

    @property
    def enabled(self) -> bool:
        return bool(self._settings().get("ENABLE_MEME_LEARNING"))

    @property
    def learning(self) -> bool:
        """要不要记新词：开着学梗，而且晚上查得了。"""
        return self.enabled and web_search_ready(self._settings())

    def state(self) -> dict[str, Any]:
        return _state(self._file.read({}))

    def _change(self, edit: Callable[[dict[str, Any]], None]) -> None:
        def change(value):
            state = _state(value)
            edit(state)
            return state

        self._file.update(change, {})

    # ── 回复时 ──
    def note(self, words: Iterable[Any], text: Any, now: datetime | None = None) -> list[str]:
        """记下这次没看懂的词，返回真正记下的。"""
        candidates = [_clean(word, 200) for word in words or ()]
        candidates = [
            word for word in candidates
            if 2 <= len(word) <= WORD_LIMIT and not _LINK_OR_NUMBER.search(word) and contains_word(text, word)
        ]
        if not candidates or not self.learning:
            return []
        today = (now or datetime.now()).strftime("%Y-%m-%d")
        added: list[str] = []

        def edit(state):
            used = int(state["noted"].get("count", 0) or 0) if state["noted"].get("date") == today else 0
            known = {_key(item["word"]) for item in [*state["pending"], *state["learned"]]} | set(state["checked"])
            for word in candidates:
                if used >= DAILY_LIMIT:
                    break
                if _key(word) in known:
                    continue
                known.add(_key(word))
                state["pending"].append({"word": word, "seen": _clean(text, 80), "date": today, "tries": 0})
                added.append(word)
                used += 1
            state["noted"] = {"date": today, "count": used}

        self._change(edit)
        return added

    def hint(self, text: Any, now: datetime | None = None) -> str:
        """对方话里有学过的词，就把意思写成一段给回复模型；没有返回空串。"""
        if not self.enabled:
            return ""
        found = [item for item in self.state()["learned"] if contains_word(text, item["word"])]
        if not found:
            return ""
        today = (now or datetime.now()).strftime("%Y-%m-%d")
        if any(item.get("last_seen") != today for item in found):
            keys = {_key(item["word"]) for item in found}

            def edit(state):
                for item in state["learned"]:
                    if _key(item["word"]) in keys:
                        item["last_seen"] = today

            self._change(edit)
        found.sort(key=lambda item: len(item["word"]), reverse=True)
        lines = [
            f"「{item['word']}」：{_clean(item.get('meaning'), 100)}" + (f"（{_clean(item.get('origin'), 60)}）" if item.get("origin") else "")
            for item in found[:HINT_LIMIT]
        ]
        return "【这条消息里的梗】你之前查过，是这个意思。看懂就好，想接就接：\n" + wrap_untrusted("\n".join(lines), "word_notes")

    # ── 每晚 ──
    def adopt(self, memes: Iterable[Any], now: datetime | None = None) -> int:
        """旧版每周学的梗搬进来，只搬一次。"""
        if self.state().get("adopted"):
            return 0
        today = (now or datetime.now()).strftime("%Y-%m-%d")
        moved: list[str] = []

        def edit(state):
            known = {_key(item["word"]) for item in state["learned"]}
            for meme in memes or ():
                word = _clean(meme.get("phrase"), 30) if isinstance(meme, dict) else ""
                meaning = _clean(meme.get("meaning"), 100) if word else ""
                if len(word) < 2 or not meaning or _key(word) in known:
                    continue
                known.add(_key(word))
                seen = meme.get("seen")
                state["learned"].append({
                    "word": word, "meaning": meaning, "origin": "",
                    "seen": _clean(seen[0], 80) if isinstance(seen, list) and seen else "",
                    "learned_at": str(meme.get("learned_at") or today)[:10], "last_seen": today,
                })
                moved.append(word)
            state["adopted"] = True

        self._change(edit)
        return len(moved)

    def forget(self, word: Any, now: datetime | None = None) -> bool:
        """主人删掉一个词（学错了，或者不想学）；``KEEP_DAYS`` 天内不再学它。返回原来有没有。"""
        key = _key(word)
        state = self.state()
        if not any(_key(item["word"]) == key for item in [*state["learned"], *state["pending"]]):
            return False
        today = (now or datetime.now()).strftime("%Y-%m-%d")

        def edit(state):
            for name in ("learned", "pending"):
                state[name] = [item for item in state[name] if _key(item["word"]) != key]
            state["checked"][key] = today

        self._change(edit)
        return True

    def forget_stale(self, now: datetime | None = None) -> list[str]:
        """太久没人说的梗、太久以前查过的词都删掉；返回删了哪些梗。"""
        line = ((now or datetime.now()) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        state = self.state()
        stale = [item["word"] for item in state["learned"] if str(item.get("last_seen") or item.get("learned_at") or "") < line]
        if not stale and all(str(day) >= line for day in state["checked"].values()):
            return []

        def edit(state):
            state["learned"] = [
                item for item in state["learned"] if str(item.get("last_seen") or item.get("learned_at") or "") >= line
            ]
            state["checked"] = {word: day for word, day in state["checked"].items() if str(day) >= line}

        self._change(edit)
        return stale

    def finish(self, asked: Iterable[str], results: dict[str, dict[str, Any]], now: datetime | None = None) -> list[str]:
        """今晚查过的词收尾：是梗的学会，不是的记进 ``checked``，没结果的留到明晚。返回学会的。"""
        today = (now or datetime.now()).strftime("%Y-%m-%d")
        asked_keys = {_key(word) for word in asked}
        by_key = {_key(word): result for word, result in results.items()}
        learned: list[str] = []

        def edit(state):
            waiting = []
            for item in state["pending"]:
                key = _key(item["word"])
                result = by_key.get(key)
                if key not in asked_keys:
                    waiting.append(item)
                elif result is None:
                    item["tries"] = int(item.get("tries", 0) or 0) + 1
                    if item["tries"] < MAX_TRIES:
                        waiting.append(item)
                    else:
                        state["checked"][key] = today
                elif result["is_meme"]:
                    state["learned"].append({
                        "word": item["word"], "meaning": result["meaning"], "origin": result["origin"],
                        "seen": item.get("seen", ""), "learned_at": today, "last_seen": today,
                    })
                    learned.append(item["word"])
                else:
                    state["checked"][key] = today
            state["pending"] = waiting
            state["last_run"] = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")

        self._change(edit)
        return learned
