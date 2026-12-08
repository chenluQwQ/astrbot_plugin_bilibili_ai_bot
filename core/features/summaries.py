"""日总结和周总结：到点 → 整理材料 → 数据版直接拼 / 日记版问模型 → 画图 → 投递 → 存档。"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from astrbot.api import logger

from ..infra.host_view import HostView
from ._summary_text import build_data_report, diary_material, diary_prompt, has_activity, period_label, summary_style


@dataclass(frozen=True)
class _Delivery:
    """日总结和周总结投递时的全部差别。"""

    name: str
    mode_key: str
    umo_keys: tuple
    qq_title: str
    dynamic_image_text: str
    log_flag: str


WEEKLY_DELIVERY = _Delivery(
    name="周总结", mode_key="WEEKLY_SUMMARY_MODE", umo_keys=("WEEKLY_SUMMARY_QQ_UMO", "OWNER_QQ_UMO", "ABUSE_ALERT_QQ_UMO"),
    qq_title="📅 本周B站生活周报", dynamic_image_text="📅 这周的B站生活周报来啦，整理成图片存档一下。", log_flag="weekly",
)
DAILY_DELIVERY = _Delivery(
    name="日总结", mode_key="DAILY_SUMMARY_MODE",
    umo_keys=("DAILY_SUMMARY_QQ_UMO", "OWNER_QQ_UMO", "WEEKLY_SUMMARY_QQ_UMO", "ABUSE_ALERT_QQ_UMO"),
    qq_title="今日B站生活小结", dynamic_image_text="今天的B站生活小结，留个轻量存档。", log_flag="daily_summary",
)


class Summaries(HostView):
    HOST_API = frozenset({"activity_digest", "bili_dynamics", "context", "dynamic_log", "dynamic_post", "layered_runtime", "models", "settings", "summary_archive", "summary_image"})

    async def _persist_cycle_summary(self, kind, period_key, structured, text, delivered):
        layered = getattr(self, "layered_runtime", None)
        db = getattr(layered, "db", None)
        if db is None or not getattr(layered, "is_open", False):
            return
        await db.execute(
            "INSERT INTO cycle_summaries(kind,period_key,stats,text,delivered,created_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(kind,period_key) DO UPDATE SET "
            "stats=excluded.stats,text=excluded.text,delivered=excluded.delivered,"
            "created_at=excluded.created_at",
            (
                str(kind), str(period_key), json.dumps(structured or {}, ensure_ascii=False),
                str(text or ""), json.dumps(delivered or [], ensure_ascii=False), time.time(),
            ),
        )

    async def _generate_weekly_summary(self):
        """生成周总结文本，失败返回 None。"""
        data = self.activity_digest._collect_weekly_data()
        if not has_activity(data):
            logger.info("[BiliBot] 📅 这周没有任何活动记录，跳过周总结")
            return None

        lifecycle = await self.activity_digest._sync_preference_lifecycle(data)
        preference_state = lifecycle.get("current", []) if isinstance(lifecycle, dict) else []
        daily_structures = self.activity_digest._daily_structures_for_week(data, preference_state)
        if not daily_structures:
            daily_structures = [self.activity_digest._build_structured_activity_summary(
                data,
                period_key=datetime.now().strftime("%Y-%m-%d"),
                preferences=preference_state,
                feedback=[],
            )]
        feedback = await self.activity_digest._feedback_summary(7)
        weekly_structured = self.activity_digest._build_structured_activity_summary(
            data,
            period_key=datetime.now().strftime("%G-W%V"),
            preferences=preference_state,
            feedback=feedback,
        )
        weekly_structured["preference_changes"] = [
            {
                "type": str(item.get("signal_type") or "other"),
                "value": self.activity_digest._weekly_excerpt(item.get("value"), 60),
                "tendency": self.activity_digest._preference_label(item),
                "action": str(item.get("lifecycle_action") or "retained"),
            }
            for item in (lifecycle.get("changes", []) if isinstance(lifecycle, dict) else [])[:20]
        ]
        weekly_structured["daily_summaries"] = daily_structures
        self._last_weekly_structured_summary = weekly_structured

        if summary_style(self.settings, "weekly") == "data":
            return build_data_report("weekly", data, weekly_structured["preference_changes"])

        prompt = diary_prompt("weekly", diary_material(data), summary_style(self.settings, "weekly"), self.settings.get("OWNER_NAME"))
        custom_inst = str(self.settings.get("CUSTOM_WEEKLY_INSTRUCTION") or "").strip()
        if custom_inst:
            prompt += f"\n【管理员补充提示词】{custom_inst[:1000]}"

        summary = await getattr(self.models, "_summary_llm_call", self.models._llm_call)(
            prompt, system_prompt=await self.models._get_system_prompt(), max_tokens=800
        )
        return (summary or "").strip() or None

    def _append_image_to_chain(self, chain, image_path):
        from astrbot.api.message_components import Image as MsgImage
        img = MsgImage.fromFileSystem(image_path)
        if hasattr(chain, "chain"):
            chain.chain.append(img)
            return chain
        if hasattr(chain, "append"):
            chain.append(img)
            return chain
        return None

    async def _deliver_weekly_summary(self, summary, image_path=None):
        return await self._deliver(WEEKLY_DELIVERY, summary, image_path)

    async def _deliver_daily_summary(self, summary, image_path=None):
        return await self._deliver(DAILY_DELIVERY, summary, image_path)

    async def _deliver(self, plan, summary, image_path):
        """按配置投递，返回投递结果描述列表。日总结和周总结的差别都在 ``plan`` 里。"""
        mode = str(self.settings.get(plan.mode_key) or "archive").lower().strip()
        results = []
        if mode in ("qq", "both"):
            await self._deliver_qq(plan, summary, image_path, results)
        if mode in ("dynamic", "both"):
            await self._deliver_dynamic(plan, summary, image_path, results)
        return results

    async def _deliver_qq(self, plan, summary, image_path, results):
        umo = next((u for u in (str(self.settings.get(k) or "").strip() for k in plan.umo_keys) if u), "")
        if not umo:
            logger.warning(f"[BiliBot] {plan.name}模式包含qq但未配置UMO")
            return
        # 先完整构建消息，再只发送一次。发送异常可能已经投递，不能再退回文本重发。
        from astrbot.api.event import MessageChain
        has_image = False
        try:
            chain = MessageChain().message(summary)
            if image_path:
                image_chain = self._append_image_to_chain(MessageChain().message(plan.qq_title), image_path)
                if image_chain is not None:
                    chain, has_image = image_chain, True
        except Exception as exc:
            logger.warning(f"[BiliBot] {plan.name}QQ图片消息构建失败，尚未发送，改用文本: {exc}")
            chain = MessageChain().message(summary)
        try:
            await self.context.send_message(umo, chain)
        except Exception as exc:
            results.append("QQ私信结果未知")
            logger.warning(f"[BiliBot] {plan.name}QQ私信结果未知，不自动重发: {exc}")
        else:
            results.append("QQ私信图片" if has_image else "QQ私信")
            logger.info(f"[BiliBot] {plan.name}已通过QQ私信发送")

    async def _deliver_dynamic(self, plan, summary, image_path, results):
        try:
            dynamic_text = summary
            outcome = None
            image_state, post_state = {"sent": False}, {}
            if image_path:
                img_info = await self.bili_dynamics._upload_image_to_bilibili(image_path)
                if img_info:
                    dynamic_text = plan.dynamic_image_text
                    outcome = await self.dynamic_post.queue_post(
                        dynamic_text,
                        lambda: self.bili_dynamics._post_dynamic_with_image(dynamic_text, img_info, image_state, post_state),
                        with_outcome=True,
                    )
            # 只有尚未发起动态写请求时才可改发纯文字。失败/未知都不能再换 key 重发。
            if outcome is None:
                outcome = await self.dynamic_post.queue_post(
                    summary, lambda: self.bili_dynamics._post_dynamic_text(summary, post_state), with_outcome=True
                )
            has_image = bool(outcome.success and image_state.get("sent"))
            if outcome.state == "unknown":
                results.append("B站动态结果未知")
                logger.warning(f"[BiliBot] {plan.name}动态结果未知，不自动改发纯文字")
            elif outcome.success:
                results.append("B站动态图片" if has_image else "B站动态")
                self.dynamic_log.record({
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "text": dynamic_text, "has_image": has_image, plan.log_flag: True,
                    "image_path": image_path if has_image else "",
                    **({"posted_id": post_state["id"]} if post_state.get("id") else {}),
                })
                logger.info(f"[BiliBot] {plan.name}已发布为B站动态")
            else:
                logger.warning(f"[BiliBot] {plan.name}动态被明确拒绝，未继续重发")
        except Exception as exc:
            logger.warning(f"[BiliBot] {plan.name}动态发布失败: {exc}")

    async def _generate_daily_summary(self):
        """Generate a compact daily Bilibili-life recap from today's real records."""
        data = self.activity_digest._collect_weekly_data(days=1)
        lifecycle = await self.activity_digest._sync_preference_lifecycle(data)
        feedback = await self.activity_digest._feedback_summary(1)
        structured = self.activity_digest._build_structured_activity_summary(
            data,
            period_key=datetime.now().strftime("%Y-%m-%d"),
            preferences=lifecycle.get("current", []) if isinstance(lifecycle, dict) else [],
            feedback=feedback,
        )
        self._last_daily_structured_summary = structured
        if not has_activity(data):
            logger.info("[BiliBot] 今日没有活动记录，跳过日总结正文生成")
            return None
        if summary_style(self.settings, "daily") == "data":
            return build_data_report("daily", data)
        prompt = diary_prompt("daily", diary_material(data), summary_style(self.settings, "daily"), self.settings.get("OWNER_NAME"))
        custom = str(self.settings.get("CUSTOM_DAILY_INSTRUCTION") or "").strip()
        if custom:
            prompt += f"\n【管理员补充提示词】{custom[:1000]}"
        summary = await getattr(self.models, "_summary_llm_call", self.models._llm_call)(prompt, system_prompt=await self.models._get_system_prompt(), max_tokens=500)
        return (summary or "").strip() or None


    async def _maybe_daily_summary(self):
        if not self.settings.get("ENABLE_DAILY_SUMMARY") or self.summary_archive._daily_summary_done_today():
            return
        try:
            target_hour = int(self.settings.get("DAILY_SUMMARY_HOUR")) % 24
        except (ValueError, TypeError):
            target_hour = 3
        if datetime.now().hour != target_hour:
            return
        await self.run_daily_summary()

    async def run_daily_summary(self):
        logger.info("[BiliBot] 开始生成日总结...")
        try:
            summary = await self._generate_daily_summary()
        except Exception as exc:
            logger.error(f"[BiliBot] 日总结生成异常: {exc}")
            return None, [], None
        structured = getattr(self, "_last_daily_structured_summary", {})
        period_key = datetime.now().strftime("%Y-%m-%d")
        if not summary:
            placeholder = "（今日无可总结活动）"
            self.summary_archive._save_daily_summary_record(placeholder, [], "", structured)
            await self._persist_cycle_summary("daily", period_key, structured, placeholder, [])
            return None, [], None
        image_path = self.summary_image._render_weekly_summary_image(summary, report_kind="daily", date_text=period_label("daily")) if self.settings.get("DAILY_SUMMARY_RENDER_IMAGE") else None
        delivered = await self._deliver_daily_summary(summary, image_path=image_path)
        self.summary_archive._save_daily_summary_record(summary, delivered, image_path or "", structured)
        await self._persist_cycle_summary("daily", period_key, structured, summary, delivered)
        logger.info(f"[BiliBot] 日总结完成，投递：{delivered or ['仅存档']}")
        return summary, delivered, image_path

    async def _maybe_weekly_summary(self):
        """主循环睡眠时段调用：到了周总结日且本周未生成则执行。"""
        if not self.settings.get("ENABLE_WEEKLY_SUMMARY"):
            return
        try:
            target_day = int(self.settings.get("WEEKLY_SUMMARY_DAY"))
        except (ValueError, TypeError):
            target_day = 6
        if datetime.now().weekday() != target_day % 7:
            return
        if self.summary_archive._weekly_summary_done_this_week():
            return
        await self.run_weekly_summary()

    async def run_weekly_summary(self):
        """生成并投递周总结（自动调度和手动命令共用）。返回 (summary, delivered)。"""
        logger.info("[BiliBot] 📅 开始生成周总结...")
        try:
            summary = await self._generate_weekly_summary()
        except Exception as e:
            logger.error(f"[BiliBot] 周总结生成异常: {e}")
            return None, [], None
        structured = getattr(self, "_last_weekly_structured_summary", {})
        period_key = datetime.now().strftime("%G-W%V")
        if not summary:
            # 没有活动也记录一下，避免同一周反复尝试
            placeholder = "（本周无活动，未生成）"
            self.summary_archive._save_weekly_summary_record(placeholder, [], "", structured)
            await self._persist_cycle_summary("weekly", period_key, structured, placeholder, [])
            return None, [], None
        image_path = self.summary_image._render_weekly_summary_image(summary, date_text=period_label("weekly")) if self.settings.get("WEEKLY_SUMMARY_RENDER_IMAGE") else None
        delivered = await self._deliver_weekly_summary(summary, image_path=image_path)
        self.summary_archive._save_weekly_summary_record(summary, delivered, image_path or "", structured)
        await self._persist_cycle_summary("weekly", period_key, structured, summary, delivered)
        logger.info(f"[BiliBot] 📅 周总结完成，投递：{delivered or ['仅存档']}")
        return summary, delivered, image_path
