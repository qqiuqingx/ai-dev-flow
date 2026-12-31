"""Orca Agent 适配器：通过 orca CLI 启动受监督 Worker 并增量采集 Transcript。"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Tuple

from .base import AgentRunResult, BaseAgentAdapter
from ..process_utils import terminate_process_group

if TYPE_CHECKING:
    from ...engine.log_store import LogSink

DEFAULT_ORCA_BIN = "/Applications/Orca.app/Contents/Resources/bin/orca"

# 旧版默认占位 handle，Orca 服务端无法识别为调用者，现在视为“未显式配置”。
LEGACY_CALLER_HANDLE = "ai-dev-flow"

# Orca CLI 从这些注入变量识别调用者身份（终端 handle / 结构化会话 / 会话凭证）。
ORCA_CALLER_ENV_KEYS: Tuple[str, ...] = (
    "ORCA_AGENT_SESSION_ID",
    "ORCA_TERMINAL_HANDLE",
    "ORCA_STRUCTURED_SESSION",
    "ORCA_AGENT_SESSION_SPAWN_TOKEN",
)

ORCA_EFFORT_LEVELS: Tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "default",
)

SETTLED_WORKER_STATES: Tuple[str, ...] = (
    "succeeded",
    "failed",
    "cancelled",
    "stopped",
    "lost",
    "exited",
)


class OrcaAdapterError(Exception):
    """Orca CLI 调用或工作树解析失败。"""


@dataclass
class OrcaCommandResult:
    returncode: int
    stdout: str
    stderr: str
    payload: Optional[Any] = None
    timed_out: bool = False


def orca_cli_env(extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """返回传给 orca CLI 的子进程环境。

    保留 ``ORCA_CALLER_ENV_KEYS``：Orca 服务端会校验 worker-start 的调用者
    身份，CLI 需要从这些注入变量解析当前终端/结构化会话。它们只用于 CLI
    侧调用者识别，不会传入 Orca 服务端为新 Worker 打开的终端。
    """
    env = os.environ.copy()
    if extra_env:
        for key, value in extra_env.items():
            if value is not None:
                env[str(key)] = str(value)
    return env


def has_orca_caller_identity(env: Optional[Dict[str, str]] = None) -> bool:
    """当前进程环境是否带有 Orca 注入的调用者身份。"""
    source = os.environ if env is None else env
    return any(
        str(source.get(key) or "").strip()
        for key in ("ORCA_AGENT_SESSION_ID", "ORCA_TERMINAL_HANDLE")
    )


def resolve_orca_caller_handle(
    config: Optional[Dict[str, Any]] = None,
    env: Optional[Dict[str, str]] = None,
) -> str:
    """解析 worker-start 的 --from 显式覆盖值。

    显式配置的非占位 ``config.caller_handle`` 优先；返回空字符串表示不传
    ``--from``，由 orca CLI 从环境变量自动识别调用者（当前 chat session 或
    ``ORCA_TERMINAL_HANDLE``）。
    """
    config = config or {}
    configured = str(config.get("caller_handle") or "").strip()
    if configured and configured != LEGACY_CALLER_HANDLE:
        return configured
    return ""


def locate_orca_bin(config: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """按 config.orca_bin -> ORCA_CLI_COMMAND -> PATH -> 默认 App 路径定位 orca 可执行文件。"""
    config = config or {}
    candidates: List[str] = []
    configured = config.get("orca_bin")
    if isinstance(configured, str) and configured.strip():
        candidates.append(configured.strip())
    env_command = os.environ.get("ORCA_CLI_COMMAND")
    if env_command:
        candidates.append(env_command)
    which = shutil.which("orca")
    if which:
        candidates.append(which)
    candidates.append(DEFAULT_ORCA_BIN)

    for candidate in candidates:
        if not candidate:
            continue
        if "/" in candidate or candidate.startswith("."):
            path = Path(candidate).expanduser()
            if path.is_file():
                return str(path)
            continue
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _parse_json_payload(text: str) -> Optional[Any]:
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        value = json.loads(stripped)
        if isinstance(value, (dict, list)):
            return value
    except ValueError:
        pass
    first = stripped.find("{")
    last = stripped.rfind("}")
    if first != -1 and last > first:
        try:
            value = json.loads(stripped[first : last + 1])
            if isinstance(value, (dict, list)):
                return value
        except ValueError:
            pass
    first_list = stripped.find("[")
    last_list = stripped.rfind("]")
    if first_list != -1 and last_list > first_list:
        try:
            value = json.loads(stripped[first_list : last_list + 1])
            if isinstance(value, list):
                return value
        except ValueError:
            pass
    return None


async def run_orca_json(
    binary: str,
    args: Sequence[str],
    *,
    timeout: float = 30.0,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
) -> OrcaCommandResult:
    """执行 orca 子命令并尽量解析 stdout 中的 JSON 对象。"""
    child_env = env if env is not None else orca_cli_env()
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            *[str(item) for item in args],
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=child_env,
            cwd=str(cwd) if cwd is not None else None,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return OrcaCommandResult(
            returncode=127,
            stdout="",
            stderr=f"orca 可执行文件不存在: {binary}",
            payload=None,
        )
    except OSError as exc:
        return OrcaCommandResult(
            returncode=-2,
            stdout="",
            stderr=f"启动 orca 失败: {exc}",
            payload=None,
        )

    try:
        stdout_raw, stderr_raw = await asyncio.wait_for(
            proc.communicate(), timeout=max(0.1, timeout)
        )
        returncode = proc.returncode if proc.returncode is not None else -1
        timed_out = False
    except asyncio.TimeoutError:
        await terminate_process_group(proc)
        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(proc.communicate(), timeout=1.5)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - 清理阶段忽略异常
            stdout_raw, stderr_raw = b"", b""
        returncode = proc.returncode if proc.returncode is not None else 124
        timed_out = True

    stdout = (stdout_raw or b"").decode("utf-8", errors="replace")
    stderr = (stderr_raw or b"").decode("utf-8", errors="replace")
    return OrcaCommandResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        payload=_parse_json_payload(stdout),
        timed_out=timed_out,
    )


def extract_result(payload: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """兼容 `{ok, result}` 包裹与裸结果对象。"""
    if not isinstance(payload, dict):
        return {}
    inner = payload.get("result")
    if isinstance(inner, dict):
        return inner
    return payload


def _payload_error_text(payload: Optional[Dict[str, Any]], stderr: str = "") -> str:
    parts: List[str] = []

    def _collect(container: Dict[str, Any], keys: Sequence[str]) -> None:
        for key in keys:
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
            elif isinstance(value, dict):
                for sub_key in ("message", "detail", "reason", "error", "code"):
                    nested = value.get(sub_key)
                    if isinstance(nested, str) and nested.strip():
                        parts.append(nested.strip())
                        break

    if isinstance(payload, dict):
        _collect(payload, ("message", "error", "detail"))
        inner = payload.get("result")
        if isinstance(inner, dict):
            _collect(inner, ("lastError", "message", "error", "detail"))
    if stderr.strip():
        parts.append(stderr.strip())
    if parts:
        deduped: List[str] = []
        for part in parts:
            if part not in deduped:
                deduped.append(part)
        return "; ".join(deduped)
    return "orca 命令执行失败"


def payload_error_text(payload: Optional[Dict[str, Any]], stderr: str = "") -> str:
    """把 orca JSON 错误与 stderr 合并成可读错误文本（公开包装，供控制类接口复用）。"""
    return _payload_error_text(payload, stderr)


def _first_text(raw: Dict[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            nested = value.get("question") or value.get("text") or value.get("message")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return ""


def extract_wait_info(show_result: Dict[str, Any]) -> Dict[str, Any]:
    """从 ``worker-show`` 结果中提取人工等待状态、原因、问题与终端句柄。

    兼容精简视图的 ``waitingOnHuman``（布尔/字符串）与原始结构的
    ``observation.agentWait``；无法判断时返回 waiting=False。
    """
    waiting = False
    reason = ""
    question = ""
    message_id = ""
    if not isinstance(show_result, dict):
        show_result = {}

    observation = show_result.get("observation")
    agent_wait = observation.get("agentWait") if isinstance(observation, dict) else None
    if isinstance(agent_wait, dict):
        if agent_wait.get("reason") or agent_wait.get("source") or agent_wait.get("question"):
            waiting = True
        elif agent_wait:
            waiting = True
        reason = str(agent_wait.get("reason") or agent_wait.get("source") or "").strip()
        question = _first_text(
            agent_wait,
            ("question", "prompt", "message", "text", "title", "detail", "summary"),
        )
        for key in ("messageId", "message_id", "messageID", "id"):
            value = agent_wait.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                message_id = str(value).strip()
                break
    elif isinstance(agent_wait, str) and agent_wait.strip():
        waiting = True
        reason = agent_wait.strip()
    elif agent_wait is True:
        waiting = True

    raw_wait = show_result.get("waitingOnHuman")
    if isinstance(raw_wait, str):
        lowered = raw_wait.strip().lower()
        if lowered and lowered not in ("none", "unknown", "false", "null"):
            waiting = True
            if not reason:
                reason = raw_wait.strip()
    elif raw_wait is True:
        waiting = True

    if not question:
        question = _first_text(
            show_result,
            ("wait_question", "pendingQuestion", "pending_question", "question"),
        )
    if not message_id:
        for key in ("waitMessageId", "wait_message_id", "pendingMessageId", "messageId"):
            value = show_result.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                message_id = str(value).strip()
                break
    if waiting and not reason:
        reason = "interactive prompt"

    terminal_handle = ""
    terminal = show_result.get("terminal")
    if isinstance(terminal, dict):
        for key in ("handle", "terminalHandle", "terminal_handle", "id"):
            value = terminal.get(key)
            if isinstance(value, str) and value.strip():
                terminal_handle = value.strip()
                break
    elif isinstance(terminal, str) and terminal.strip():
        terminal_handle = terminal.strip()
    if not terminal_handle:
        for key in ("terminalHandle", "agentTerminalHandle", "terminal_handle"):
            value = show_result.get(key)
            if isinstance(value, str) and value.strip():
                terminal_handle = value.strip()
                break

    return {
        "waiting": waiting,
        "reason": reason,
        "question": question,
        "message_id": message_id,
        "terminal": terminal_handle,
    }


async def probe_orca_status(config: Dict[str, Any]) -> Dict[str, Any]:
    """检查指定环境下的 Orca 运行时状态，供 Agent Profile 测试接口使用。"""
    binary = locate_orca_bin(config)
    if not binary:
        return {
            "ok": False,
            "adapter_type": "orca",
            "message": "未找到 orca 可执行文件（可配置 orca_bin 或 ORCA_CLI_COMMAND）",
        }
    environment = str(config.get("environment") or "local").strip() or "local"
    result = await run_orca_json(
        binary,
        ["status", "--environment", environment, "--json"],
        timeout=8.0,
        env=orca_cli_env(),
    )
    if result.timed_out:
        return {
            "ok": False,
            "adapter_type": "orca",
            "message": "orca status 检查超时（8s）",
            "environment": environment,
        }
    payload = result.payload
    inner = extract_result(payload)
    app_info = inner.get("app") if isinstance(inner.get("app"), dict) else {}
    runtime_info = inner.get("runtime") if isinstance(inner.get("runtime"), dict) else {}
    payload_ok = isinstance(payload, dict) and payload.get("ok") is True
    app_running = app_info.get("running") is not False
    ok_flag = (
        result.returncode == 0
        and payload_ok
        and app_running
    )
    if ok_flag:
        runtime_state = runtime_info.get("state")
        detail = f"runtime={runtime_state}" if runtime_state else "ready"
        return {
            "ok": True,
            "adapter_type": "orca",
            "message": f"Orca 运行时可用（environment={environment}, {detail}）",
            "environment": environment,
            "command": binary,
        }
    message = _payload_error_text(payload, result.stderr)
    if not payload_ok:
        message = message if message != "orca 命令执行失败" else "orca status 返回 ok=false"
    if not app_running:
        message = "Orca 应用未运行（app.running=false）"
    return {
        "ok": False,
        "adapter_type": "orca",
        "message": message,
        "environment": environment,
        "command": binary,
    }


def _message_blocks(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    blocks = message.get("blocks")
    if isinstance(blocks, list):
        return [item for item in blocks if isinstance(item, dict)]
    text = message.get("text")
    if isinstance(text, str) and text:
        return [{"type": "text", "text": text}]
    content = message.get("content")
    if isinstance(content, str) and content:
        return [{"type": "text", "text": content}]
    block_type = message.get("type")
    if isinstance(block_type, str) and block_type in (
        "text",
        "tool-call",
        "tool-result",
        "reasoning",
    ):
        return [message]
    return []


def _summarize_tool_input(value: Any, max_len: int = 140) -> str:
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


def _message_key(message: Dict[str, Any]) -> str:
    message_id = message.get("id")
    if message_id not in (None, ""):
        return f"id:{message_id}"
    index = message.get("index")
    if index is not None:
        return f"index:{index}"
    try:
        raw = json.dumps(message, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        raw = repr(message)
    return "hash:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()


class OrcaAdapter(BaseAgentAdapter):
    async def run(
        self,
        *,
        prompt: str,
        workspace_dir: Path,
        output_schema: Optional[Dict[str, Any]] = None,
        log_sink: LogSink,
        timeout_sec: int = 1800,
        cancel_event: Optional[asyncio.Event] = None,
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> AgentRunResult:
        if cancel_event is None:
            cancel_event = asyncio.Event()
        emitted_metadata: Dict[str, Any] = {}
        callback_warned = False

        async def emit_metadata(update: Dict[str, Any]) -> None:
            nonlocal callback_warned
            if not isinstance(update, dict) or not update:
                return
            changed = False
            for key, value in update.items():
                if key not in emitted_metadata or emitted_metadata[key] != value:
                    emitted_metadata[key] = value
                    changed = True
            if not changed or on_metadata_update is None:
                return
            try:
                maybe = on_metadata_update(dict(emitted_metadata))
                if inspect.isawaitable(maybe):
                    await maybe
            except Exception as exc:  # noqa: BLE001 - 元数据回调失败不能中断 worker
                if not callback_warned:
                    callback_warned = True
                    log_sink.write(
                        "system",
                        f"Orca 元数据实时持久化回调失败（best-effort）: {exc}",
                        "warning",
                    )
        workspace = Path(workspace_dir)
        binary = locate_orca_bin(self.config)
        if not binary:
            message = "未找到 orca 可执行文件（可配置 config.orca_bin 或 ORCA_CLI_COMMAND）"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=127, message=message)

        agent = str(self.config.get("agent") or "").strip()
        if not agent:
            message = "OrcaAdapter 缺少 config.agent 配置"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        environment = str(self.config.get("environment") or "local").strip() or "local"
        caller_handle = resolve_orca_caller_handle(self.config)
        if not caller_handle and not has_orca_caller_identity():
            message = (
                "未找到 Orca 调用者身份：请在 Orca 终端或 Orca 会话中启动 ai-dev-flow 后端"
                "（环境需包含 ORCA_TERMINAL_HANDLE 或 ORCA_AGENT_SESSION_ID），"
                "或在 Agent Profile 的 config.caller_handle 中显式配置调用者 handle"
            )
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)
        poll_interval = self._poll_interval()
        effective_timeout = self._effective_timeout(timeout_sec)
        deadline = time.monotonic() + effective_timeout
        env = orca_cli_env()

        selector = str(self.config.get("worktree") or "").strip()
        if not selector:
            try:
                selector = await self._resolve_worktree_selector(
                    binary, environment, workspace, env
                )
            except OrcaAdapterError as exc:
                message = str(exc)
                log_sink.write("system", message, "error")
                return AgentRunResult(ok=False, exit_code=-2, message=message)

        spec_file = self._write_spec_file(workspace, prompt, output_schema)
        task_title = self._task_title(prompt)
        start_args = self._build_start_args(
            environment=environment,
            caller_handle=caller_handle,
            spec_file=spec_file,
            selector=selector,
            agent=agent,
            task_title=task_title,
        )
        log_sink.write(
            "system",
            f"启动 Orca Worker: agent={agent} environment={environment} worktree={selector}",
            "info",
        )

        start_timeout = min(60.0, max(1.0, deadline - time.monotonic()))
        start_result = await run_orca_json(
            binary, start_args, timeout=start_timeout, env=env
        )
        if start_result.timed_out:
            message = f"Orca worker-start 超时（{effective_timeout}s）"
            log_sink.write("system", message, "warning")
            return AgentRunResult(ok=False, exit_code=124, message=message, timed_out=True)

        start_payload = start_result.payload
        start_inner = extract_result(start_payload)
        dispatch_id = str(start_inner.get("dispatchId") or start_inner.get("dispatch_id") or "")
        start_ok = (
            start_result.returncode == 0
            and isinstance(start_payload, dict)
            and start_payload.get("ok") is not False
            and bool(dispatch_id)
        )
        if not start_ok:
            message = _payload_error_text(start_payload, start_result.stderr)
            log_sink.write("system", f"Orca worker 启动失败: {message}", "error")
            return AgentRunResult(
                ok=False,
                exit_code=start_result.returncode if start_result.returncode != 0 else -2,
                message=message,
            )

        task_id = str(start_inner.get("taskId") or start_inner.get("task_id") or "")
        run_id = str(start_inner.get("runId") or start_inner.get("run_id") or "")
        workspace_id = str(start_inner.get("workspace") or "")
        log_sink.write(
            "system",
            "Orca worker started: "
            f"dispatchId={dispatch_id} taskId={task_id} runId={run_id} workspace={workspace_id}",
            "info",
        )
        start_wait = extract_wait_info(start_inner)
        await emit_metadata(
            self._metadata(
                dispatch_id,
                task_id,
                run_id,
                workspace_id,
                environment=environment,
                state=str(start_inner.get("state") or "") or None,
                stage=str(start_inner.get("stage") or "") or None,
                waiting_on_human=start_wait["waiting"],
                wait_reason=start_wait["reason"],
                wait_question=start_wait["question"],
                wait_message_id=start_wait["message_id"],
                terminal_handle=start_wait["terminal"],
            )
        )

        state = _PollState()
        settled_state: Optional[str] = None
        settled_stage: Optional[str] = None
        shown_result: Dict[str, Any] = {}
        last_wait_info: Dict[str, Any] = dict(start_wait)

        while True:
            if cancel_event.is_set():
                await self._stop_worker(binary, environment, dispatch_id, env, log_sink)
                log_sink.write("system", "Orca Worker 被取消，已请求 worker-stop", "warning")
                return AgentRunResult(
                    ok=False,
                    output_text="".join(state.output_chunks),
                    exit_code=-1,
                    message="cancelled",
                    cancelled=True,
                    metadata=self._metadata(
                        dispatch_id,
                        task_id,
                        run_id,
                        workspace_id,
                        environment=environment,
                        state="cancelled",
                        **self._wait_kwargs(last_wait_info),
                    ),
                )
            if time.monotonic() >= deadline:
                await self._stop_worker(binary, environment, dispatch_id, env, log_sink)
                message = f"timeout after {effective_timeout}s"
                log_sink.write("system", f"Orca Worker {message}，已请求 worker-stop", "warning")
                return AgentRunResult(
                    ok=False,
                    output_text="".join(state.output_chunks),
                    exit_code=124,
                    message=message,
                    timed_out=True,
                    metadata=self._metadata(
                        dispatch_id,
                        task_id,
                        run_id,
                        workspace_id,
                        environment=environment,
                        state="timed_out",
                        **self._wait_kwargs(last_wait_info),
                    ),
                )

            await self._read_and_process(
                binary, environment, dispatch_id, env, state, log_sink
            )
            show_result = await self._show_worker(
                binary, environment, dispatch_id, env, state, log_sink
            )
            if show_result:
                shown_result = show_result
                state.warn_if_waiting_human(show_result, log_sink)
                current_state = str(show_result.get("state") or "")
                current_stage = str(show_result.get("stage") or "")
                wait_info = extract_wait_info(show_result)
                if not wait_info["terminal"] and last_wait_info.get("terminal"):
                    wait_info["terminal"] = last_wait_info["terminal"]
                last_wait_info = wait_info
                await emit_metadata(
                    self._metadata(
                        dispatch_id,
                        task_id,
                        run_id,
                        workspace_id,
                        environment=environment,
                        state=current_state or None,
                        stage=current_stage or None,
                        **self._wait_kwargs(wait_info),
                    )
                )
                if current_stage == "settled" or current_state in SETTLED_WORKER_STATES:
                    settled_state = current_state
                    settled_stage = current_stage
                    break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                continue
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=min(poll_interval, remaining))
            except asyncio.TimeoutError:
                pass

        # 收敛后做一次最终 drain，保证最后一段 transcript / terminal 输出被完整采集。
        for _ in range(5):
            previous_cursor = state.cursor
            added = await self._read_and_process(
                binary, environment, dispatch_id, env, state, log_sink
            )
            if added == 0 and state.cursor == previous_cursor:
                break

        final_state = settled_state or str(shown_result.get("state") or "")
        last_error = shown_result.get("lastError") or shown_result.get("error")
        if final_state == "succeeded":
            log_sink.write("system", "Orca Worker 执行完成", "info")
            message = "succeeded"
            ok_flag = True
            exit_code = 0
        else:
            message = str(last_error) if last_error else (
                f"Orca worker state={final_state or 'unknown'} stage={settled_stage or 'unknown'}"
            )
            log_sink.write("system", f"Orca Worker 执行失败: {message}", "error")
            ok_flag = False
            exit_code = 1
        final_wait = dict(last_wait_info)
        if final_state in SETTLED_WORKER_STATES:
            final_wait.update({"waiting": False, "reason": "", "question": "", "message_id": ""})
        metadata = self._metadata(
            dispatch_id,
            task_id,
            run_id,
            workspace_id,
            environment=environment,
            state=final_state,
            stage=settled_stage,
            **self._wait_kwargs(final_wait),
        )
        metadata.update({"state": final_state, "stage": settled_stage})
        await emit_metadata(metadata)
        return AgentRunResult(
            ok=ok_flag,
            output_text="".join(state.output_chunks),
            exit_code=exit_code,
            message=message,
            metadata=metadata,
        )

    # ------------------------------------------------------------------
    # 配置解析
    # ------------------------------------------------------------------
    def _poll_interval(self) -> float:
        raw = self.config.get("poll_interval_sec", 2.0)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 2.0
        if value <= 0:
            value = 2.0
        return min(max(value, 0.02), 30.0)

    def _effective_timeout(self, timeout_sec: int) -> int:
        try:
            provided = int(timeout_sec)
        except (TypeError, ValueError):
            provided = 0
        if provided > 0:
            return provided
        try:
            configured = int(self.config.get("timeout_sec") or 0)
        except (TypeError, ValueError):
            configured = 0
        return configured if configured > 0 else 1800

    @staticmethod
    def _wait_kwargs(wait_info: Dict[str, Any]) -> Dict[str, Any]:
        info = wait_info or {}
        return {
            "waiting_on_human": bool(info.get("waiting")),
            "wait_reason": str(info.get("reason") or ""),
            "wait_question": str(info.get("question") or ""),
            "wait_message_id": str(info.get("message_id") or ""),
            "terminal_handle": str(info.get("terminal") or ""),
        }

    def _metadata(
        self,
        dispatch_id: str,
        task_id: str,
        run_id: str,
        workspace_id: str,
        *,
        environment: str = "local",
        state: Optional[str] = None,
        stage: Optional[str] = None,
        waiting_on_human: bool = False,
        wait_reason: str = "",
        wait_question: str = "",
        wait_message_id: str = "",
        terminal_handle: str = "",
    ) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {
            "dispatch_id": dispatch_id,
            "task_id": task_id,
            "run_id": run_id,
            "workspace": workspace_id,
            "orca_dispatch_id": dispatch_id,
            "orca_task_id": task_id,
            "orca_run_id": run_id,
            "orca_workspace": workspace_id,
            "orca_environment": environment,
            "orca_waiting_on_human": bool(waiting_on_human),
            "orca_wait_reason": str(wait_reason or ""),
            "orca_wait_question": str(wait_question or ""),
            "orca_wait_message_id": str(wait_message_id or ""),
            "orca_terminal_handle": str(terminal_handle or ""),
        }
        if state is not None:
            metadata["state"] = state
            metadata["orca_worker_state"] = state
        if stage is not None:
            metadata["stage"] = stage
            metadata["orca_worker_stage"] = stage
        return metadata

    # ------------------------------------------------------------------
    # Worktree 与 Spec
    # ------------------------------------------------------------------
    async def _resolve_worktree_selector(
        self,
        binary: str,
        environment: str,
        workspace_dir: Path,
        env: Dict[str, str],
    ) -> str:
        result = await run_orca_json(
            binary,
            ["worktree", "ps", "--environment", environment, "--json"],
            timeout=15.0,
            env=env,
        )
        if result.timed_out:
            raise OrcaAdapterError("Orca worktree ps 超时，无法自动解析工作树")
        if result.returncode != 0:
            raise OrcaAdapterError(
                "Orca worktree ps 失败: "
                + _payload_error_text(result.payload, result.stderr)
            )
        if not isinstance(result.payload, dict) or result.payload.get("ok") is False:
            raise OrcaAdapterError(
                "Orca worktree ps 返回失败: "
                + _payload_error_text(result.payload, result.stderr)
            )
        if isinstance(result.payload, list):
            entries = result.payload
        elif isinstance(result.payload, dict) and isinstance(
            result.payload.get("result"), list
        ):
            entries = result.payload["result"]
        else:
            inner = extract_result(result.payload)
            entries_raw = inner.get("worktrees")
            if entries_raw is None:
                entries_raw = inner.get("items")
            entries = entries_raw if isinstance(entries_raw, list) else []
        entries = [entry for entry in entries if isinstance(entry, dict)]

        workspace_resolved = workspace_dir.resolve()
        best_entry: Optional[Dict[str, Any]] = None
        best_path: Optional[Path] = None
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_path = entry.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            try:
                entry_path = Path(raw_path).expanduser().resolve()
            except OSError:
                continue
            if entry_path == workspace_resolved or entry_path in workspace_resolved.parents:
                if best_path is None or len(entry_path.parts) > len(best_path.parts):
                    best_path = entry_path
                    best_entry = entry
        if best_entry is None:
            raise OrcaAdapterError(
                f"未找到包含工作目录 {workspace_resolved} 的 Orca 工作树，"
                "请检查该目录是否已在 Orca 中打开，或显式配置 config.worktree"
            )
        address = best_entry.get("address")
        if isinstance(address, dict):
            selector = address.get("worktree")
            if isinstance(selector, str) and selector.strip():
                return selector.strip()
        return f"path:{best_entry.get('path')}"

    def _write_spec_file(
        self,
        workspace_dir: Path,
        prompt: str,
        output_schema: Optional[Dict[str, Any]],
    ) -> Path:
        flow_dir = workspace_dir / ".ai-dev-flow"
        flow_dir.mkdir(parents=True, exist_ok=True)
        spec_file = flow_dir / "orca_spec.md"
        output_file = flow_dir / "step_output.json"
        workspace_text = str(workspace_dir)
        structured_line = ""
        if output_schema is not None:
            structured_line = (
                f"- 本任务要求输出结构化 JSON：请将最终 JSON 对象写入 `{output_file}`，"
                "不要在 JSON 前后添加额外说明。\n"
            )
        else:
            structured_line = (
                f"- 如果任务要求输出结构化 JSON，请将其写入 `{output_file}`。\n"
            )
        preamble = (
            "# 工作目录约束（必须严格遵守）\n"
            f"- 你的所有文件读取、修改、创建、删除和 git 命令都必须严格限定在工作目录 `{workspace_text}` 内。\n"
            f"- 禁止读取、修改或删除 `{workspace_text}` 之外的任何文件或仓库，也不要切换出该目录执行 git 操作。\n"
            f"{structured_line}"
            "\n---\n\n"
        )
        spec_file.write_text(preamble + (prompt or ""), encoding="utf-8")
        return spec_file

    @staticmethod
    def _task_title(prompt: str) -> str:
        for line in (prompt or "").splitlines():
            text = " ".join(line.strip().split())
            if text:
                return text[:80]
        return "ai-dev-flow step"

    def _build_start_args(
        self,
        *,
        environment: str,
        caller_handle: str,
        spec_file: Path,
        selector: str,
        agent: str,
        task_title: str,
    ) -> List[str]:
        args: List[str] = [
            "orchestration",
            "worker-start",
            "--environment",
            environment,
        ]
        if caller_handle:
            args.extend(["--from", caller_handle])
        args.extend(
            [
                "--spec-file",
                str(spec_file),
                "--worktree",
                selector,
                "--agent",
                agent,
            ]
        )
        model = str(self.config.get("model") or "").strip()
        effort = str(self.config.get("effort") or "").strip()
        if model:
            args.extend(["--model", model])
            if effort:
                args.extend(["--effort", effort])
        on_value = str(self.config.get("on") or "").strip()
        if on_value:
            args.extend(["--on", on_value])
        if bool(self.config.get("keep_open", False)):
            args.append("--keep-open")
        args.extend(["--task-title", task_title, "--json"])
        return args

    # ------------------------------------------------------------------
    # 轮询读取与 Worker 控制
    # ------------------------------------------------------------------
    async def _show_worker(
        self,
        binary: str,
        environment: str,
        dispatch_id: str,
        env: Dict[str, str],
        state: "_PollState",
        log_sink: LogSink,
    ) -> Optional[Dict[str, Any]]:
        result = await run_orca_json(
            binary,
            [
                "orchestration",
                "worker-show",
                "--environment",
                environment,
                "--dispatch",
                dispatch_id,
                "--json",
            ],
            timeout=20.0,
            env=env,
        )
        if result.timed_out or result.returncode != 0:
            error_text = _payload_error_text(result.payload, result.stderr)
            state.warn_once(f"worker-show: {error_text}", log_sink)
            return None
        if not isinstance(result.payload, dict) or result.payload.get("ok") is False:
            error_text = _payload_error_text(result.payload, result.stderr)
            state.warn_once(f"worker-show: {error_text}", log_sink)
            return None
        inner = extract_result(result.payload)
        # worker-show --json 精简视图使用 state/stage/waitingOnHuman；
        # 兼容原始结构 result.worker.state / observation.agentWait。
        if "state" not in inner and isinstance(inner.get("worker"), dict):
            worker = inner["worker"]
            inner = {**inner, "state": worker.get("state"), "stage": worker.get("stage")}
        return inner

    async def _read_and_process(
        self,
        binary: str,
        environment: str,
        dispatch_id: str,
        env: Dict[str, str],
        state: "_PollState",
        log_sink: LogSink,
    ) -> int:
        args: List[str] = [
            "orchestration",
            "worker-read",
            "--environment",
            environment,
            "--dispatch",
            dispatch_id,
            "--limit",
            "50",
            "--json",
        ]
        if state.cursor is not None:
            args.extend(["--cursor", state.cursor])
        result = await run_orca_json(binary, args, timeout=20.0, env=env)
        raw_output = f"{result.stdout}\n{result.stderr}"
        if "source_changed" in raw_output:
            state.cursor = None
            state.warn_once("worker-read cursor source_changed，已重置游标", log_sink)
            return 0
        if result.timed_out or result.returncode != 0:
            error_text = _payload_error_text(result.payload, result.stderr)
            state.warn_once(f"worker-read: {error_text}", log_sink)
            return 0
        if not isinstance(result.payload, dict) or result.payload.get("ok") is False:
            error_text = _payload_error_text(result.payload, result.stderr)
            state.warn_once(f"worker-read: {error_text}", log_sink)
            return 0
        inner = extract_result(result.payload)
        new_cursor = inner.get("cursor")
        if new_cursor not in (None, ""):
            state.cursor = str(new_cursor)

        added = 0
        messages = self._extract_transcript_messages(inner)
        if messages:
            added += self._process_messages(messages, state, log_sink)
        else:
            added += self._process_terminal_tail(inner, state, log_sink)
        return added

    @staticmethod
    def _extract_transcript_messages(result: Dict[str, Any]) -> List[Dict[str, Any]]:
        transcript = result.get("transcript")
        if isinstance(transcript, dict):
            raw = transcript.get("messages")
            if isinstance(raw, list):
                return [item for item in raw if isinstance(item, dict)]
        raw_messages = result.get("messages")
        if isinstance(raw_messages, list):
            return [item for item in raw_messages if isinstance(item, dict)]
        return []

    def _process_messages(
        self,
        messages: List[Dict[str, Any]],
        state: "_PollState",
        log_sink: LogSink,
    ) -> int:
        added = 0
        for message in messages:
            key = _message_key(message)
            if key in state.seen_messages:
                continue
            state.seen_messages.add(key)
            added += 1
            role = str(message.get("role") or message.get("type") or "").lower()
            blocks = _message_blocks(message)
            if not blocks:
                continue
            for block in blocks:
                block_type = str(block.get("type") or "").lower()
                if block_type in ("text", "reasoning"):
                    text = str(block.get("text") or block.get("content") or "")
                    if not text:
                        continue
                    if block_type == "reasoning" or role == "reasoning":
                        log_sink.write("stderr", f"[thinking] {text}", "info")
                    elif role == "assistant" or (role in ("", "text") and block_type == "text"):
                        state.output_chunks.append(text)
                        log_sink.write("stdout", text, "info")
                    elif role == "system":
                        log_sink.write("system", text, "info")
                    elif role == "tool":
                        log_sink.write("stderr", text, "info")
                    # user 消息为输入回显，不写入执行日志
                elif block_type == "tool-call":
                    name = str(
                        block.get("name")
                        or block.get("tool")
                        or block.get("toolName")
                        or "tool"
                    )
                    raw_input = block.get("input")
                    if raw_input is None:
                        raw_input = block.get("arguments")
                    if raw_input is None:
                        raw_input = block.get("args")
                    summary = _summarize_tool_input(raw_input)
                    text = f"[tool] {name}" + (f" {summary}" if summary else "")
                    log_sink.write("system", text, "info")
                    if block.get("isError") is True or block.get("is_error") is True:
                        log_sink.write("stderr", f"[tool error] {name}", "error")
                elif block_type == "tool-result":
                    is_error = bool(
                        block.get("isError")
                        or block.get("is_error")
                        or block.get("error")
                    )
                    output = block.get("output")
                    if output is None:
                        output = block.get("result")
                    if output is None:
                        output = block.get("content")
                    if isinstance(output, (dict, list)):
                        output = json.dumps(output, ensure_ascii=False)
                    output_text = str(output or "")
                    if is_error:
                        log_sink.write("stderr", f"[tool error] {output_text}", "error")
                elif block_type == "image-ref":
                    url = block.get("url") or block.get("path") or ""
                    if url:
                        log_sink.write("system", f"[image] {url}", "info")
        return added

    def _process_terminal_tail(
        self,
        result: Dict[str, Any],
        state: "_PollState",
        log_sink: LogSink,
    ) -> int:
        tail_raw = None
        terminal = result.get("terminal")
        if isinstance(terminal, dict):
            tail_raw = terminal.get("tail")
            if tail_raw is None:
                tail_raw = terminal.get("lines")
        if tail_raw is None:
            tail_raw = result.get("lines")
        if not isinstance(tail_raw, list):
            return 0
        tail = [str(item) for item in tail_raw]
        previous = state.terminal_tail
        if tail == previous:
            return 0
        if previous and len(tail) > len(previous) and tail[: len(previous)] == previous:
            new_lines = tail[len(previous) :]
        else:
            new_lines = tail
        state.terminal_tail = tail
        for line in new_lines:
            state.output_chunks.append(line + "\n")
            log_sink.write("stdout", line, "info")
        return len(new_lines)

    async def _stop_worker(
        self,
        binary: str,
        environment: str,
        dispatch_id: str,
        env: Dict[str, str],
        log_sink: LogSink,
    ) -> None:
        try:
            result = await run_orca_json(
                binary,
                [
                    "orchestration",
                    "worker-stop",
                    "--environment",
                    environment,
                    "--dispatch",
                    dispatch_id,
                    "--json",
                ],
                timeout=15.0,
                env=env,
            )
            if result.timed_out or result.returncode != 0:
                log_sink.write(
                    "system",
                    "Orca worker-stop 返回失败（best-effort）: "
                    + _payload_error_text(result.payload, result.stderr),
                    "warning",
                )
        except Exception as exc:  # noqa: BLE001 - 停止操作必须 best-effort
            log_sink.write("system", f"Orca worker-stop 异常（best-effort）: {exc}", "warning")


class _PollState:
    def __init__(self) -> None:
        self.cursor: Optional[str] = None
        self.seen_messages: set = set()
        self.output_chunks: List[str] = []
        self.terminal_tail: List[str] = []
        self.warned_waiting: bool = False
        self.warned_errors: set = set()

    def warn_if_waiting_human(self, show_result: Dict[str, Any], log_sink: LogSink) -> None:
        if self.warned_waiting:
            return
        waiting_flag = show_result.get("waitingOnHuman")
        wait_desc = ""
        observation = show_result.get("observation")
        if isinstance(observation, dict):
            agent_wait = observation.get("agentWait")
            if agent_wait:
                if isinstance(agent_wait, dict):
                    wait_desc = str(
                        agent_wait.get("reason")
                        or agent_wait.get("source")
                        or "interactive prompt"
                    )
                else:
                    wait_desc = str(agent_wait)
        if isinstance(waiting_flag, str):
            lowered = waiting_flag.strip().lower()
            if lowered not in ("", "none", "unknown", "false", "null"):
                wait_desc = wait_desc or waiting_flag.strip()
        elif waiting_flag is True:
            wait_desc = wait_desc or "interactive prompt"
        if wait_desc:
            self.warned_waiting = True
            log_sink.write(
                "system",
                f"Orca Worker 正在等待人工交互: {wait_desc}",
                "warning",
            )

    def warn_once(self, text: str, log_sink: LogSink) -> None:
        if text in self.warned_errors:
            return
        self.warned_errors.add(text)
        log_sink.write("system", text, "warning")
