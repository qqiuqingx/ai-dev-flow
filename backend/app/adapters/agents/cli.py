"""CLI Agent 适配器：命令模板驱动，独立进程组，实时采集 stdout/stderr。

支持将 CLI Agent 的结构化事件流（AGY stream-json / Claude stream-json /
Codex --json）归一化后实时写入日志，并在无法识别时无缝回退为原始透传。
"""
from __future__ import annotations

import asyncio
import codecs
import json
import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from .base import AgentRunResult, BaseAgentAdapter
from ..process_utils import terminate_process_group

if TYPE_CHECKING:
    from ...engine.log_store import LogSink

STREAM_FORMATS = (
    "auto",
    "raw",
    "agy-stream-json",
    "claude-stream-json",
    "codex-jsonl",
)

STREAM_READ_LIMIT = 16 * 1024 * 1024
STREAM_READ_CHUNK = 64 * 1024
LONG_ARG_REDACT_LEN = 200
CLI_PROMPT_ARG_MAX_CHARS = 32_768
PROMPT_FALLBACK_REL_PATH = ".ai-dev-flow/step_prompt.md"


def _summarize_value(value: Any, max_len: int = 140) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(value)
    text = " ".join(text.split())
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError:
            return None
    return None


def _extract_usage_tokens(usage: Any, *, include_cache: bool = False) -> Optional[int]:
    if not isinstance(usage, dict):
        return None
    for key in ("total_tokens", "totalTokens"):
        value = _as_int(usage.get(key))
        if value is not None:
            return value
    keys = ["input_tokens", "output_tokens"]
    if include_cache:
        keys += ["cache_creation_input_tokens", "cache_read_input_tokens"]
    total = 0
    found = False
    for key in keys:
        value = _as_int(usage.get(key))
        if value is not None:
            total += value
            found = True
    return total if found else None


def _classify_event(obj: Any) -> Optional[str]:
    if not isinstance(obj, dict):
        return None
    event = obj.get("event")
    if event in ("init", "step_update", "result"):
        return "agy-stream-json"
    event_type = obj.get("type")
    if event_type in ("system", "assistant", "user", "stream_event", "result"):
        return "claude-stream-json"
    if event_type in (
        "thread.started",
        "turn.started",
        "item.started",
        "item.completed",
        "turn.completed",
        "turn.failed",
        "error",
    ):
        return "codex-jsonl"
    return None


def _infer_format_from_command(args: List[str]) -> Optional[str]:
    if not args:
        return None
    binary = Path(args[0]).name.lower()
    joined = [str(item) for item in args]
    if "stream-json" in joined:
        if "agy" in binary:
            return "agy-stream-json"
        if "claude" in binary:
            return "claude-stream-json"
        return None
    if binary.startswith("agy") or "agy" == binary:
        return "agy-stream-json"
    if binary.startswith("claude") or "claude" == binary:
        return "claude-stream-json"
    if binary.startswith("codex") or "codex" == binary:
        if "--json" in joined:
            return "codex-jsonl"
    return None


class _StreamParser:
    """把结构化事件流归一化为日志写入，同时提取纯净的最终回答与 Token。"""

    def __init__(
        self,
        log_sink: "LogSink",
        *,
        stream_format: str = "auto",
        inferred_format: Optional[str] = None,
    ) -> None:
        configured = stream_format if stream_format in STREAM_FORMATS else "auto"
        self.log_sink = log_sink
        self.configured_format = configured
        self.format_is_explicit = configured not in ("auto", "raw")
        self.resolved_format: Optional[str] = None
        self.raw_fallback = False
        if configured == "raw":
            self.resolved_format = "raw"
            self.raw_fallback = True
        elif configured != "auto":
            self.resolved_format = configured
        elif inferred_format:
            self.resolved_format = inferred_format
        self.seen_json_event = False

        self.raw_output_parts: List[str] = []
        self.stream_text_parts: List[str] = []
        self.partial_text_parts: List[str] = []
        self.result_text: Optional[str] = None
        self.tokens: Optional[int] = None

        self._stdout_line_buffer = ""
        self._thinking_line_buffer = ""
        self._pending_leading_lines: List[str] = []

        # Claude stream_event 去重状态
        self._streamed_block_indices: set = set()
        self._thinking_block_indices: set = set()
        self._tool_names: Dict[str, str] = {}

    # ------------------------------------------------------------------
    # 底层写入
    # ------------------------------------------------------------------
    def _emit_live_text(self, delta: str) -> None:
        if not delta:
            return
        self._stdout_line_buffer += delta
        while "\n" in self._stdout_line_buffer:
            line, self._stdout_line_buffer = self._stdout_line_buffer.split("\n", 1)
            line = line.rstrip("\r")
            if line.strip():
                self.log_sink.write("stdout", line, "info")

    def _emit_live_thinking(self, delta: str) -> None:
        if not delta:
            return
        self._thinking_line_buffer += delta
        while "\n" in self._thinking_line_buffer:
            line, self._thinking_line_buffer = self._thinking_line_buffer.split("\n", 1)
            line = line.rstrip("\r").strip()
            if line:
                self.log_sink.write("stderr", f"[thinking] {line}", "info")

    def _write_text_block(self, text: str) -> None:
        if not text:
            return
        for line in text.splitlines():
            line = line.rstrip("\r")
            if line.strip():
                self.log_sink.write("stdout", line, "info")

    def _flush_residual(self) -> None:
        residual = self._stdout_line_buffer.rstrip("\r\n")
        if residual.strip():
            self.log_sink.write("stdout", residual, "info")
        self._stdout_line_buffer = ""
        thinking = self._thinking_line_buffer.rstrip("\r\n").strip()
        if thinking:
            self.log_sink.write("stderr", f"[thinking] {thinking}", "info")
        self._thinking_line_buffer = ""

    def _update_tokens(self, usage: Any, *, include_cache: bool = False) -> None:
        tokens = _extract_usage_tokens(usage, include_cache=include_cache)
        if tokens is not None:
            self.tokens = tokens

    # ------------------------------------------------------------------
    # 输入处理
    # ------------------------------------------------------------------
    def feed_stdout_line(self, text: str) -> None:
        if self.raw_fallback or self.resolved_format == "raw":
            self._handle_raw_stdout(text)
            return
        stripped = text.strip()
        if not stripped and not self.seen_json_event:
            # 首条有效事件前的前导空行先暂存，避免误触发 raw 回退
            self._pending_leading_lines.append(text)
            return
        parsed: Any = None
        if stripped:
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
        if not isinstance(parsed, dict):
            self._handle_unparsed_stdout(text)
            return
        if self.resolved_format is None:
            fmt = _classify_event(parsed)
            if fmt is None:
                self._fallback_to_raw(text)
                return
            self.resolved_format = fmt
        elif not self.seen_json_event and not self.format_is_explicit:
            # 通过二进制名/参数推断的格式也需首条事件校验，不符合则回退 raw
            if _classify_event(parsed) != self.resolved_format:
                self._fallback_to_raw(text)
                return
        self.seen_json_event = True
        self._pending_leading_lines.clear()
        handler = {
            "agy-stream-json": self._handle_agy_event,
            "claude-stream-json": self._handle_claude_event,
            "codex-jsonl": self._handle_codex_event,
        }.get(self.resolved_format)
        if handler is None:
            self._fallback_to_raw(text)
            return
        handler(parsed)

    def _handle_raw_stdout(self, text: str) -> None:
        self.raw_output_parts.append(text + "\n")
        self.log_sink.write("stdout", text, "info")

    def _handle_unparsed_stdout(self, text: str) -> None:
        if not self.seen_json_event:
            # 首条输出不是 JSON 事件流：无缝回退为 raw 透传
            self._fallback_to_raw(text)
            return
        # 已识别为事件流后出现的杂项文本（如警告）：仅写入日志，不污染最终输出
        self.log_sink.write("stdout", text, "info")

    def _fallback_to_raw(self, first_text: str) -> None:
        self.resolved_format = "raw"
        self.raw_fallback = True
        for pending in self._pending_leading_lines:
            self._handle_raw_stdout(pending)
        self._pending_leading_lines.clear()
        self._handle_raw_stdout(first_text)

    def feed_stderr_line(self, text: str) -> None:
        self.log_sink.write("stderr", text, "info")

    def finish(self) -> None:
        if (
            not self.raw_fallback
            and not self.seen_json_event
            and self._pending_leading_lines
        ):
            pending = list(self._pending_leading_lines)
            self._pending_leading_lines.clear()
            self.resolved_format = "raw"
            self.raw_fallback = True
            for line in pending:
                self._handle_raw_stdout(line)
        self._flush_residual()

    # ------------------------------------------------------------------
    # AGY stream-json
    # ------------------------------------------------------------------
    def _handle_agy_event(self, obj: Dict[str, Any]) -> None:
        event = obj.get("event")
        if event == "init":
            init = obj.get("init") if isinstance(obj.get("init"), dict) else {}
            parts: List[str] = []
            conv = obj.get("conversation_id") or obj.get("conversationId")
            if conv:
                parts.append(f"conversation_id={conv}")
            for key in ("cwd", "permission_mode", "model"):
                if init.get(key):
                    parts.append(f"{key}={init.get(key)}")
            suffix = f" {' '.join(parts)}" if parts else ""
            self.log_sink.write("system", f"[init]{suffix}", "info")
            return
        if event == "step_update":
            update = obj.get("step_update")
            if not isinstance(update, dict):
                return
            self._handle_agy_step_update(update)
            return
        if event == "result":
            result = obj.get("result")
            if isinstance(result, dict):
                self._handle_agy_result(result)

    def _handle_agy_step_update(self, update: Dict[str, Any]) -> None:
        step_type = str(update.get("step_type") or "").lower()
        state = str(update.get("state") or "").upper()
        tool_info = update.get("tool_info")
        if not isinstance(tool_info, dict):
            tool_info = {}
        is_tool = (
            step_type == "tool"
            or bool(update.get("tool_name"))
            or isinstance(update.get("tool_info"), dict)
        )
        if is_tool and step_type != "agent_response":
            name = str(
                update.get("tool_name")
                or tool_info.get("name")
                or update.get("name")
                or "tool"
            )
            if state == "ACTIVE":
                params = tool_info.get("parameters")
                if params is None:
                    params = tool_info.get("input")
                if params is None:
                    params = update.get("parameters")
                summary = _summarize_value(params)
                text = f"[tool] {name}" + (f" {summary}" if summary else "")
                self.log_sink.write("system", text, "info")
                return
            if state in ("DONE", "COMPLETED"):
                duration = update.get("duration_seconds")
                duration_suffix = ""
                if duration is not None:
                    try:
                        duration_suffix = f" ({float(duration):.1f}s)"
                    except (TypeError, ValueError):
                        duration_suffix = f" ({duration}s)"
                self.log_sink.write(
                    "system", f"[tool done] {name}{duration_suffix}", "info"
                )
                error_text = self._agy_tool_error_text(update, tool_info, state)
                if error_text:
                    self.log_sink.write(
                        "stderr", f"[tool error] {name}: {error_text}", "error"
                    )
                return
            if state in ("FAILED", "ERROR"):
                error_text = self._agy_tool_error_text(update, tool_info, state)
                self.log_sink.write(
                    "stderr",
                    f"[tool error] {name}: {error_text or '工具执行失败'}",
                    "error",
                )
                return
            # 其他状态暂不输出，避免噪音
            return

        thinking = update.get("thinking")
        if thinking is None:
            thinking = update.get("reasoning")
        if isinstance(thinking, str) and thinking:
            self._emit_live_thinking(thinking)
        delta = update.get("text_delta")
        if isinstance(delta, str) and delta:
            self.stream_text_parts.append(delta)
            self._emit_live_text(delta)
        self._update_tokens(update.get("usage"))

    @staticmethod
    def _agy_tool_error_text(
        update: Dict[str, Any], tool_info: Dict[str, Any], state: str
    ) -> str:
        candidates: List[Any] = [
            tool_info.get("error"),
            tool_info.get("error_message"),
            update.get("error"),
            update.get("error_message"),
        ]
        is_error = bool(
            tool_info.get("is_error")
            or tool_info.get("isError")
            or update.get("is_error")
            or update.get("isError")
            or state in ("FAILED", "ERROR")
        )
        if is_error:
            candidates.append(tool_info.get("output"))
            candidates.append(tool_info.get("stderr"))
            candidates.append(update.get("message"))
        for item in candidates:
            if item:
                return _summarize_value(item, max_len=300)
        return ""

    def _handle_agy_result(self, result: Dict[str, Any]) -> None:
        response = result.get("response")
        if isinstance(response, str) and response.strip():
            self.result_text = response
        self._update_tokens(result.get("usage"))
        parts: List[str] = []
        status = result.get("status")
        if status:
            parts.append(f"status={status}")
        duration = result.get("duration_seconds")
        if duration is not None:
            parts.append(f"duration={duration}s")
        if self.tokens is not None:
            parts.append(f"tokens={self.tokens}")
        if parts:
            self.log_sink.write("system", f"[result] {' '.join(parts)}", "info")

    # ------------------------------------------------------------------
    # Claude stream-json
    # ------------------------------------------------------------------
    def _handle_claude_event(self, obj: Dict[str, Any]) -> None:
        event_type = obj.get("type")
        if event_type == "system":
            subtype = obj.get("subtype") or "init"
            parts: List[str] = []
            for key in ("model", "cwd", "session_id"):
                if obj.get(key):
                    parts.append(f"{key}={obj[key]}")
            suffix = f" {' '.join(parts)}" if parts else ""
            self.log_sink.write("system", f"[{subtype}]{suffix}", "info")
            return
        if event_type == "assistant":
            self._handle_claude_assistant(obj)
            return
        if event_type == "user":
            self._handle_claude_user(obj)
            return
        if event_type == "stream_event":
            self._handle_claude_stream_event(obj)
            return
        if event_type == "result":
            self._handle_claude_result(obj)

    def _handle_claude_assistant(self, obj: Dict[str, Any]) -> None:
        message = obj.get("message")
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if not isinstance(content, list):
            return
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text":
                text = block.get("text")
                if not isinstance(text, str) or not text:
                    continue
                self.stream_text_parts.append(text)
                if index not in self._streamed_block_indices:
                    self._write_text_block(text)
            elif block_type == "thinking":
                text = block.get("thinking")
                if text is None:
                    text = block.get("text")
                if isinstance(text, str) and text and index not in self._thinking_block_indices:
                    for line in text.splitlines():
                        if line.strip():
                            self.log_sink.write(
                                "stderr", f"[thinking] {line.strip()}", "info"
                            )
            elif block_type == "tool_use":
                name = str(block.get("name") or block.get("tool") or "tool")
                tool_id = block.get("id")
                if isinstance(tool_id, str) and tool_id:
                    self._tool_names[tool_id] = name
                summary = _summarize_value(block.get("input"))
                text = f"[tool] {name}" + (f" {summary}" if summary else "")
                self.log_sink.write("system", text, "info")
        # 一条 assistant 消息处理完成，重置流式去重索引
        self._streamed_block_indices.clear()
        self._thinking_block_indices.clear()

    @staticmethod
    def _tool_result_text(block: Dict[str, Any]) -> str:
        output = block.get("content")
        if output is None:
            output = block.get("output")
        if output is None:
            output = block.get("result")
        if isinstance(output, list):
            pieces: List[str] = []
            for item in output:
                if isinstance(item, dict):
                    text = item.get("text") or item.get("content") or ""
                    if text:
                        pieces.append(str(text))
                elif isinstance(item, str):
                    pieces.append(item)
            output = " ".join(pieces)
        if isinstance(output, (dict, list)):
            output = json.dumps(output, ensure_ascii=False)
        return _summarize_value(output or "", max_len=300)

    def _handle_claude_user(self, obj: Dict[str, Any]) -> None:
        message = obj.get("message")
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "tool_result":
                continue
            tool_id = str(block.get("tool_use_id") or "")
            name = self._tool_names.get(tool_id, "tool")
            is_error = bool(
                block.get("is_error")
                or block.get("isError")
                or block.get("error")
            )
            if is_error:
                detail = self._tool_result_text(block)
                text = f"[tool error] {name}" + (f": {detail}" if detail else "")
                self.log_sink.write("stderr", text, "error")
            else:
                self.log_sink.write("system", f"[tool done] {name}", "info")

    def _handle_claude_stream_event(self, obj: Dict[str, Any]) -> None:
        event = obj.get("event")
        if not isinstance(event, dict):
            return
        event_type = event.get("type")
        if event_type == "message_delta":
            usage = event.get("usage")
            if isinstance(usage, dict):
                self._update_tokens(usage, include_cache=False)
            return
        if event_type != "content_block_delta":
            return
        index = event.get("index")
        delta = event.get("delta")
        if not isinstance(delta, dict):
            return
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            text = delta.get("text")
            if isinstance(text, str) and text:
                if isinstance(index, int):
                    self._streamed_block_indices.add(index)
                self.partial_text_parts.append(text)
                self._emit_live_text(text)
        elif delta_type == "thinking_delta":
            text = delta.get("thinking")
            if text is None:
                text = delta.get("text")
            if isinstance(text, str) and text:
                if isinstance(index, int):
                    self._thinking_block_indices.add(index)
                self._emit_live_thinking(text)

    def _handle_claude_result(self, obj: Dict[str, Any]) -> None:
        result = obj.get("result")
        if isinstance(result, str) and result.strip():
            self.result_text = result
        usage = obj.get("usage")
        if isinstance(usage, dict):
            self._update_tokens(usage, include_cache=True)
        parts: List[str] = []
        subtype = obj.get("subtype")
        if subtype:
            parts.append(f"subtype={subtype}")
        if obj.get("is_error"):
            parts.append("is_error=true")
        if parts:
            self.log_sink.write("system", f"[result] {' '.join(parts)}", "info")

    # ------------------------------------------------------------------
    # Codex JSONL
    # ------------------------------------------------------------------
    def _handle_codex_event(self, obj: Dict[str, Any]) -> None:
        event_type = obj.get("type")
        if event_type == "thread.started":
            thread_id = obj.get("thread_id") or obj.get("threadId") or ""
            suffix = f" id={thread_id}" if thread_id else ""
            self.log_sink.write("system", f"[thread]{suffix}", "info")
            return
        if event_type == "turn.started":
            self.log_sink.write("system", "[turn] started", "info")
            return
        if event_type in ("item.started", "item.completed"):
            item = obj.get("item")
            if isinstance(item, dict):
                self._handle_codex_item(item, completed=event_type == "item.completed")
            return
        if event_type == "turn.completed":
            usage = obj.get("usage")
            self._update_tokens(usage)
            suffix = f" tokens={self.tokens}" if self.tokens is not None else ""
            self.log_sink.write("system", f"[turn done]{suffix}", "info")
            return
        if event_type in ("turn.failed", "error"):
            message = obj.get("message")
            if not message and isinstance(obj.get("error"), dict):
                message = obj["error"].get("message")
            if not message:
                message = obj.get("error") or "Codex 执行出错"
            self.log_sink.write(
                "stderr", f"[error] {_summarize_value(message, max_len=300)}", "error"
            )

    def _handle_codex_item(self, item: Dict[str, Any], *, completed: bool) -> None:
        item_type = str(item.get("type") or "")
        if item_type == "command_execution":
            command = item.get("command") or item.get("cmd")
            if not completed:
                summary = _summarize_value(command)
                text = "[tool] shell" + (f" {summary}" if summary else "")
                self.log_sink.write("system", text, "info")
                return
            exit_code = _as_int(item.get("exit_code"))
            status = str(item.get("status") or "")
            suffix = f" (exit_code={exit_code})" if exit_code is not None else ""
            self.log_sink.write("system", f"[tool done] shell{suffix}", "info")
            if (exit_code is not None and exit_code != 0) or status == "failed":
                output = (
                    item.get("aggregated_output")
                    or item.get("output")
                    or item.get("error")
                    or ""
                )
                detail = _summarize_value(output, max_len=300)
                text = "[tool error] shell" + (f": {detail}" if detail else "")
                self.log_sink.write("stderr", text, "error")
            return
        if item_type in ("mcp_tool_call", "tool_call", "web_search"):
            server = item.get("server") or ""
            tool = item.get("tool") or item.get("name") or item_type
            name = f"{server}.{tool}" if server else str(tool)
            if not completed:
                summary = _summarize_value(item.get("arguments") or item.get("query"))
                text = f"[tool] {name}" + (f" {summary}" if summary else "")
                self.log_sink.write("system", text, "info")
                return
            self.log_sink.write("system", f"[tool done] {name}", "info")
            is_error = bool(
                item.get("error")
                or item.get("is_error")
                or str(item.get("status") or "") == "failed"
            )
            if is_error:
                detail = _summarize_value(
                    item.get("error") or item.get("result") or item.get("output"),
                    max_len=300,
                )
                text = f"[tool error] {name}" + (f": {detail}" if detail else "")
                self.log_sink.write("stderr", text, "error")
            return
        if item_type == "file_change":
            changes = item.get("changes")
            paths: List[str] = []
            if isinstance(changes, list):
                for change in changes:
                    if isinstance(change, dict):
                        path = change.get("path") or change.get("file")
                        if path:
                            paths.append(str(path))
            summary = _summarize_value(", ".join(paths))
            if not completed:
                text = "[tool] file_change" + (f" {summary}" if summary else "")
                self.log_sink.write("system", text, "info")
                return
            suffix = f" ({summary})" if summary else ""
            self.log_sink.write("system", f"[tool done] file_change{suffix}", "info")
            if str(item.get("status") or "") == "failed":
                detail = _summarize_value(item.get("error"), max_len=300)
                text = "[tool error] file_change" + (f": {detail}" if detail else "")
                self.log_sink.write("stderr", text, "error")
            return
        if item_type in ("reasoning", "agent_reasoning"):
            text = item.get("text") or item.get("summary") or ""
            if isinstance(text, str) and text:
                self._emit_live_thinking(text)
            return
        if item_type == "agent_message":
            text = item.get("text")
            if isinstance(text, str) and text and completed:
                self.stream_text_parts.append(text)
                self._write_text_block(text)
            return
        if item_type == "todo_list":
            return

    # ------------------------------------------------------------------
    # 最终输出
    # ------------------------------------------------------------------
    def output_text(self) -> str:
        if self.resolved_format == "raw" or self.raw_fallback:
            return "".join(self.raw_output_parts)
        if self.result_text is not None:
            return self.result_text
        if self.resolved_format == "codex-jsonl":
            return "\n".join(
                part.strip("\n") for part in self.stream_text_parts if part.strip("\n")
            )
        joined = "".join(self.stream_text_parts)
        if joined.strip():
            return joined
        return "".join(self.partial_text_parts)


class CLIAdapter(BaseAgentAdapter):
    async def run(
        self,
        *,
        prompt: str,
        workspace_dir: Path,
        output_schema: Optional[Dict[str, Any]] = None,
        log_sink: LogSink,
        timeout_sec: int = 900,
        cancel_event: Optional[asyncio.Event] = None,
        on_metadata_update: Optional[Any] = None,
    ) -> AgentRunResult:
        if cancel_event is None:
            cancel_event = asyncio.Event()
        command = self.config.get("command")
        if isinstance(command, str):
            command = shlex.split(command)
        if not command or not isinstance(command, list):
            message = "CLIAdapter 配置缺少 command 命令模板"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        output_file = workspace_dir / ".ai-dev-flow" / "step_output.json"
        output_file.parent.mkdir(parents=True, exist_ok=True)

        has_prompt_placeholder = any("{prompt}" in str(item) for item in command)
        prompt_arg_value = prompt
        prompt_file = workspace_dir / PROMPT_FALLBACK_REL_PATH
        if has_prompt_placeholder and len(prompt) > CLI_PROMPT_ARG_MAX_CHARS:
            prompt_file.parent.mkdir(parents=True, exist_ok=True)
            prompt_file.write_text(prompt, encoding="utf-8")
            prompt_arg_value = (
                f"完整提示词因长度限制已写入工作区文件 {PROMPT_FALLBACK_REL_PATH}"
                f"（共 {len(prompt)} 字符）。请先读取该文件，并严格按其中要求执行。"
            )
            log_sink.write(
                "system",
                f"Prompt 长度 {len(prompt)} 超过命令行安全阈值 {CLI_PROMPT_ARG_MAX_CHARS}，"
                f"已落盘到 {prompt_file} 并改用短引导参数，避免 ARG_MAX 超限",
                "info",
            )
        else:
            # 清理上一次落盘的残留提示词，避免短 prompt / 无占位符场景误读旧文件
            try:
                prompt_file.unlink()
            except OSError:
                pass

        args: List[str] = []
        prompt_arg_indices: set = set()
        for item in command:
            arg = str(item)
            if "{prompt}" in arg:
                prompt_arg_indices.add(len(args))
            arg = arg.replace("{workspace}", str(workspace_dir))
            arg = arg.replace("{output_file}", str(output_file))
            arg = arg.replace("{prompt}", prompt_arg_value)
            args.append(arg)

        env = os.environ.copy()
        config_env = self.config.get("env") or {}
        if isinstance(config_env, dict):
            for key, value in config_env.items():
                if value is not None:
                    env[str(key)] = str(value)
        env["AI_DEV_FLOW_WORKSPACE"] = str(workspace_dir)
        env["AI_DEV_FLOW_OUTPUT_FILE"] = str(output_file)

        stdin_mode = str(self.config.get("stdin_mode", "prompt"))
        use_stdin = stdin_mode != "none"

        display_args: List[str] = []
        for index, arg in enumerate(args):
            if index in prompt_arg_indices or len(arg) > LONG_ARG_REDACT_LEN:
                display_args.append(f"<prompt: {len(arg)} chars>")
            else:
                display_args.append(arg)
        log_sink.write("system", f"启动 CLI Agent: {' '.join(display_args)}", "info")

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(workspace_dir),
                stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=True,
                limit=STREAM_READ_LIMIT,
            )
        except FileNotFoundError:
            message = f"命令不存在: {args[0] if args else ''}"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=127, message=message)
        except OSError as exc:
            message = f"启动 CLI Agent 失败: {exc}"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        stream_format = str(self.config.get("stream_format") or "auto").strip().lower()
        parser = _StreamParser(
            log_sink,
            stream_format=stream_format,
            inferred_format=_infer_format_from_command(args),
        )

        async def _read_stream(stream: Any, stream_name: str) -> None:
            buffer = ""
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            try:
                while True:
                    chunk = await stream.read(STREAM_READ_CHUNK)
                    if not chunk:
                        buffer += decoder.decode(b"", final=True)
                        break
                    buffer += decoder.decode(chunk, final=False)
                    start = 0
                    while True:
                        newline = buffer.find("\n", start)
                        if newline == -1:
                            break
                        raw_line = buffer[start:newline]
                        start = newline + 1
                        line = raw_line.rstrip("\r")
                        if stream_name == "stdout":
                            parser.feed_stdout_line(line)
                        else:
                            parser.feed_stderr_line(line)
                    if start:
                        buffer = buffer[start:]
                if buffer:
                    line = buffer.rstrip("\r")
                    if stream_name == "stdout":
                        parser.feed_stdout_line(line)
                    else:
                        parser.feed_stderr_line(line)
            except (asyncio.CancelledError, GeneratorExit):
                raise
            except (ValueError, asyncio.LimitOverrunError) as exc:  # pragma: no cover - 防御
                log_sink.write(
                    "system",
                    f"读取 {stream_name} 超长行异常，已跳过剩余内容: {exc}",
                    "warning",
                )

        stdout_task = asyncio.ensure_future(_read_stream(proc.stdout, "stdout"))
        stderr_task = asyncio.ensure_future(_read_stream(proc.stderr, "stderr"))
        proc_wait_task = asyncio.ensure_future(proc.wait())
        cancel_task = asyncio.ensure_future(cancel_event.wait())

        timed_out = False
        cancelled = False
        try:
            if use_stdin and proc.stdin is not None:
                try:
                    proc.stdin.write((prompt + "\n").encode("utf-8"))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
            done, _pending = await asyncio.wait(
                {proc_wait_task, cancel_task},
                timeout=timeout_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                timed_out = True
            elif cancel_task in done and cancel_event.is_set():
                cancelled = True
            if timed_out or cancelled:
                reason = "超时" if timed_out else "被取消"
                log_sink.write("system", f"Agent 执行{reason}，终止进程组", "warning")
                await terminate_process_group(proc)
        except asyncio.CancelledError:
            cancelled = True
            await terminate_process_group(proc)
            log_sink.write("system", "Agent 任务被取消，终止进程组", "warning")
            raise
        finally:
            if not proc_wait_task.done():
                if proc.returncode is None and not timed_out and not cancelled:
                    await terminate_process_group(proc)
            if not cancel_task.done():
                cancel_task.cancel()
            # 等待输出读取完成（保证日志不丢行）
            try:
                await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task, return_exceptions=True),
                    timeout=3.0,
                )
            except asyncio.TimeoutError:
                for task in (stdout_task, stderr_task):
                    if not task.done():
                        task.cancel()
            parser.finish()

        exit_code = proc.returncode if proc.returncode is not None else -1
        output_text = parser.output_text()
        tokens = parser.tokens
        if cancelled:
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=-1,
                message="cancelled",
                tokens=tokens,
                cancelled=True,
            )
        if timed_out:
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=124,
                message=f"timeout after {timeout_sec}s",
                tokens=tokens,
                timed_out=True,
            )
        if exit_code != 0:
            log_sink.write("system", f"Agent 进程退出码 {exit_code}", "error")
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=exit_code,
                message=f"process exited with code {exit_code}",
                tokens=tokens,
            )
        log_sink.write("system", "Agent 执行完成", "info")
        return AgentRunResult(ok=True, output_text=output_text, exit_code=0, tokens=tokens)
