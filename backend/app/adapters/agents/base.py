"""Agent 适配器统一接口与运行结果。"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

if TYPE_CHECKING:
    from ...engine.log_store import LogSink


@dataclass
class AgentRunResult:
    ok: bool
    output_text: str = ""
    exit_code: int = 0
    message: str = ""
    tokens: Optional[int] = None
    timed_out: bool = False
    cancelled: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


class BaseAgentAdapter(ABC):
    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config or {}

    @abstractmethod
    async def run(
        self,
        *,
        prompt: str,
        workspace_dir: Path,
        output_schema: Optional[Dict[str, Any]],
        log_sink: LogSink,
        timeout_sec: int,
        cancel_event: asyncio.Event,
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> AgentRunResult:
        """执行一次 Agent 调用，实时写入 log_sink，返回结构化结果与元数据。

        ``on_metadata_update`` 可选：适配器在执行过程中推送最新元数据快照（同步或异步
        回调均可），用于在 step 结束前实时持久化到 run_steps.metrics。
        """
