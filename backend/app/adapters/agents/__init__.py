"""Agent 适配器注册表。"""
from __future__ import annotations

from typing import Any, Dict

from .base import AgentRunResult, BaseAgentAdapter
from .cli import CLIAdapter
from .openai_compat import OpenAICompatibleAdapter
from .orca import OrcaAdapter
from .schema_guard import clear_step_output_file, parse_structured_output

__all__ = [
    "AgentRunResult",
    "BaseAgentAdapter",
    "CLIAdapter",
    "OpenAICompatibleAdapter",
    "OrcaAdapter",
    "build_adapter",
    "parse_structured_output",
    "clear_step_output_file",
]


def build_adapter(adapter_type: str, config: Dict[str, Any]) -> BaseAgentAdapter:
    if adapter_type == "cli":
        return CLIAdapter(config)
    if adapter_type == "openai_api":
        return OpenAICompatibleAdapter(config)
    if adapter_type == "orca":
        return OrcaAdapter(config)
    raise ValueError(f"不支持的 adapter_type: {adapter_type}")
