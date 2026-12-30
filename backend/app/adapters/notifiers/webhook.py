"""通用 Webhook JSON POST 通知器。"""
from __future__ import annotations

from typing import Any, Dict

import httpx

from .base import BaseNotifier


class WebhookNotifier(BaseNotifier):
    async def send(self, payload: Dict[str, Any]) -> None:
        if not self.enabled:
            return
        url = str(self.config.get("url") or "")
        if not url:
            return
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(url, json=payload)
        except httpx.HTTPError:
            return
