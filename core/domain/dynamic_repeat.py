"""准备发的动态和最近发过的是不是一回事。

先比字面（不花钱）：去掉链接和标点，两个字一组，重合过半就算。换了说法的字面比不出来，
交给模型看一眼（严格 JSON）。模型没答好就当不重复，不因为查重出错把动态拦住。
"""
from __future__ import annotations

import json
import re
from collections import Counter

from ..security.redact import wrap_untrusted

COMPARE_RECENT = 20
LITERAL_SAME = 0.5
TEXT_CHARS = 200

SAME_PROMPT = """下面是你最近发过的动态，和一条准备发的。看准备发的这条是不是把发过的事又说了一遍：换了说法，说的还是同一件事、同一条新闻或同一个看法，就算。题材一样（都在说同一个游戏）但说的事不同，不算。

{material}

只输出完整 JSON：{{"same": 0}}。same 填重复的那条的编号，没有重复填 0。"""


def _pairs(text: str) -> Counter:
    text = re.sub(r"https?://\S+", "", str(text or "").lower())
    text = re.sub(r"[\W_]+", "", text)
    return Counter(text[i:i + 2] for i in range(len(text) - 1))


def literal_repeat(text: str, recent: list[str]) -> str:
    """字面上差不多的那条旧动态；没有返回空串。"""
    new = _pairs(text)
    for old_text in reversed(recent):
        old = _pairs(old_text)
        total = sum(new.values()) + sum(old.values())
        if total and 2 * sum((new & old).values()) / total >= LITERAL_SAME:
            return old_text
    return ""


def same_prompt(text: str, recent: list[str]) -> str:
    lines = [f"#{index} {re.sub(chr(10), ' ', old)[:TEXT_CHARS]}" for index, old in enumerate(recent, 1)]
    material = "\n".join(["发过的：", *lines, "", "准备发的：", str(text)[:TEXT_CHARS]])
    return SAME_PROMPT.format(material=wrap_untrusted(material, "own_dynamics"))


def parse_same(raw: str, recent: list[str]) -> str:
    """模型说重复的那条旧动态；没有返回空串。格式不对抛 ``ValueError``。"""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw or "").strip(), flags=re.I)
    value = json.loads(body)
    same = value.get("same") if isinstance(value, dict) and set(value) == {"same"} else None
    if isinstance(same, bool) or not isinstance(same, int) or not 0 <= same <= len(recent):
        raise ValueError("dynamic_repeat_schema_mismatch")
    return recent[same - 1] if same else ""
