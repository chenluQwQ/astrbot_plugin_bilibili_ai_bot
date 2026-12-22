"""视频模型按时间记下看到、听到的东西：输出格式、校验、拼成存档文本。

一段视频的输出是严格 JSON：``timeline``（每条带这段里的第几秒）、``impression``（整体印象）、
``audio``（这段听到了什么，用来在日志里看出模型到底有没有收到声音）。
程序把每条的秒数加上这段在原视频里的起点，拼成整条视频的时间线。

存档文本的格式：印象在最前面，后面是「【时间线】」和逐行 ``[分:秒] 内容``。
日志、记忆只取印象（``watch_digest``），完整时间线留给追问和回忆。
"""
from __future__ import annotations

import json
import math
import re
from typing import Any


TIMELINE_MARK = "【时间线】"
PARTIAL_MARK = "【仅分析部分视频片段，不能确认全部内容】"
SEGMENT_KEYS = {"timeline", "impression", "audio", "sensitive"}
# 一段时间线所有 text 加起来的字数：提示词里跟模型说 SEGMENT_TEXT_HINT，程序到 SEGMENT_TEXT_LIMIT 才动手
# （均匀抽掉中间的条目，还超就截断）。中间留的余量是故意的，模型写超一点照收。
SEGMENT_TEXT_HINT = 1500
SEGMENT_TEXT_LIMIT = 2500
IMPRESSION_HARD_LIMIT = 800
AUDIO_HARD_LIMIT = 300
# 整条视频存档：每看一段留这么多（记录 + 时间戳 + 印象），段数乘上去；``_fit_timeline`` 按它抽条目。
WATCH_TEXT_PER_SEGMENT = 3000
# 视频最多切的段数配置再大，存档也不超过这个；调用方截存档文本时用它，别再写死更小的数。
WATCH_TEXT_MAX = 30000
# 视频模型收不到音轨时，audio 会写这个（提示词里要求的）。
NO_AUDIO_WORDS = ("听不到", "没有收到声音", "无法听到", "收不到声音")

_SEGMENT_RULES = """at 是这一段里的第几秒（数字，从 0 开始），按时间顺序；text 把这一刻看到的和听到的写在一起，用白描写。这一段所有 text 加起来写 """ + str(SEGMENT_TEXT_HINT) + """ 字以内就够。

这份记录之后要拿来聊这个视频、回答别人问的细节，所以记具体的东西：出现了什么人、什么东西，说了哪句话（尽量记原话），提到的名字、数字、结论，发生了什么意外或转折。「UP主开始讲解」「画面切换」「背景音乐响起」这种放在哪个视频里都成立的话，之后什么也回答不了，不用记；没有新内容的时刻就跳过，不用凑满条数。只写这段里确实看到、听到的，没听清的就不写，编出来的细节会被当真拿去说。"""

_RECORD_FIELDS = (
    '"timeline": [{"at": 秒数, "text": "这一刻画面里有什么、谁说了什么"}], '
    '"impression": "看完这一段的整体印象，一两句", '
    '"audio": "这段声音里有什么：有人讲话（大概在讲什么）/只有音乐/没声音；收不到声音就写「听不到」", '
    '"sensitive": 是不是政治、时事有争议的内容（true 或 false）'
)

SEGMENT_SCHEMA_PROMPT = (
    "只输出一个 JSON 对象，不要代码块、不要别的文字：\n{" + _RECORD_FIELDS + "}\n" + _SEGMENT_RULES
)

# 视频模型和写评论的模型是同一个时，看最后一段那次顺便把评论写了：说的话在前，记录在后。
SEGMENT_WITH_COMMENT_SCHEMA_PROMPT = (
    "只输出一个 JSON 对象，不要代码块、不要别的文字，先写评论再写记录：\n{"
    '"comment": {"decision": "comment|skip", "text": "评论正文；长评分段用\\n换行；skip 时留空"}, '
    + _RECORD_FIELDS + "}\n" + _SEGMENT_RULES
)


class VideoTimelineError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code} ({detail})" if detail else code)


def _strip_fence(raw: str) -> str:
    text = str(raw or "").strip()
    if text.startswith("```json") and text.endswith("```"):
        return text[7:-3].strip()
    if text.startswith("```") and text.endswith("```"):
        return text[3:-3].strip()
    return text


def _load_segment_json(raw: str) -> Any:
    """严格解析：只认整段就是一个 JSON 对象（可以带 ``` 围栏）。前后多了说明文字也算不合格——
    「我看不到视频，以下根据标题推测：{…}」这种要挡掉，不能把猜的当成看过的。"""
    try:
        return json.loads(_strip_fence(raw))
    except (TypeError, ValueError) as exc:
        raise VideoTimelineError("invalid_json") from exc


def _schema_mismatch_detail(value: Any, required: set[str], allowed: set[str]) -> str:
    """生成不含模型正文内容的字段差异说明，便于日志排查。"""
    if not isinstance(value, dict):
        return f"type={type(value).__name__}"
    present = {str(key) for key in value}
    missing = sorted(required - present)
    extra = sorted(present - allowed)
    parts = []
    if missing:
        parts.append("missing=" + ",".join(missing))
    if extra:
        safe_extra = [re.sub(r"[^A-Za-z0-9_.-]", "_", key)[:32] for key in extra[:6]]
        suffix = f",+{len(extra) - 6}" if len(extra) > 6 else ""
        parts.append("extra=" + ",".join(safe_extra) + suffix)
    return "; ".join(parts)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _thin(items: list, limit: int) -> list:
    """条目太多时均匀留 ``limit`` 条，开头结尾都在。"""
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    return [items[round(i * step)] for i in range(limit)]


def fit_segment_text(entries: list, limit: int = SEGMENT_TEXT_LIMIT) -> list:
    """一段的 text 加起来超过 ``limit``：先均匀少留几条（开头结尾都在），只剩两条还超就每条截断。"""
    def total(items):
        return sum(len(text) for _, text in items)
    while len(entries) > 2 and total(entries) > limit:
        entries = _thin(entries, max(2, len(entries) * 3 // 4))
    if total(entries) > limit:
        each = max(1, limit // len(entries))
        entries = [(at, _clip(text, each)) for at, text in entries]
    return entries


def clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


# 模型标秒数常有一两秒误差，留 5 秒余量。
AT_SLACK = 5


def _clock_digits(entries: list) -> list | None:
    """把 130 读成 1:30（90 秒）；有一条不像分秒（后两位到了 60、带小数）就返回 None。"""
    if any(at != int(at) or at % 100 >= 60 for at, _ in entries):
        return None
    return [(at // 100 * 60 + at % 100, text) for at, text in entries]


def _to_video_seconds(entries: list, offset: float, length: float | None) -> list:
    """这段里的秒数换成原视频里的秒数。

    提示词里写了这段在原视频的哪一截，模型有时直接填原视频的秒数（第 2 段写 310 而不是 10）。
    全部条目都落在这一截里就照原视频秒数收。

    模型有时把 1:30 写成 130：全部条目都能这样读、读完都落在这段里，就按分秒换算。
    都对不上时，超出的不到一半就只丢超出的那几条；一半以上都超出，说不清写的是什么，整段作废。
    """
    if length is None:
        return [(at + offset, text) for at, text in entries]
    for candidate in (entries, _clock_digits(entries)):
        if candidate and all(at <= length + AT_SLACK for at, _ in candidate):
            return [(at + offset, text) for at, text in candidate]
        if candidate and offset > 0 and all(
                offset - AT_SLACK <= at <= offset + length + AT_SLACK for at, _ in candidate):
            return [(max(at, offset), text) for at, text in candidate]
    inside = [(at + offset, text) for at, text in entries if at <= length + AT_SLACK]
    if len(inside) * 2 > len(entries):
        return inside
    latest = max(at for at, _ in entries)
    raise VideoTimelineError(
        "timeline_at_outside_segment",
        f"at={latest:g}, segment={offset:g}+{length:g}s",
    )


def parse_segment_watch(raw: str, offset: float = 0.0, length: float | None = None, *,
                        with_comment: bool = False) -> dict[str, Any]:
    """校验一段的输出；秒数换成原视频里的秒数。秒数超出这段的怎么办见 ``_to_video_seconds``；
    字数超过建议照收，超过 ``SEGMENT_TEXT_LIMIT`` 才抽条目或截断，不作废。

    ``with_comment``：这段还要顺便写评论。评论格式不对只丢评论（``comment`` 为 None），记录照收；
    想评论是正文，选了 skip 是空字符串。
    """
    value = _load_segment_json(raw)
    keys = SEGMENT_KEYS | ({"comment"} if with_comment else set())
    if not isinstance(value, dict) or not SEGMENT_KEYS <= set(value) <= keys:
        raise VideoTimelineError(
            "segment_schema_mismatch",
            _schema_mismatch_detail(value, SEGMENT_KEYS, keys),
        )
    comment = None
    if with_comment and isinstance(value.get("comment"), dict):
        from .content_protocol import ContentProtocolError, parse_proactive_comment
        try:
            comment = parse_proactive_comment(json.dumps(value["comment"], ensure_ascii=False))["text"]
        except ContentProtocolError:
            comment = None
    timeline = value["timeline"]
    if not isinstance(timeline, list) or not timeline:
        raise VideoTimelineError("timeline_empty")
    raw_entries = []
    for item in timeline:
        if not isinstance(item, dict) or set(item) != {"at", "text"}:
            raise VideoTimelineError(
                "timeline_entry_mismatch",
                _schema_mismatch_detail(item, {"at", "text"}, {"at", "text"}),
            )
        at, text = item["at"], item["text"]
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at) or at < 0:
            raise VideoTimelineError("timeline_at_invalid")
        if not isinstance(text, str) or not text.strip():
            raise VideoTimelineError("timeline_text_invalid")
        raw_entries.append((float(at), text.strip()))
    entries = _to_video_seconds(raw_entries, float(offset or 0), length)
    entries.sort(key=lambda entry: entry[0])
    entries = fit_segment_text(entries)
    impression = value["impression"]
    if not isinstance(impression, str) or not impression.strip():
        raise VideoTimelineError("impression_invalid")
    audio = value["audio"]
    if not isinstance(audio, str) or not audio.strip():
        raise VideoTimelineError("audio_invalid")
    if not isinstance(value["sensitive"], bool):
        raise VideoTimelineError("sensitive_must_be_bool")
    out = {"timeline": entries, "impression": _clip(impression, IMPRESSION_HARD_LIMIT),
           "audio": _clip(audio, AUDIO_HARD_LIMIT),
           "sensitive": value["sensitive"]}
    if with_comment:
        out["comment"] = comment
    return out


# 分区本身就是新闻时事的，不管模型怎么判都算（宁可少评）。
SENSITIVE_PARTITIONS = {"资讯", "热点", "环球", "社会", "时政"}


def sensitive_partition(tname: str) -> bool:
    return str(tname or "").strip() in SENSITIVE_PARTITIONS


def heard_nothing(audio: str) -> bool:
    return any(word in str(audio or "") for word in NO_AUDIO_WORDS)


def format_timeline(entries) -> str:
    return "\n".join(f"[{clock(at)}] {text}" for at, text in entries)


def format_watch(impression: str, entries, *, partial: bool = False) -> str:
    """存档文本：印象在前，时间线在后。"""
    head = (PARTIAL_MARK if partial else "") + str(impression or "").strip()
    body = format_timeline(entries)
    return f"{head}\n\n{TIMELINE_MARK}\n{body}" if body else head


def watch_digest(text: str, limit: int) -> str:
    """日志、记忆用的那一段：有时间线就只取前面的印象，旧格式的概括照旧截前面。"""
    text = str(text or "")
    if TIMELINE_MARK in text:
        text = text.split(TIMELINE_MARK, 1)[0].strip()
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def format_subtitle_lines(lines, start: float = 0.0, end: float | None = None, limit: int = 1500) -> str:
    """带时间的字幕，只取 [start, end) 里的，按行截到 limit 字。"""
    out, used = [], 0
    for line in lines or ():
        at = float(line.get("from", 0) or 0)
        if at < start or (end is not None and at >= end):
            continue
        row = f"[{clock(at)}] {line.get('content', '')}"
        if used + len(row) > limit:
            out.append("…（后面还有，没放进来）")
            break
        out.append(row)
        used += len(row) + 1
    return "\n".join(out)
