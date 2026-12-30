"""SMTP 邮件通知（预留配置，填参数即用）。"""
from __future__ import annotations

import asyncio
import os
import smtplib
from email.message import EmailMessage
from typing import Any, Dict, List

from .base import BaseNotifier


class SMTPNotifier(BaseNotifier):
    async def send(self, payload: Dict[str, Any]) -> None:
        if not self.enabled:
            return
        host = str(self.config.get("host") or "")
        recipients: List[str] = [str(item) for item in (self.config.get("to") or [])]
        if not host or not recipients:
            return
        port = int(self.config.get("port") or 465)
        username = str(self.config.get("username") or "")
        password_env = str(self.config.get("password_env") or "SMTP_PASSWORD")
        password = os.environ.get(password_env, "")
        subject = f"[ai-dev-flow] {payload.get('source_key') or 'MANUAL'} {payload.get('status')}"
        body = str(payload.get("message") or "")
        try:
            await asyncio.to_thread(
                self._send_sync, host, port, username, password, recipients, subject, body
            )
        except Exception:
            return

    @staticmethod
    def _send_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        recipients: List[str],
        subject: str,
        body: str,
    ) -> None:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = username or "ai-dev-flow@localhost"
        message["To"] = ", ".join(recipients)
        message.set_content(body)
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=10)
        else:
            server = smtplib.SMTP(host, port, timeout=10)
            try:
                server.starttls()
            except Exception:
                pass
        try:
            if username:
                server.login(username, password)
            server.send_message(message)
        finally:
            try:
                server.quit()
            except Exception:
                pass
