"""日报周报的两种写法：数据版（程序直接拼，不问模型）和日记版（给模型的素材和提示词）。

2026-12-05 柠弥：原来的日报周报一半统计一半感想，带 emoji 栏目，读着诡异。改成二选一：
要么是有用的数据，要么是第一人称的日记，不混在一起。
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta

# 这些「感想」是没看成或者模型没话说时留下的，不算内容。
_EMPTY_REVIEWS = {"", "评价失败", "未知", "未记录", "没什么特别的感觉", "没什么感觉", "无可靠感想"}


STYLES = ("diary", "diary_third", "letter", "data")


def summary_style(settings, kind):
    """kind 是 daily / weekly；配置里不认识的值都按第一人称日记处理。"""
    key = "DAILY_SUMMARY_STYLE" if kind == "daily" else "WEEKLY_SUMMARY_STYLE"
    value = str(settings.get(key) or "").strip().lower()
    return value if value in STYLES else "diary"


def report_day(now=None):
    """日报说的是哪一天。日报默认凌晨 3 点生成，那时候总结的是前一天，中午前都算前一天。"""
    now = now or datetime.now()
    return (now - timedelta(days=1)) if now.hour < 12 else now


def period_label(kind, now=None):
    now = now or datetime.now()
    if kind == "daily":
        day = report_day(now)
        return f"{day.month}月{day.day}日"
    return f"{(now - timedelta(days=7)).strftime('%m.%d')} ~ {now.strftime('%m.%d')}"


def _clip(value, limit):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"https?://\S+", "[链接]", text)
    text = re.sub(r"\b(?:UID|uid)\s*[:：]?\s*\d+\b", "某位用户", text)
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def _score(item):
    try:
        return round(float(item.get("score", 0) or 0), 1)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _review(item, limit):
    text = _clip(item.get("review") or item.get("comment"), limit)
    return "" if text in _EMPTY_REVIEWS else text


def _num_text(value):
    return f"{value:g}"


def _split_videos(data):
    videos = [v for v in data.get("videos") or [] if isinstance(v, dict)]
    watched = [v for v in videos if v.get("evaluation_status") != "failed"]
    failed = len(videos) - len(watched)
    return watched, failed


def _own_dynamics(data):
    """发过的动态，不算日报周报自己。"""
    return [
        d for d in data.get("dynamics") or []
        if isinstance(d, dict) and not d.get("weekly") and not d.get("daily_summary")
    ]


def _live_sessions(data):
    events = [m for m in data.get("live_events") or [] if isinstance(m, dict)]
    sessions = len({m.get("session_id") for m in events if m.get("session_id")})
    return sessions or (1 if events else 0)


def _chat_people(data):
    chats = data.get("chats") or []
    people = {m.get("user_id") for m in chats if isinstance(m, dict) and m.get("user_id")}
    return len(people) or len(data.get("active_users") or [])


def has_activity(data):
    watched, _ = _split_videos(data)
    return bool(
        watched or data.get("bangumi") or _own_dynamics(data) or data.get("proactive_comments")
        or data.get("chat_count") or data.get("live_events")
    )


def stats_line(data):
    watched, _ = _split_videos(data)
    parts = []
    if watched:
        parts.append(f"视频{len(watched)}个")
    if data.get("bangumi"):
        parts.append(f"番剧{len(data['bangumi'])}集")
    dynamics = _own_dynamics(data)
    if dynamics:
        parts.append(f"动态{len(dynamics)}条")
    if data.get("chat_count"):
        parts.append(f"互动{data['chat_count']}次")
    live = _live_sessions(data)
    if live:
        parts.append(f"直播{live}场")
    return " · ".join(parts)


def build_data_report(kind, data, preference_changes=None, now=None):
    """数据版正文。每一节都是能拿来看的东西：看了什么、分数、没看成几个、口味变了什么。

    这段可能发成公开动态，所以不写和谁聊、聊了什么，只写人数和次数。
    """
    title = "日报" if kind == "daily" else "周报"
    lines = [f"📅 {title} | {period_label(kind, now)}", "━━━━━━━━━━━━"]
    stats = stats_line(data)
    if stats:
        lines.append(stats)

    watched, failed = _split_videos(data)
    if watched or failed:
        lines.append("📺 看的视频")
        scores = [_score(v) for v in watched]
        head = f"看完 {len(watched)} 个"
        if len(scores) > 1:
            head += f"，平均 {sum(scores) / len(scores):.1f} 分"
        if failed:
            head += f"；没看成 {failed} 个"
        lines.append(head)
        ranked = sorted(watched, key=_score, reverse=True)
        picks = [("分最高", ranked[0])] if ranked else []
        if len(ranked) > 1 and _score(ranked[-1]) < _score(ranked[0]):
            picks.append(("分最低", ranked[-1]))
        for label, item in picks:
            review = _review(item, 30)
            up = _clip(item.get("up_name"), 16)
            lines.append(
                f"{label}：《{_clip(item.get('title'), 28)}》"
                + (f"，UP {up}" if up else "")
                + f"，{_num_text(_score(item))} 分"
                + (f"，{review}" if review else "")
            )
        partitions = Counter(_clip(v.get("tname"), 10) for v in watched if v.get("tname"))
        if partitions and partitions.most_common(1)[0][1] >= 2:
            lines.append("看得多的分区：" + "、".join(f"{name} {count}" for name, count in partitions.most_common(4)))

    bangumi = [b for b in data.get("bangumi") or [] if isinstance(b, dict)]
    if bangumi:
        lines.append("🎬 追番")
        seasons = {}
        for item in bangumi:
            seasons.setdefault(_clip(item.get("title"), 24) or "未知番剧", []).append(item)
        for name, eps in list(seasons.items())[:5]:
            numbers = [str(e.get("ep_index")) for e in eps if e.get("ep_index") not in (None, "")]
            avg = sum(_score(e) for e in eps) / len(eps)
            ep_text = f"第{'、'.join(numbers)}集" if numbers else f"{len(eps)}集"
            score_text = f"平均 {avg:.1f} 分" if len(eps) > 1 else f"{_num_text(avg)} 分"
            lines.append(f"《{name}》{ep_text}，{score_text}")

    chat_count = int(data.get("chat_count") or 0)
    comments = len(data.get("proactive_comments") or [])
    if chat_count or comments:
        lines.append("💬 评论和私信")
        parts = []
        if chat_count:
            people = _chat_people(data)
            parts.append(f"回了 {chat_count} 次" + (f"，和 {people} 个人聊过" if people else ""))
        if comments:
            parts.append(f"自己去评论 {comments} 条")
        lines.append("；".join(parts))

    dynamics = _own_dynamics(data)
    if dynamics:
        lines.append("📢 动态")
        lines.append(f"发了 {len(dynamics)} 条，最近一条：{_clip(dynamics[-1].get('text') or dynamics[-1].get('content'), 40)}")

    live = _live_sessions(data)
    if live:
        events = len([m for m in data.get("live_events") or [] if isinstance(m, dict)])
        lines.append("🎤 直播")
        lines.append(f"{live} 场，互动 {events} 次")

    changes = [c for c in preference_changes or [] if isinstance(c, dict)]
    grown = [c for c in changes if c.get("action") == "enhanced"]
    faded = [c for c in changes if c.get("action") in ("weakened", "deleted")]
    if kind == "weekly" and (grown or faded):
        lines.append("🧭 口味变化")
        if grown:
            lines.append("多了：" + "、".join(_preference_text(c) for c in grown[:5]))
        if faded:
            lines.append("淡了：" + "、".join(_preference_text(c) for c in faded[:5]))

    return "\n".join(lines)


def _preference_text(change):
    tendency = str(change.get("tendency") or "")
    polarity = tendency.split("·")[-1] if tendency else ""
    value = _clip(change.get("value"), 16)
    return f"{polarity} {value}".strip() if polarity and polarity != "倾向不明" else value


def diary_material(data):
    """日记版给模型的素材：一条条事情加当时的感想，不放平均分、分布这类统计。"""
    lines = []
    watched, _ = _split_videos(data)
    if watched:
        lines.append("看过的视频（分数是你当时打的，满分 10）：")
        for item in sorted(watched, key=_score, reverse=True)[:10]:
            review = _review(item, 80)
            up = _clip(item.get("up_name"), 16)
            lines.append(
                f"- 《{_clip(item.get('title'), 30)}》" + (f"，UP {up}" if up else "")
                + f"，{_num_text(_score(item))}分" + (f"。当时的感想：{review}" if review else "")
            )
    bangumi = [b for b in data.get("bangumi") or [] if isinstance(b, dict)]
    if bangumi:
        lines.append("追的番：")
        for item in bangumi[-8:]:
            review = _review(item, 70)
            ep = item.get("ep_index")
            lines.append(
                f"- 《{_clip(item.get('title'), 24)}》" + (f"第{ep}集" if ep not in (None, "") else "")
                + f"，{_num_text(_score(item))}分" + (f"。当时的感想：{review}" if review else "")
            )
    dynamics = _own_dynamics(data)
    if dynamics:
        lines.append("你发的动态：")
        lines.extend(f"- {_clip(d.get('text') or d.get('content'), 100)}" for d in dynamics[-5:])
    comments = [c for c in data.get("proactive_comments") or [] if isinstance(c, dict)]
    if comments:
        lines.append("你在别人视频下面发的评论：")
        for item in comments[-5:]:
            comment = _clip(item.get("comment"), 70)
            if comment:
                title = _clip(item.get("title"), 30)
                lines.append(f"- {f'《{title}》下面：' if title else ''}{comment}")
    highlights = [h for h in data.get("chat_highlights") or [] if h]
    if highlights:
        lines.append(f"评论区和人聊天（一共 {data.get('chat_count') or len(highlights)} 次，下面是几段）：")
        lines.extend(f"- {_clip(h, 120)}" for h in highlights[-6:])
    live_events = [m for m in data.get("live_events") or [] if isinstance(m, dict) and m.get("text")]
    if live_events:
        lines.append("直播里的事：")
        lines.extend(f"- {_clip(m.get('text'), 120)}" for m in live_events[-6:])
    return "\n".join(lines)


def diary_prompt(kind, material, style="diary", owner_name="", now=None):
    """日记（第一人称 / 第三人称）和写给主人的信，共用一份素材。"""
    if kind == "daily":
        day = report_day(now)
        when, span, pick = f"{day.month}月{day.day}日", "这一天", "一两件"
        length = "不长，一两段就够"
    else:
        when, span, pick = f"这一周（{period_label('weekly', now)}）", "这一周", "两三件"
        length = "几段就够"
    owner = str(owner_name or "").strip() or "主人"
    if style == "letter":
        task = (
            f"用第一人称给{owner}写一封信，说说{span}在B站的事。可以挑{pick}你还记得的，写是什么、你当时怎么想的。"
            f"开头称呼{owner}，结尾可以署上你的名字。"
        )
    elif style == "diary_third":
        task = (
            f"用第三人称写一段{span}的事，像旁边有人在写你，称呼用你自己的名字。"
            f"可以挑{pick}事，写你做了什么、说了什么、当时什么反应。"
        )
    else:
        task = f"用第一人称写{span}的日记。可以挑{pick}你还记得的事，写是什么、你当时怎么想的。"
    return f"""下面是你{when}在B站的记录：看了哪些视频、当时的感想，追的番，发的动态，和谁聊过。

{material}

{task}没看懂、失望、觉得无聊也可以写。视频内容不用复述。记录里没有的事不写，分数和次数可以不提。几件事可以写在一段里，不用按视频、番剧、动态分开。不写 UID、私信原文和别人的隐私。{length}，直接输出正文，不加标题。用白描写。"""
