"""Isolated BiliBot Extension API v1 host."""

from .companion_adapter import BiliBotCompanionExtensionAPI
from .dispatcher import ExtensionDispatcher
from .registry import ExtensionRegistry

__all__ = ["BiliBotCompanionExtensionAPI", "ExtensionDispatcher", "ExtensionRegistry"]
