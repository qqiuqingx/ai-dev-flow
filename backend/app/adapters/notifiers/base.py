"""通知器基类与统一通知载荷构造。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional


def build_notification_payload(
    run: Dict[str, Any],
    status: str,
    reason: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    source = run.get("source_key") or "MANUAL"
    risk = run.get("risk_score")
    risk_text = f", risk={risk}" if risk is not None else ""
    message = (
        f"[{source}] {run.get('title', '')} -> {status} "
        f"(iteration {run.get('iteration', 1)}{risk_text}): {reason}"
    )
    payload: Dict[str, Any] = {
        "run_id": run.get("id"),
        "source_key": run.get("source_key"),
        "title": run.get("title"),
        "status": status,
        "reason": reason,
        "iteration": run.get("iteration", 1),
        "risk_score": risk,
        "current_stage": run.get("current_stage"),
        "message": message,
    }
    if extra:
        payload["extra"] = extra
    return payload


class BaseNotifier(ABC):
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config or {}

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled"))

    @abstractmethod
    async def send(self, payload: Dict[str, Any]) -> None:
        """发送通知，异常由调用方吞掉并记录，确保不影响主流程。"""
