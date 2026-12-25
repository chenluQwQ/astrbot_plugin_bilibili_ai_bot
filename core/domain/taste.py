"""近期口味：从观看日志和偏好状态算「最近爱看什么」，只读。

看片评价、搜索词、预筛和 ``/bili兴趣`` 都从这里拿。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from astrbot.api import logger

from ..infra.host_view import HostView


TYPE_LABELS = {
    "up": "UP", "partition": "分区", "work": "作品", "character": "人物",
    "food": "食物", "topic": "主题", "theme": "主题", "other": "其他",
}
POLARITY_LABELS = {"like": "喜欢", "curious": "好奇", "dislike": "不喜欢", "fatigue": "审美疲劳"}
STAGE_LABELS = {"candidate": "候选", "recent": "近期", "stable": "稳定"}


def _one_line(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


class Taste(HostView):
    HOST_API = frozenset({"activity_logs", "json_store", "preferences", "settings", "video_pools"})

    def _taste_window_days(self):
        try:
            return max(1, int(self.settings.get("PROACTIVE_TASTE_WINDOW_DAYS") or 7))
        except (TypeError, ValueError):
            return 7

    def _recent_taste_entries(self, watch_log=None, days=None):
        history = watch_log if isinstance(watch_log, list) else self.activity_logs.watch.recent()
        window_days = max(1, int(days or self._taste_window_days()))
        cutoff = (datetime.now() - timedelta(days=window_days)).strftime("%Y-%m-%d %H:%M")
        return [
            entry for entry in history
            if isinstance(entry, dict) and str(entry.get("time", "")) >= cutoff
        ]

    def _get_recent_taste_stats(self, watch_log=None, days=None):
        """按分区汇总近期有效评分，供搜索词和偏好分区共同使用。"""
        grouped = defaultdict(list)
        for entry in self._recent_taste_entries(watch_log, days=days):
            tname = re.sub(r"\s+", " ", str(entry.get("tname", "") or "")).strip()
            try:
                score = float(entry.get("score", 0) or 0)
            except (TypeError, ValueError):
                continue
            if tname and 1 <= score <= 10:
                grouped[tname].append(score)

        stats = []
        for tname, scores in grouped.items():
            stats.append({
                "tname": tname,
                "count": len(scores),
                "average": sum(scores) / len(scores),
                "high_count": sum(1 for score in scores if score >= 7),
                "low_count": sum(1 for score in scores if score <= 4),
                "scores": scores,
            })
        return stats

    def _format_recent_taste_summary(self, watch_log=None, days=None):
        window_days = max(1, int(days or self._taste_window_days()))
        stats = self._get_recent_taste_stats(watch_log, days=window_days)
        if not stats:
            return f"- 最近{window_days}天暂无带分区的有效评分，可以自由探索"

        ranked = sorted(
            stats,
            key=lambda item: (item["average"], item["count"]),
            reverse=True,
        )
        selected = ranked[:5]
        disliked = sorted(
            (item for item in stats if item["average"] <= 5),
            key=lambda item: (item["average"], -item["count"]),
        )
        for item in disliked[:2]:
            if item not in selected:
                selected.append(item)

        lines = []
        for item in selected[:7]:
            average = item["average"]
            label = "偏喜欢" if average >= 7 else "不太喜欢" if average <= 4 else "感觉一般"
            lines.append(
                f"- {item['tname']}：{item['count']}个，平均{average:.1f}/10（{label}）"
            )
        return "\n".join(lines)

    def _recent_signal_stats(self, watch_log=None, days=None):
        """最近看过的里面反复出现的作品、人物、UP、主题，按强弱排好；越久以前的算得越轻。"""
        try:
            half_life = max(1, int(self.settings.get("PROACTIVE_PREFERENCE_HALF_LIFE_DAYS")))
        except (TypeError, ValueError):
            half_life = 7
        grouped = defaultdict(lambda: {"like": 0.0, "dislike": 0.0, "fatigue": 0.0, "curious": 0.0, "count": 0})
        for entry in self._recent_taste_entries(watch_log, days=days):
            for signal in entry.get("preference_signals", []) or []:
                if not isinstance(signal, dict):
                    continue
                signal_type = str(signal.get("type") or "other")
                value = _one_line(signal.get("value"))
                polarity = str(signal.get("polarity") or "")
                try:
                    strength = max(0.0, min(1.0, float(signal.get("strength", 0))))
                except (TypeError, ValueError):
                    continue
                if value and polarity in {"like", "dislike", "fatigue", "curious"}:
                    item = grouped[(signal_type, value)]
                    try:
                        age = max(0, (datetime.now() - datetime.strptime(str(entry.get("time")), "%Y-%m-%d %H:%M")).total_seconds() / 86400)
                    except (TypeError, ValueError):
                        age = 0
                    item[polarity] += strength * (0.5 ** (age / half_life))
                    item["count"] += 1
        return sorted(
            grouped.items(),
            key=lambda pair: (
                max(pair[1]["like"], pair[1]["curious"], pair[1]["dislike"] + pair[1]["fatigue"]),
                pair[1]["count"],
            ),
            reverse=True,
        )

    @staticmethod
    def _signal_tendency(stats):
        positive = stats["like"] + stats["curious"] * 0.6
        if stats["dislike"] + stats["fatigue"] > positive:
            return "dislike"
        return "curious" if stats["curious"] > stats["like"] else "like"

    def _format_recent_preference_summary(
        self, watch_log=None, days=None, lifecycle_items=None
    ):
        """Summarize concrete, evidence-bearing signals without promoting them yet."""
        ranked = self._recent_signal_stats(watch_log, days)
        if lifecycle_items is None:
            lifecycle_items = self.preferences.cached()
        if not ranked and not lifecycle_items:
            return "- 暂无具体作品、人物、UP或主题信号，可以自由探索"
        lines = []
        for (signal_type, value), stats in ranked[:8]:
            tendency = {
                "dislike": "近期有些厌倦/不喜欢", "curious": "近期好奇", "like": "近期偏喜欢",
            }[self._signal_tendency(stats)]
            lines.append(
                f"- {signal_type}:{value}（{tendency}，证据{stats['count']}次）"
            )
        existing = {key for key, _stats in ranked}
        for item in lifecycle_items:
            signal_type = str(item.get("signal_type") or "other")
            value = re.sub(r"\s+", " ", str(item.get("value") or "")).strip()
            if not value or (signal_type, value) in existing:
                continue
            tendency = POLARITY_LABELS.get(str(item.get("polarity") or ""), "倾向不明")
            stage = STAGE_LABELS.get(str(item.get("stage") or ""), "候选")
            lines.append(
                f"- {signal_type}:{value}（{stage}{tendency}，证据{int(item.get('evidence_count', 0) or 0)}次）"
            )
            if len(lines) >= 8:
                break
        return "\n".join(lines)

    def interest_data(self, watch_log=None, lifecycle_items=None):
        """最近的口味和攒下来的偏好。``/bili兴趣`` 的文字和管理页都从这里出。"""
        window_days = self._taste_window_days()
        entries = self._recent_taste_entries(watch_log, days=window_days)
        up_scores, scored = defaultdict(list), 0
        for item in entries:
            try:
                score = float(item.get("score", 0) or 0)
            except (TypeError, ValueError):
                continue
            if not 1 <= score <= 10:
                continue
            scored += 1
            name = _one_line(item.get("up_name") or item.get("owner_name"))
            if name:
                up_scores[name].append(score)
        ups = [{"name": name, "count": len(scores), "average": sum(scores) / len(scores)} for name, scores in up_scores.items()]
        if lifecycle_items is None:
            lifecycle_items = self.preferences.cached()
        settled = [
            item for item in (lifecycle_items or [])
            if isinstance(item, dict) and str(item.get("value") or "").strip()
        ]
        searched = Counter()
        for item in entries:
            words = [_one_line(word)[:40] for word in item.get("search_keywords", []) or []]
            if str(item.get("source") or "") == "search":
                word = _one_line(item.get("source_detail"))[:40]
                words.append("" if word.lower() in {"search", "bilibili"} else word)
            searched.update(word for word in words if word)
        return {
            "window_days": window_days,
            "watched": len(entries),
            "scored": scored,
            "partitions": [
                {"name": item["tname"], "count": item["count"], "average": item["average"]}
                for item in sorted(
                    self._get_recent_taste_stats(entries, days=window_days),
                    key=lambda item: (item["average"], item["count"]), reverse=True,
                )[:6]
            ],
            "ups": sorted(ups, key=lambda item: (item["count"], item["average"]), reverse=True)[:6],
            "signals": [
                {
                    "type": TYPE_LABELS.get(signal_type, signal_type), "value": value,
                    "tendency": self._signal_tendency(stats), "count": stats["count"],
                }
                for (signal_type, value), stats in self._recent_signal_stats(entries, window_days)[:8]
            ],
            "settled": [
                {
                    "type": TYPE_LABELS.get(str(item.get("signal_type") or "other"), str(item.get("signal_type") or "other")),
                    "value": str(item.get("value") or "").strip()[:60],
                    "polarity": str(item.get("polarity") or ""),
                    "stage": str(item.get("stage") or ""),
                    "count": int(item.get("evidence_count", 0) or 0),
                    "weeks": int(item.get("active_weeks", 0) or 0),
                }
                for item in settled[:8]
            ],
            "searched": [{"word": word, "count": count} for word, count in searched.most_common(6)],
        }

    def _format_interest_report(self, watch_log=None, lifecycle_items=None):
        """Render recent video taste separately from evidence-backed preferences."""
        entries = self._recent_taste_entries(watch_log, days=self._taste_window_days())
        data = self.interest_data(entries, lifecycle_items)

        lines = ["🎯 BiliBot 视频兴趣", "━━━━━━━━━━━━"]
        lines.append(
            f"统计窗口：最近{data['window_days']}天｜看过{data['watched']}个｜"
            f"有效评分{data['scored']}个｜待评价{max(0, data['watched'] - data['scored'])}个"
        )

        lines.append("\n【近期分区口味】")
        for item in data["partitions"]:
            average = item["average"]
            tendency = "偏喜欢" if average >= 7 else "不太喜欢" if average <= 4 else "感觉一般"
            lines.append(f"  · {item['name']}：{item['count']}个，平均{average:.1f}/10（{tendency}）")
        if not data["partitions"]:
            lines.append("  暂无带分区的有效评分")

        lines.append("\n【近期 UP 样本】")
        for item in data["ups"]:
            sample = "，样本较少" if item["count"] == 1 else ""
            lines.append(f"  · {item['name']}：{item['count']}个，平均{item['average']:.1f}/10{sample}")
        if not data["ups"]:
            lines.append("  暂无可判断的 UP 评分样本")

        lines.append("\n【近期具体兴趣信号】")
        if any(isinstance(item.get("preference_signals"), list) and item.get("preference_signals") for item in entries):
            recent_summary = self._format_recent_preference_summary(
                entries, days=data["window_days"], lifecycle_items=[]
            )
            lines.extend(
                "  · " + line[2:] if line.startswith("- ") else "  " + line
                for line in recent_summary.splitlines()
            )
        else:
            lines.append("  暂无；新版会从之后完成的视频评价中逐步积累")

        lines.append("\n【已沉淀偏好】")
        for item in data["settled"]:
            week_note = f"，跨{item['weeks']}周" if item["weeks"] else ""
            lines.append(
                f"  · [{STAGE_LABELS.get(item['stage'], '候选')}{POLARITY_LABELS.get(item['polarity'], '倾向不明')}] "
                f"{item['type']}：{item['value']}（证据{item['count']}次{week_note}）"
            )
        if not data["settled"]:
            lines.append("  尚未形成；单次观看不会直接写成稳定兴趣")

        lines.append("\n【最近探索方向】")
        lines.append(
            "  " + "、".join(
                f"{item['word']}×{item['count']}" if item["count"] > 1 else item["word"] for item in data["searched"]
            ) if data["searched"] else "  暂无明确搜索词"
        )

        lines.append(
            "\n说明：近期口味是观察样本；同一信号反复出现才会进入近期偏好，"
            "连续跨周后才会成为稳定偏好。"
        )
        return "\n".join(lines)

    def _get_taste_tids(self, min_score=7, min_count=2):
        """从最近一周高分视频中提取偏好分区 tid 列表（按加权得分排序）。

        返回 list[int]，最多10个。空列表表示口味数据不足。
        """
        watch_log = self.activity_logs.watch.recent()
        tname_map = self.video_pools._build_tname_to_tid_map()
        tid_count = {}
        tid_score_sum = {}
        for item in self._get_recent_taste_stats(watch_log):
            tid = tname_map.get(item["tname"])
            high_scores = [score for score in item["scores"] if score >= min_score]
            if tid and high_scores:
                tid_count[tid] = len(high_scores)
                tid_score_sum[tid] = sum(high_scores)
        # 过滤：至少出现 min_count 次的分区才算稳定偏好
        qualified = {tid: cnt for tid, cnt in tid_count.items() if cnt >= min_count}
        if not qualified:
            return []
        # 加权排序：次数 × 平均分
        ranked = sorted(
            qualified.keys(),
            key=lambda t: qualified[t] * (tid_score_sum[t] / qualified[t]),
            reverse=True,
        )
        result = ranked[:10]
        for item in self.preferences.cached():
            if item.get("signal_type") != "partition":
                continue
            if item.get("polarity") not in {"like", "curious"}:
                continue
            if item.get("stage") not in {"recent", "stable"}:
                continue
            tid = tname_map.get(str(item.get("value") or "").strip())
            if tid and tid not in result:
                result.append(tid)
            if len(result) >= 10:
                break
        logger.info(
            f"[BiliBot] 🎯 口味偏好TID: {result}（最近{self._taste_window_days()}天）"
        )
        return result
