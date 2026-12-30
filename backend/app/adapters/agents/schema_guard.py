"""Schema Guard：从 Agent 输出文件 / 文本中提取 JSON 并按 Pydantic Schema 校验。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Type

from pydantic import BaseModel, ValidationError

FENCED_BLOCK_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def extract_json_candidates(text: str) -> list:
    candidates: list = []
    stripped = (text or "").strip()
    if not stripped:
        return candidates
    try:
        candidates.append(json.loads(stripped))
    except ValueError:
        pass
    for match in FENCED_BLOCK_RE.finditer(stripped):
        block = match.group(1).strip()
        try:
            candidates.append(json.loads(block))
        except ValueError:
            continue
    first = stripped.find("{")
    last = stripped.rfind("}")
    if first != -1 and last > first:
        snippet = stripped[first : last + 1]
        try:
            candidates.append(json.loads(snippet))
        except ValueError:
            pass
    return candidates


def _validate(model_cls: Type[BaseModel], value: Any) -> Tuple[Optional[BaseModel], Optional[str]]:
    if not isinstance(value, dict):
        return None, "顶层 JSON 必须是 object"
    try:
        return model_cls.model_validate(value), None
    except ValidationError as exc:
        return None, str(exc)


def parse_structured_output(
    workspace_dir: Optional[Path],
    output_text: str,
    model_cls: Type[BaseModel],
) -> Tuple[Optional[BaseModel], Optional[str]]:
    """优先读取 .ai-dev-flow/step_output.json，其次从文本输出中提取 JSON 并校验。"""
    errors = []
    if workspace_dir is not None:
        output_file = Path(workspace_dir) / ".ai-dev-flow" / "step_output.json"
        if output_file.exists():
            try:
                raw = output_file.read_text(encoding="utf-8")
                value = json.loads(raw)
                model, err = _validate(model_cls, value)
                if model is not None:
                    return model, None
                errors.append(f"step_output.json 校验失败: {err}")
            except (OSError, ValueError) as exc:
                errors.append(f"step_output.json 无法解析: {exc}")

    candidates = extract_json_candidates(output_text)
    if not candidates:
        errors.append("未在 Agent 输出中找到合法 JSON 内容")
    for candidate in candidates:
        model, err = _validate(model_cls, candidate)
        if model is not None:
            return model, None
        errors.append(f"JSON 校验失败: {err}")

    return None, "; ".join(errors) if errors else "未知格式化错误"


def clear_step_output_file(workspace_dir: Path) -> None:
    output_file = Path(workspace_dir) / ".ai-dev-flow" / "step_output.json"
    try:
        if output_file.exists():
            output_file.unlink()
    except OSError:
        pass
