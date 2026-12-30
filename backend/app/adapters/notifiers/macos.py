"""macOS 本地桌面通知（best-effort，非 macOS 或禁用时安全 no-op）。"""
from __future__ import annotations

import asyncio
import sys
from typing import Any, Dict

from .base import BaseNotifier


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


class MacOSNotifier(BaseNotifier):
    async def send(self, payload: Dict[str, Any]) -> None:
        if not self.enabled or sys.platform != "darwin":
            return
        title = _escape_applescript(
            f"ai-dev-flow · {payload.get('source_key') or 'MANUAL'} · {payload.get('status')}"
        )
        body = _escape_applescript(str(payload.get("message") or ""))[:400]
        script = f'display notification "{body}" with title "{title}"'
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript",
                "-e",
                script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except (FileNotFoundError, OSError, asyncio.TimeoutError):
            return
