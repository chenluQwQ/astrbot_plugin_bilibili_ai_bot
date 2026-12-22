"""发过的动态：活动日志的 ``dynamic`` 那种只由这里写。

周报、日报是固定投递，也记在这里，但不占最短间隔和每日条数；评论顺带转发出的动态（``comment_sync``）也一样。
"""
from __future__ import annotations

import hashlib
from datetime import datetime

from ..storage.activity_log import ActivityLog


def _not_counted(entry) -> bool:
    return bool(entry.get("weekly") or entry.get("daily_summary") or entry.get("comment_sync"))


class DynamicLog:
    def __init__(self, log: ActivityLog):
        self._log = log

    def entries(self) -> list:
        return self._log.recent()

    def recent_texts(self, count: int) -> list[str]:
        return [item.get("text", "") for item in self._log.recent()[-count:] if item.get("text")]

    def recent_posts(self, count: int) -> list:
        """最近几条算数的动态（不含周报、日报、评论同步），旧的在前。"""
        return [item for item in self._log.recent() if not _not_counted(item)][-count:]

    def posts_today(self) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        return sum(1 for item in self._log.on_day(today) if not _not_counted(item))

    def has_video(self, bvid: str) -> bool:
        return any(item.get("bvid") == bvid for item in self.entries())

    def has_key(self, key: str) -> bool:
        """池子里的想法（BV 号或 ``ep:`` 番剧集）发过没有；旧日志只有 ``bvid``。"""
        return bool(key) and any(key in (item.get("bvid"), item.get("idea_key")) for item in self.entries())

    def has_link(self, link: str) -> bool:
        """这个站外链接发过没有（同一条新闻，换个关键词或隔天再搜到，编号会变，链接不变）。"""
        link = str(link or "").rstrip("/")
        return bool(link) and any(str(item.get("link") or "").rstrip("/") == link for item in self.entries())

    def mentions(self, title: str) -> bool:
        """有没有哪条动态是为这个标题的视频、番剧发的，或正文里提到了它。日报、周报什么都提，不算。"""
        title = str(title or "").strip()
        return len(title) >= 2 and any(
            item.get("video_title") == title[:80] or (len(title) >= 4 and title in str(item.get("text") or ""))
            for item in self.entries() if not (item.get("weekly") or item.get("daily_summary")))

    def comparable_texts(self, count: int) -> list[str]:
        """查重用的最近几条正文；日报、周报把一天的事都说一遍，拿来比什么都像重复，不算。"""
        return [item["text"] for item in self.entries()
                if item.get("text") and not (item.get("weekly") or item.get("daily_summary"))][-count:]

    def festival_posted(self) -> bool:
        """今天的节日动态发过没有。"""
        today = datetime.now().strftime("%Y-%m-%d")
        return any(item.get("festival") for item in self._log.on_day(today))

    def days_since_last_post(self) -> int | None:
        """离最近一条算数的动态过了几天（今天发的是 0）；没发过返回 None。"""
        today = datetime.now().date()
        for item in reversed(self.entries()):
            if _not_counted(item):
                continue
            try:
                posted = datetime.strptime(str(item.get("time", ""))[:10], "%Y-%m-%d").date()
            except ValueError:
                continue
            # 未来日期（改时区或手改日志）不能让动态永久停摆。
            if (today - posted).days >= 0:
                return (today - posted).days
        return None

    def interval_passed(self, days: int) -> bool:
        since = self.days_since_last_post()
        return since is None or since >= days

    def record(self, entry: dict) -> None:
        self._log.append(entry)

    @staticmethod
    def entry_ref(entry: dict) -> str:
        """网页上指认一条动态用：有B站编号用编号，没有（旧记录、评论同步）用时间和正文。"""
        posted = str(entry.get("posted_id") or "")
        if posted:
            return posted
        digest = hashlib.sha256(str(entry.get("text") or "").encode("utf-8")).hexdigest()[:12]
        return f"{entry.get('time', '')}|{digest}"

    def find(self, day: str, ref: str) -> dict | None:
        return next((item for item in self._log.on_day(day) if self.entry_ref(item) == ref), None)

    def mark(self, day: str, ref: str, changes: dict) -> dict | None:
        """删动态后记结果（``delete_state``、补上查到的 ``posted_id``）；删掉的照样算发过，不影响条数和间隔。"""
        return self._log.update(day, lambda item: self.entry_ref(item) == ref, changes)
