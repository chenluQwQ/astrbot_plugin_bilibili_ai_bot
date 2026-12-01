"""Public companion-facing adapter exposed on ``BiliBiliBot.extension_api``.

Strictly follows ``companion.provider-status.v1`` (synchronous scalar metadata,
zero credentials, zero raw configs or private user data) and
``companion.bilibot-bridge.v1``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from ..infra.companion_bridge import BRIDGE_SCHEMA, STATUS_SCHEMA

PLUGIN_ID = "astrbot_plugin_bilibili_ai_bot"


class BiliBotCompanionExtensionAPI:
    """Read-only public status facade discovered by sibling companion plugins."""

    bridge_version = BRIDGE_SCHEMA
    status_schema = STATUS_SCHEMA

    def __init__(self, plugin: Any):
        self._plugin = plugin

    def companion_v2_status(self) -> dict[str, Any]:
        """Synchronous scalar status contract (``companion.provider-status.v1``).

        Never returns cookies, UIDs, paths, secrets, or user content.
        """
        try:
            enabled = bool(self._plugin.settings.get("ENABLE_COMPANION_BRIDGE"))
        except Exception:
            enabled = False
        try:
            has_cookie = bool(self._plugin.bili_http._has_cookie())
        except Exception:
            has_cookie = False
        running = bool(getattr(self._plugin, "_running", False))
        return {
            "schema": STATUS_SCHEMA,
            "plugin_id": PLUGIN_ID,
            "enabled": enabled,
            "runtime_ready": bool(running and has_cookie),
        }

    def activity_snapshot(self) -> dict[str, Any]:
        """Bounded, non-private activity summary for optional ecosystem health views."""
        today = datetime.now().strftime("%Y-%m-%d")
        logs = getattr(self._plugin, "activity_logs", None)
        now_doing = getattr(self._plugin, "now_doing", None)
        mood_obj = getattr(self._plugin, "mood", None)
        mood_label = ""
        if mood_obj is not None and callable(getattr(mood_obj, "today", None)):
            try:
                mood_label = str(mood_obj.today()[0] or "")[:40]
            except Exception:
                mood_label = ""
        doing_text = ""
        if now_doing is not None and callable(getattr(now_doing, "prompt", None)):
            try:
                doing_text = str(now_doing.prompt() or "")[:120]
            except Exception:
                doing_text = ""
        def _day_count(attr: str) -> int:
            log = getattr(logs, attr, None) if logs is not None else None
            on_day = getattr(log, "on_day", None)
            if not callable(on_day):
                return 0
            try:
                return len(on_day(today) or ())
            except Exception:
                return 0

        return {
            "schema": BRIDGE_SCHEMA,
            "plugin_id": PLUGIN_ID,
            "running": bool(getattr(self._plugin, "_running", False)),
            "mood": mood_label,
            "now_doing": doing_text,
            "today_videos": _day_count("watch"),
            "today_bangumi": _day_count("bangumi"),
            "today_dynamics": _day_count("dynamic"),
        }
