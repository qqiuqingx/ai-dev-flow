"""通知器分发：按全局设置并行触发所有已启用渠道，任何异常均不影响主流程。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from .base import BaseNotifier, build_notification_payload
from .macos import MacOSNotifier
from .smtp import SMTPNotifier
from .webhook import WebhookNotifier

__all__ = [
    "BaseNotifier",
    "MacOSNotifier",
    "SMTPNotifier",
    "WebhookNotifier",
    "NotifierDispatcher",
    "build_notification_payload",
]


class NotifierDispatcher:
    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        self.settings = settings or {}

    def _build_notifiers(self) -> List[BaseNotifier]:
        notifications = self.settings.get("notifications") or {}
        return [
            MacOSNotifier(notifications.get("macos_desktop") or {}),
            SMTPNotifier(notifications.get("smtp") or {}),
            WebhookNotifier(notifications.get("webhook") or {}),
        ]

    async def notify(
        self,
        run: Dict[str, Any],
        status: str,
        reason: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        payload = build_notification_payload(run, status, reason, extra)
        tasks = [
            notifier.send(payload)
            for notifier in self._build_notifiers()
            if notifier.enabled
        ]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)
