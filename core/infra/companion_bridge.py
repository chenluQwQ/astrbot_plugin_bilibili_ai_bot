"""Optional zero-hard-dependency discovery bridge (``companion.bilibot-bridge.v1``).

Discovers sibling AstrBot plugins exclusively through AstrBot's public
``context.get_registered_star`` / ``context.get_all_stars`` API and public
extension facades (duck typing, bounded timeouts, strict privacy sanitization).

When no companion, external memory, or illustration plugin is installed or
enabled, every method degrades to a silent no-op and standalone BiliBot runs
identically without warnings or extra cost.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import inspect
import os
import shutil
import time
from typing import Any

from astrbot.api import logger

from ..config import TEMP_IMAGE_DIR
from .host_view import HostView

BRIDGE_SCHEMA = "companion.bilibot-bridge.v1"
STATUS_SCHEMA = "companion.provider-status.v1"
ACTIVITY_SCHEMA = "companion.external-activity.v1"
ACTIVITY_REGISTRY_ATTR = "_private_companion_activity_providers"
SOURCE_SURFACE = "bilibili"

COMPANION_PLUGIN_ID = "astrbot_plugin_private_companion"
MEMORY_PLUGIN_ID = "astrbot_plugin_memory_companion"
MEMORY_PLUGIN_IDS = ("astrbot_plugin_memory_companion", "MemoryCompanion")
NAI_PLUGIN_ID = "astrbot_plugin_nai_image"

_PROJECTION_TTL_SECONDS = 60.0
_BRIDGE_TIMEOUT_SECONDS = 3.0
_MAX_SYNCED_IDS = 512

# 外部角色情绪枚举 -> BiliBot 既有 5 档心情（与 core/domain/mood.py 保持一致）
_MOOD_MAP: dict[str, tuple[str, str]] = {
    "happy": ("☀️ 心情不错", "语气稍微轻快一点。"),
    "joy": ("☀️ 心情不错", "语气稍微轻快一点。"),
    "cheerful": ("☀️ 心情不错", "语气稍微轻快一点。"),
    "excited": ("☀️ 心情不错", "语气稍微轻快一点。"),
    "calm": ("🌙 平静如常", "按正常性格回复。"),
    "neutral": ("🌙 平静如常", "按正常性格回复。"),
    "relaxed": ("🌙 平静如常", "按正常性格回复。"),
    "quiet": ("🌧️ 有点安静", "话少一点。"),
    "sad": ("🌧️ 有点安静", "话少一点。"),
    "melancholy": ("🌧️ 有点安静", "话少一点。"),
    "low": ("🌧️ 有点安静", "话少一点。"),
    "playful": ("😏 有点皮", "偶尔多一点调侃。"),
    "teasing": ("😏 有点皮", "偶尔多一点调侃。"),
    "tired": ("🧊 懒得废话", "回复更简洁。"),
    "annoyed": ("🧊 懒得废话", "回复更简洁。"),
    "busy": ("🧊 懒得废话", "回复更简洁。"),
}


def _bounded_str(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _optional_hour(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 23 else None


def sanitize_public_role_projection(raw: Any) -> dict[str, Any] | None:
    """Validate and bound a read-only public role projection from a companion host.

    Strictly whitelists only public, non-private fields; private chat transcripts,
    user identifiers, and secrets are never accepted or forwarded.
    """
    if not isinstance(raw, dict):
        return None
    mood_raw = str(raw.get("mood") or raw.get("mood_code") or "").strip().lower()
    mood_pair = _MOOD_MAP.get(mood_raw)
    result = {
        "schema": BRIDGE_SCHEMA,
        "role_name": _bounded_str(raw.get("role_name") or raw.get("name"), 60),
        "persona_summary": _bounded_str(raw.get("persona_summary") or raw.get("public_persona"), 1200),
        "speaking_style": _bounded_str(raw.get("speaking_style") or raw.get("public_style"), 400),
        "location_brief": _bounded_str(raw.get("location_brief") or raw.get("weather_brief"), 120),
        "mood_code": mood_raw if mood_pair else "",
        "mood_pair": mood_pair,
        "is_sleeping": _optional_bool(raw.get("is_sleeping")),
        "is_busy": _optional_bool(raw.get("is_busy")),
        "dnd_active": _optional_bool(raw.get("dnd_active")),
        "timezone": _bounded_str(raw.get("timezone"), 64),
        "sleep_start": _optional_hour(raw.get("sleep_start")),
        "sleep_end": _optional_hour(raw.get("sleep_end")),
    }
    has_signal = any(
        result[key] not in ("", None)
        for key in ("persona_summary", "speaking_style", "location_brief", "mood_pair", "is_sleeping", "is_busy", "dnd_active")
    )
    return result if has_signal else None


async def _invoke_bounded(fn, *args, timeout: float = _BRIDGE_TIMEOUT_SECONDS, **kwargs):
    value = fn(*args, **kwargs)
    if inspect.isawaitable(value):
        return await asyncio.wait_for(value, timeout=timeout)
    return value


class CompanionBridge(HostView):
    """Optional ecosystem bridge for companion, external memory, and illustration plugins."""

    HOST_API = frozenset({"context", "settings"})

    def __init__(self, host):
        super().__init__(host)
        self._projection_cache: dict[str, Any] | None = None
        self._projection_cached_at: float = 0.0
        self._activity_registrations: list[str] = []
        self._activity_registry: Any = None
        self._synced_event_ids: list[str] = []
        self._synced_event_set: set[str] = set()

    # ── 配置开关 ──
    def enabled(self) -> bool:
        try:
            return bool(self.settings.get("ENABLE_COMPANION_BRIDGE"))
        except Exception:
            return False

    def _flag(self, key: str, default: bool = False) -> bool:
        if not self.enabled():
            return False
        try:
            value = self.settings.get(key)
            return default if value is None else bool(value)
        except Exception:
            return default

    # ── 零硬依赖鸭子发现 ──
    def _discover_star_instance(self, plugin_ids: str | tuple[str, ...]):
        aliases = (plugin_ids,) if isinstance(plugin_ids, str) else tuple(plugin_ids)
        try:
            ctx = self.context
        except AttributeError:
            return None
        if ctx is None:
            return None
        getter = getattr(ctx, "get_registered_star", None)
        if callable(getter):
            for alias in aliases:
                try:
                    star = getter(alias)
                    if star is not None and getattr(star, "activated", True) is not False:
                        return getattr(star, "star_cls", None) or star
                except Exception:
                    pass
        all_stars = getattr(ctx, "get_all_stars", None)
        if callable(all_stars):
            alias_set = set(aliases)
            try:
                for star in all_stars() or ():
                    name = str(getattr(star, "name", "") or "")
                    if name not in alias_set:
                        continue
                    if getattr(star, "activated", True) is False:
                        continue
                    return getattr(star, "star_cls", None) or star
            except Exception:
                pass
        return None

    def _companion_api(self):
        plugin = self._discover_star_instance(COMPANION_PLUGIN_ID)
        if plugin is None:
            return None
        return getattr(plugin, "extension_api", None)

    def _memory_host(self):
        return self._discover_star_instance(MEMORY_PLUGIN_IDS)

    def _image_api(self):
        plugin = self._discover_star_instance(NAI_PLUGIN_ID)
        if plugin is None:
            return None
        return getattr(plugin, "extension_api", None)

    def is_companion_active(self) -> bool:
        """Whether an active companion plugin is loaded in AstrBot (read-only check)."""
        return self._discover_star_instance(COMPANION_PLUGIN_ID) is not None

    # ── 1. 私聊 B站链接 stop_event 策略 ──
    def should_stop_private_share_event(self) -> bool:
        """Decide whether private-chat share handling should call ``event.stop_event()``.

        - ``always``: always stop propagation (legacy standalone behavior)
        - ``never``: never stop propagation
        - ``auto`` (default): do not hijack replies when companion plugin is active;
          stop propagation when running standalone.
        """
        try:
            mode = str(self.settings.get("BILI_SHARE_PRIVATE_STOP_EVENT") or "auto").strip().lower()
        except Exception:
            mode = "auto"
        if mode == "always":
            return True
        if mode == "never":
            return False
        return not self.is_companion_active()

    # ── 2. 只读人设 / 心情 / 作息投影 ──
    def invalidate_projection(self) -> None:
        self._projection_cache = None
        self._projection_cached_at = 0.0

    def cached_role_projection(self) -> dict[str, Any] | None:
        if not self.enabled():
            return None
        if self._projection_cache is not None and (time.monotonic() - self._projection_cached_at) <= _PROJECTION_TTL_SECONDS:
            return dict(self._projection_cache)
        # 同步轻量兜底：若对方提供了同步的 get_public_role_projection，直接拉一次。
        api = self._companion_api()
        method = getattr(api, "get_public_role_projection", None) if api is not None else None
        if not callable(method) or inspect.iscoroutinefunction(method):
            return dict(self._projection_cache) if self._projection_cache is not None else None
        try:
            raw = method()
            if inspect.isawaitable(raw):
                if inspect.iscoroutine(raw):
                    raw.close()
                return dict(self._projection_cache) if self._projection_cache is not None else None
            clean = sanitize_public_role_projection(raw)
            self._projection_cache = clean
            self._projection_cached_at = time.monotonic()
            return dict(clean) if clean is not None else None
        except Exception as exc:
            logger.debug(f"[BiliBot] 同步读取外部陪伴投影失败（忽略）: {exc}")
            return None

    async def refresh_role_projection(self, *, force: bool = False) -> dict[str, Any] | None:
        if not self.enabled():
            self.invalidate_projection()
            return None
        if (
            not force
            and self._projection_cache is not None
            and (time.monotonic() - self._projection_cached_at) <= _PROJECTION_TTL_SECONDS
        ):
            return dict(self._projection_cache)
        api = self._companion_api()
        method = getattr(api, "get_public_role_projection", None) if api is not None else None
        if not callable(method):
            self._projection_cache = None
            self._projection_cached_at = time.monotonic()
            return None
        try:
            raw = await _invoke_bounded(method)
            clean = sanitize_public_role_projection(raw)
            self._projection_cache = clean
            self._projection_cached_at = time.monotonic()
            return dict(clean) if clean is not None else None
        except Exception as exc:
            logger.debug(f"[BiliBot] 读取外部陪伴投影失败（已回退独立逻辑）: {exc}")
            return dict(self._projection_cache) if self._projection_cache is not None else None

    def synced_mood(self) -> tuple[str, str] | None:
        """Read-only mood override when companion persona/mood sync is active."""
        if not self._flag("COMPANION_SYNC_PERSONA_MOOD", True):
            return None
        proj = self.cached_role_projection()
        if not proj:
            return None
        return proj.get("mood_pair")

    def synced_asleep(self) -> bool | None:
        """Read-only rest/sleep override when companion schedule sync is active."""
        if not self._flag("COMPANION_FOLLOW_REST_SCHEDULE", True):
            return None
        proj = self.cached_role_projection()
        if not proj:
            return None
        if proj.get("is_sleeping") is True or proj.get("is_busy") is True:
            return True
        if proj.get("is_sleeping") is False:
            return False
        return None

    async def persona_projection_block(self) -> str:
        """Build a bounded read-only public persona/status block for Bilibili prompts."""
        if not self._flag("COMPANION_SYNC_PERSONA_MOOD", True):
            return ""
        proj = await self.refresh_role_projection()
        if not proj:
            return ""
        lines = []
        if proj.get("persona_summary"):
            lines.append(f"公开角色设定：{proj['persona_summary']}")
        if proj.get("speaking_style"):
            lines.append(f"公开说话方式：{proj['speaking_style']}")
        if proj.get("location_brief"):
            lines.append(f"当前公开状态：{proj['location_brief']}")
        if not lines:
            return ""
        return "【陪伴角色公开状态投影（只读，不含私聊隐私）】\n" + "\n".join(lines)

    # ── 3. ExternalActivity 注册与回执 ──
    @staticmethod
    def build_activity_receipt(state: str, summary: str, items: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
        """Construct a strict ``companion.external-activity.v1`` receipt payload."""
        safe_state = state if state in ("completed", "failed", "cancelled") else "failed"
        safe_summary = _bounded_str(summary, 4000) or "B站活动已结束。"
        safe_items = [_bounded_str(item, 500) for item in list(items or ())[:20] if _bounded_str(item, 500)]
        return {
            "schema": ACTIVITY_SCHEMA,
            "state": safe_state,
            "summary": safe_summary,
            "items": safe_items,
        }

    def register_external_activities(self, plugin: Any, *, run_proactive, run_bangumi, is_ready) -> list[str]:
        """Register bounded BiliBot activities into companion's ExternalActivityProviderRegistry if present."""
        self.unregister_external_activities()
        if not self._flag("COMPANION_REGISTER_ACTIVITIES", True):
            return []
        try:
            ctx = self.context
        except AttributeError:
            return []
        registry = getattr(ctx, ACTIVITY_REGISTRY_ATTR, None) if ctx is not None else None
        if registry is None or not callable(getattr(registry, "register", None)):
            return []
        specs = (
            ("bilibot.proactive_browse", "逛B站看视频", 3, 15, 180.0, run_proactive),
            ("bilibot.bangumi", "在B站追番", 5, 20, 180.0, run_bangumi),
        )
        registered: list[str] = []
        for provider_id, display_name, min_m, max_m, timeout_s, handler in specs:
            if not callable(handler):
                continue
            try:
                reg_id = registry.register(
                    provider_id,
                    plugin=plugin,
                    execute=handler,
                    display_name=display_name,
                    purpose="life",
                    min_minutes=min_m,
                    max_minutes=max_m,
                    timeout_seconds=timeout_s,
                    is_active=is_ready,
                )
                if reg_id:
                    registered.append(str(reg_id))
            except Exception as exc:
                logger.debug(f"[BiliBot] 注册外部活动 {provider_id} 跳过: {exc}")
        self._activity_registrations = registered
        self._activity_registry = registry if registered else None
        if registered:
            logger.info(f"[BiliBot] 已向陪伴调度注册 {len(registered)} 项可选外部活动")
        return list(registered)

    def needs_activity_registration(self) -> bool:
        """Whether external activities should be registered (e.g. after late companion load)."""
        if not self._flag("COMPANION_REGISTER_ACTIVITIES", True):
            return False
        try:
            ctx = self.context
        except AttributeError:
            return False
        registry = getattr(ctx, ACTIVITY_REGISTRY_ATTR, None) if ctx is not None else None
        if registry is None or not callable(getattr(registry, "register", None)):
            return False
        return not self._activity_registrations or self._activity_registry is not registry

    def unregister_external_activities(self) -> int:
        if not self._activity_registrations:
            self._activity_registry = None
            return 0
        registry = self._activity_registry
        if registry is None:
            try:
                ctx = self.context
            except AttributeError:
                ctx = None
            registry = getattr(ctx, ACTIVITY_REGISTRY_ATTR, None) if ctx is not None else None
        unregister = getattr(registry, "unregister", None) if registry is not None else None
        removed = 0
        for reg_id in list(self._activity_registrations):
            if callable(unregister):
                try:
                    if unregister(reg_id):
                        removed += 1
                except Exception:
                    pass
        self._activity_registrations.clear()
        self._activity_registry = None
        return removed

    # ── 4. 陪伴通道协同主动分享 / 转告 ──
    async def coordinate_owner_share(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Attempt to deliver a proactive video share or tell-owner note via companion.

        Returns:
            ``{"handled": bool, "deferred": bool, "reason": str}``:
            - ``handled=True``: companion accepted delivery into its ledger; caller must NOT duplicate QQ send.
            - ``deferred=True``: companion DND/sleep is active; caller should skip raw QQ interruption.
            - ``handled=False, deferred=False``: companion unavailable or asked caller to fall back to standalone QQ send.
        """
        if not self._flag("COMPANION_COORDINATE_SHARE", True):
            return {"handled": False, "deferred": False, "reason": "disabled"}
        api = self._companion_api()
        if api is None:
            return {"handled": False, "deferred": False, "reason": "unavailable"}
        proj = await self.refresh_role_projection()
        if proj and (proj.get("dnd_active") is True or proj.get("is_sleeping") is True):
            logger.info("[BiliBot] 陪伴侧当前处于勿扰/睡眠时段，本次主动分享已顺延")
            return {"handled": False, "deferred": True, "reason": "dnd"}
        submit = getattr(api, "submit_proactive_share_candidate", None)
        if not callable(submit):
            return {"handled": False, "deferred": False, "reason": "unsupported"}
        body = {
            "schema": BRIDGE_SCHEMA,
            "source_surface": SOURCE_SURFACE,
            **dict(payload or {}),
        }
        try:
            resp = await _invoke_bounded(submit, body)
        except Exception as exc:
            logger.debug(f"[BiliBot] 陪伴主动分享通道调用失败，回退独立发送: {exc}")
            return {"handled": False, "deferred": False, "reason": "error"}
        if isinstance(resp, dict):
            if resp.get("accepted") is True or resp.get("handled") is True:
                return {"handled": True, "deferred": False, "reason": str(resp.get("reason") or "accepted")}
            reason = str(resp.get("reason") or "").strip().lower()
            if reason in {"dnd", "sleeping", "quiet_hours", "duplicate"}:
                return {"handled": False, "deferred": True, "reason": reason}
        elif resp is True:
            return {"handled": True, "deferred": False, "reason": "accepted"}
        return {"handled": False, "deferred": False, "reason": "fallback"}

    # ── 5. 外部长期记忆同步 (source_surface="bilibili") ──
    def _remember_synced_id(self, event_id: str) -> bool:
        if event_id in self._synced_event_set:
            return False
        self._synced_event_set.add(event_id)
        self._synced_event_ids.append(event_id)
        if len(self._synced_event_ids) > _MAX_SYNCED_IDS:
            oldest = self._synced_event_ids.pop(0)
            self._synced_event_set.discard(oldest)
        return True

    async def sync_experience(
        self,
        kind: str,
        *,
        title: str = "",
        summary: str = "",
        score: float | None = None,
        mood: str = "",
        impression: str = "",
        review: str = "",
        bvid: str = "",
        season_id: str = "",
        ep_index: str = "",
        dynamic_id: str = "",
        occurred_at: str = "",
    ) -> dict[str, Any]:
        """Push one idempotent public Bilibili experience to an optional memory plugin."""
        if not self._flag("COMPANION_SYNC_MEMORY", True):
            return {"synced": False, "reason": "disabled"}
        host = self._memory_host()
        if host is None:
            return {"synced": False, "reason": "unavailable"}
        api = getattr(host, "extension_api", None)
        mem_bridge = getattr(host, "memory_companion", None)
        method = None
        method_name = ""
        for target in (api, mem_bridge, host):
            if target is None:
                continue
            for name in ("record_external_experience", "record_persona_life", "ingest_external_event"):
                candidate = getattr(target, name, None)
                if callable(candidate):
                    method = candidate
                    method_name = name
                    break
            if method is not None:
                break
        if method is None:
            return {"synced": False, "reason": "unsupported"}

        stamp = str(occurred_at or datetime.now().strftime("%Y-%m-%d %H:%M"))
        day = stamp[:10]
        if kind == "video_watch" and bvid:
            event_id = f"bili:watch:{bvid}:{day}"
        elif kind == "bangumi_watch" and season_id:
            event_id = f"bili:bangumi:{season_id}:{ep_index}:{day}"
        elif kind == "daily_summary":
            event_id = f"bili:daily_summary:{day}"
        else:
            ref = dynamic_id or bvid or hashlib.sha256(f"{kind}|{title}|{summary}".encode("utf-8")).hexdigest()[:12]
            event_id = f"bili:{kind}:{ref}:{day}"

        if not self._remember_synced_id(event_id):
            return {"synced": False, "reason": "duplicate", "external_event_id": event_id}

        payload = {
            "schema": BRIDGE_SCHEMA,
            "source_surface": SOURCE_SURFACE,
            "external_event_id": event_id,
            "kind": str(kind),
            "title": _bounded_str(title, 160),
            "summary": _bounded_str(summary, 400),
            "score": score,
            "mood": _bounded_str(mood, 40),
            "impression": _bounded_str(impression, 200),
            "review": _bounded_str(review, 300),
            "bvid": str(bvid or ""),
            "occurred_at": stamp,
            "metadata": {
                "source_surface": SOURCE_SURFACE,
                "external_event_id": event_id,
                "kind": str(kind),
                **({"bvid": str(bvid)} if bvid else {}),
            },
        }
        try:
            if method_name == "record_persona_life":
                parts = []
                if kind == "video_watch":
                    parts.append(f"在B站看了视频《{payload['title'] or bvid}》")
                elif kind == "bangumi_watch":
                    parts.append(f"在B站追番《{payload['title']}》")
                elif kind == "dynamic_post":
                    parts.append(f"在B站发了一条动态：{payload['summary'] or payload['title']}")
                elif kind == "daily_summary":
                    parts.append(f"今日B站生活小结：{payload['summary'] or payload['title']}")
                else:
                    parts.append(payload["title"] or payload["summary"] or f"B站活动（{kind}）")
                if score is not None:
                    parts.append(f"评分 {score}/10")
                if payload["mood"]:
                    parts.append(f"心情：{payload['mood']}")
                if payload["review"]:
                    parts.append(f"感想：{payload['review']}")
                elif kind not in {"dynamic_post", "daily_summary"} and payload["summary"]:
                    parts.append(payload["summary"])
                content_text = _bounded_str("；".join(p for p in parts if p), 600)
                await _invoke_bounded(
                    method,
                    content=content_text,
                    source_plugin="astrbot_plugin_bilibili_ai_bot",
                    memory_id=event_id,
                    occurred_at=stamp,
                    tags=[str(kind)],
                    metadata=payload["metadata"],
                )
            else:
                await _invoke_bounded(method, payload)
            return {"synced": True, "external_event_id": event_id}
        except Exception as exc:
            self._synced_event_set.discard(event_id)
            logger.debug(f"[BiliBot] 同步B站经历至外部记忆失败（不影响本地记录）: {exc}")
            return {"synced": False, "reason": "error", "external_event_id": event_id}

    # ── 6. 动态配图可选委托给外部生图插件 ──
    def can_delegate_image_gen(self, *, explicit_backend: bool = False) -> bool:
        if not explicit_backend and not self._flag("COMPANION_DELEGATE_IMAGE_GEN", False):
            return False
        api = self._image_api()
        return api is not None and callable(getattr(api, "generate_for_companion", None))

    async def delegate_image_generation(self, prompt: str, *, explicit_backend: bool = False) -> str | None:
        """Delegate dynamic illustration generation to an optional installed illustration plugin."""
        if not self.can_delegate_image_gen(explicit_backend=explicit_backend):
            return None
        api = self._image_api()
        generate = getattr(api, "generate_for_companion", None)
        if not callable(generate):
            return None
        req = {
            "prompt_text": str(prompt or "").strip(),
            "workflow_kind": "text2img",
            "source": "bilibili_dynamic",
            "character_source": "bilibot",
        }
        try:
            resp = await _invoke_bounded(generate, None, req, timeout=180.0)
        except Exception as exc:
            logger.warning(f"[BiliBot] 委托外部生图插件失败，将尝试回退独立配置: {exc}")
            return None
        if not isinstance(resp, dict) or not resp.get("handled"):
            return None
        src_path = str(resp.get("image_path") or "").strip()
        if not src_path or not os.path.isfile(src_path):
            return None
        os.makedirs(TEMP_IMAGE_DIR, exist_ok=True)
        ext = os.path.splitext(src_path)[1].lower() or ".png"
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            ext = ".png"
        dst_path = os.path.join(TEMP_IMAGE_DIR, f"dynamic_ext_{int(time.time() * 1000)}{ext}")
        shutil.copy2(src_path, dst_path)
        logger.info("[BiliBot] 🖼️ 已通过外部生图插件生成动态配图")
        return dst_path
