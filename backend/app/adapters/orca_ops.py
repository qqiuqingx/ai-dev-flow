"""Orca CLI 控制类操作：一键打开 Worktree/Diff、聚焦 Worker 会话与中继人工指令。

所有子进程调用均通过 ``run_orca_json`` 以参数列表方式执行（``create_subprocess_exec``），
禁止 shell 拼接；路径参数在服务端完成目录边界校验，避免路径穿越。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .agents.orca import (
    OrcaCommandResult,
    extract_result,
    extract_wait_info,
    orca_cli_env,
    payload_error_text,
    run_orca_json,
)

VALID_OPEN_MODES = ("worktree", "diff")
VALID_STEP_OPEN_MODES = ("auto", "session", "worktree", "diff")
DEFAULT_TIMEOUT_SEC = 25.0


class OrcaControlError(Exception):
    """Orca 控制类接口的可结构化错误。"""

    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        http_status: int = 502,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.http_status = http_status


def _compact(text: Any, limit: int = 4000) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[: limit - 3] + "..."


def validate_environment(value: Optional[str]) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "local"
    if len(raw) > 128:
        raise OrcaControlError(
            "VALIDATION_ERROR",
            "environment 长度不能超过 128",
            {"field": "environment"},
            400,
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw) or raw.startswith("-"):
        raise OrcaControlError(
            "VALIDATION_ERROR",
            "environment 包含非法字符",
            {"field": "environment"},
            400,
        )
    return raw


def resolve_worktree_dir(worktree_path: Optional[str]) -> Path:
    raw = str(worktree_path or "").strip()
    if not raw:
        raise OrcaControlError(
            "PRECONDITION_FAILED",
            "Run 尚未创建 Worktree 目录",
            {"field": "worktree_path"},
            412,
        )
    try:
        resolved = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise OrcaControlError(
            "PRECONDITION_FAILED",
            f"Worktree 路径无效: {exc}",
            {"field": "worktree_path"},
            412,
        ) from exc
    if not resolved.exists() or not resolved.is_dir():
        raise OrcaControlError(
            "PRECONDITION_FAILED",
            f"Worktree 目录不存在或不是目录: {raw}",
            {"field": "worktree_path"},
            412,
        )
    return resolved


def resolve_relative_file(root: Path, raw_file: str) -> str:
    """校验 file 为 worktree 内部的相对路径（严格防路径穿越与符号链接逃逸）。"""
    raw = str(raw_file or "").strip()
    if not raw:
        raise OrcaControlError(
            "VALIDATION_ERROR", "file 不能为空", {"field": "file"}, 400
        )
    if "\x00" in raw:
        raise OrcaControlError(
            "VALIDATION_ERROR", "file 包含非法字符", {"field": "file"}, 400
        )
    candidate_path = Path(raw)
    if candidate_path.is_absolute() or raw.startswith("~"):
        raise OrcaControlError(
            "VALIDATION_ERROR",
            "file 必须是 worktree 内的相对路径",
            {"field": "file"},
            400,
        )
    root_resolved = root.resolve()
    try:
        resolved = (root_resolved / candidate_path).resolve()
    except OSError as exc:
        raise OrcaControlError(
            "VALIDATION_ERROR", f"file 路径无效: {exc}", {"field": "file"}, 400
        ) from exc
    try:
        relative = resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise OrcaControlError(
            "VALIDATION_ERROR",
            "file 超出 worktree 目录范围（禁止路径穿越）",
            {"field": "file"},
            400,
        ) from exc
    if not relative.parts:
        raise OrcaControlError(
            "VALIDATION_ERROR", "file 不能指向 worktree 根目录", {"field": "file"}, 400
        )
    if resolved.exists() and resolved.is_dir():
        raise OrcaControlError(
            "VALIDATION_ERROR", "file 不能是目录", {"field": "file"}, 400
        )
    return relative.as_posix()


def _payload_error_code(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict) and error.get("code"):
        return str(error.get("code"))
    if isinstance(payload.get("code"), str):
        return payload["code"]
    inner = payload.get("result")
    if isinstance(inner, dict):
        inner_error = inner.get("error")
        if isinstance(inner_error, dict) and inner_error.get("code"):
            return str(inner_error.get("code"))
    return ""


def command_record(args: Sequence[str], result: OrcaCommandResult) -> Dict[str, Any]:
    payload = result.payload
    payload_ok = not (isinstance(payload, dict) and payload.get("ok") is False)
    ok = bool(result.returncode == 0 and not result.timed_out and payload_ok)
    return {
        "argv": ["orca", *[str(item) for item in args]],
        "returncode": result.returncode,
        "timed_out": bool(result.timed_out),
        "ok": ok,
        "error": None if ok else payload_error_text(payload, result.stderr),
        "stdout": _compact(result.stdout),
        "stderr": _compact(result.stderr),
        "payload": payload,
    }


async def _run_command(
    binary: str,
    args: Sequence[str],
    timeout: float,
) -> OrcaCommandResult:
    return await run_orca_json(
        binary,
        [str(item) for item in args],
        timeout=timeout,
        env=orca_cli_env(),
    )


def _should_try_register_worktree(record: Dict[str, Any]) -> bool:
    if record.get("timed_out") or record.get("returncode") == 127:
        return False
    code = _payload_error_code(record.get("payload")).lower()
    if code in (
        "selector_not_found",
        "worktree_not_found",
        "workspace_not_found",
        "not_found",
    ):
        return True
    text = f"{record.get('stderr') or ''} {record.get('stdout') or ''}".lower()
    return "selector_not_found" in text


def _open_success(
    *,
    mode: str,
    environment: str,
    worktree_path: Path,
    file: Optional[str],
    attempts: List[Dict[str, Any]],
    result: Dict[str, Any],
    degraded: bool,
) -> Dict[str, Any]:
    return {
        "ok": True,
        "mode": mode,
        "environment": environment,
        "worktree_path": str(worktree_path),
        "file": file,
        "degraded": degraded,
        "attempts": attempts,
        "result": result,
        "command": result.get("argv"),
    }


async def open_in_orca(
    binary: str,
    *,
    worktree_path: Optional[str],
    mode: Optional[str] = None,
    file: Optional[str] = None,
    environment: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> Dict[str, Any]:
    """在 Orca 中打开 Worktree 目录，或以 Diff/Edit 模式打开变更文件。"""
    env = validate_environment(environment)
    root = resolve_worktree_dir(worktree_path)
    mode_value = (mode or "worktree").strip().lower()
    if mode_value not in VALID_OPEN_MODES:
        raise OrcaControlError(
            "VALIDATION_ERROR",
            "mode 只能是 worktree 或 diff",
            {"field": "mode"},
            400,
        )
    relative_file: Optional[str] = None
    if file is not None and str(file).strip():
        relative_file = resolve_relative_file(root, str(file))

    selector = f"path:{root}"
    attempts: List[Dict[str, Any]] = []

    async def attempt(args: List[str]) -> Dict[str, Any]:
        result = await _run_command(binary, args, timeout)
        record = command_record(args, result)
        attempts.append(record)
        return record

    def primary_args() -> List[str]:
        if mode_value == "diff":
            if relative_file:
                return [
                    "file",
                    "diff",
                    relative_file,
                    "--worktree",
                    selector,
                    "--focus",
                    "--environment",
                    env,
                    "--json",
                ]
            return [
                "file",
                "open-changed",
                "--mode",
                "diff",
                "--worktree",
                selector,
                "--focus",
                "--environment",
                env,
                "--json",
            ]
        if relative_file:
            return [
                "file",
                "open",
                relative_file,
                "--worktree",
                selector,
                "--focus",
                "--environment",
                env,
                "--json",
            ]
        return [
            "worktree",
            "activate",
            "--worktree",
            selector,
            "--environment",
            env,
            "--json",
        ]

    primary = await attempt(primary_args())
    if primary["ok"]:
        return _open_success(
            mode=mode_value,
            environment=env,
            worktree_path=root,
            file=relative_file,
            attempts=attempts,
            result=primary,
            degraded=False,
        )

    if _should_try_register_worktree(primary):
        registered = await attempt(
            [
                "repo",
                "add",
                "--path",
                str(root),
                "--kind",
                "git",
                "--environment",
                env,
                "--json",
            ]
        )
        if registered["ok"]:
            second = await attempt(primary_args())
            if second["ok"]:
                return _open_success(
                    mode=mode_value,
                    environment=env,
                    worktree_path=root,
                    file=relative_file,
                    attempts=attempts,
                    result=second,
                    degraded=True,
                )
            if mode_value == "worktree" and not relative_file:
                third = await attempt(
                    [
                        "file",
                        "open-changed",
                        "--mode",
                        "edit",
                        "--worktree",
                        selector,
                        "--focus",
                        "--environment",
                        env,
                        "--json",
                    ]
                )
                if third["ok"]:
                    return _open_success(
                        mode=mode_value,
                        environment=env,
                        worktree_path=root,
                        file=relative_file,
                        attempts=attempts,
                        result=third,
                        degraded=True,
                    )

    last = attempts[-1]
    raise OrcaControlError(
        "UPSTREAM_ERROR",
        f"在 Orca 打开失败: {last.get('error') or 'orca 命令执行失败'}",
        {
            "mode": mode_value,
            "environment": env,
            "worktree_path": str(root),
            "file": relative_file,
            "attempts": attempts,
        },
        502,
    )


async def fetch_worker_show(
    binary: str,
    *,
    dispatch_id: str,
    environment: Optional[str] = None,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    env = validate_environment(environment)
    args = [
        "orchestration",
        "worker-show",
        "--environment",
        env,
        "--dispatch",
        dispatch_id,
        "--json",
    ]
    result = await _run_command(binary, args, timeout)
    record = command_record(args, result)
    inner: Dict[str, Any] = {}
    wait_info: Dict[str, Any] = {
        "waiting": False,
        "reason": "",
        "question": "",
        "message_id": "",
        "terminal": "",
    }
    if record["ok"]:
        parsed = extract_result(result.payload)
        if isinstance(parsed, dict):
            inner = parsed
            if "state" not in inner and isinstance(inner.get("worker"), dict):
                worker = inner["worker"]
                inner = {**inner, "state": worker.get("state"), "stage": worker.get("stage")}
            wait_info = extract_wait_info(inner)
    return {
        "ok": record["ok"],
        "record": record,
        "inner": inner,
        "wait": wait_info,
        "state": inner.get("state") if isinstance(inner, dict) else None,
        "stage": inner.get("stage") if isinstance(inner, dict) else None,
        "terminal": wait_info.get("terminal") or "",
    }


def _send_success(
    *,
    method: str,
    dispatch_id: str,
    task_id: str,
    environment: str,
    subject: str,
    message_type: str,
    reply_id: Optional[str],
    attempts: List[Dict[str, Any]],
    result: Dict[str, Any],
    reply_fallback: bool,
) -> Dict[str, Any]:
    return {
        "ok": True,
        "method": method,
        "dispatch_id": dispatch_id,
        "task_id": task_id or None,
        "environment": environment,
        "subject": subject,
        "message_type": message_type,
        "reply_id": reply_id,
        "reply_fallback": bool(reply_fallback),
        "degraded": bool(reply_fallback),
        "attempts": attempts,
        "result": result,
        "command": result.get("argv"),
    }


async def send_orca_message(
    binary: str,
    *,
    dispatch_id: Optional[str],
    task_id: Optional[str] = None,
    environment: Optional[str] = None,
    message: str,
    subject: Optional[str] = None,
    message_type: Optional[str] = None,
    reply_id: Optional[str] = None,
    interrupt: bool = False,
    delivery: Optional[str] = None,
    caller_handle: Optional[str] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    """通过 orca orchestration reply/send 向指定 Worker 发送人工指令或答复。"""
    env = validate_environment(environment)
    text = str(message or "").strip()
    if not text:
        raise OrcaControlError(
            "VALIDATION_ERROR", "message 不能为空", {"field": "message"}, 400
        )
    dispatch = str(dispatch_id or "").strip()
    task = str(task_id or "").strip()
    reply = str(reply_id or "").strip() or None
    if not dispatch and not reply:
        raise OrcaControlError(
            "PRECONDITION_FAILED",
            "step 缺少 orca_dispatch_id 与待回复的 Orca 消息 ID",
            {"field": "orca_dispatch_id"},
            412,
        )
    msg_type = (message_type or "question").strip().lower()
    subject_value = " ".join(str(subject or "").split())
    if not subject_value:
        subject_value = f"ai-dev-flow 人工指令 · {dispatch or 'worker'}"
    subject_value = subject_value[:200]
    caller = str(caller_handle or "").strip()

    attempts: List[Dict[str, Any]] = []

    async def attempt(args: List[str]) -> Dict[str, Any]:
        result = await _run_command(binary, args, timeout)
        record = command_record(args, result)
        attempts.append(record)
        return record

    if reply:
        reply_args = [
            "orchestration",
            "reply",
            "--id",
            reply,
            "--body",
            text,
            "--environment",
            env,
            "--json",
        ]
        if caller:
            reply_args = reply_args[:-1] + ["--from", caller, "--json"]
        reply_record = await attempt(reply_args)
        if reply_record["ok"]:
            return _send_success(
                method="reply",
                dispatch_id=dispatch,
                task_id=task,
                environment=env,
                subject=subject_value,
                message_type=msg_type,
                reply_id=reply,
                attempts=attempts,
                result=reply_record,
                reply_fallback=False,
            )

    if not dispatch:
        last = attempts[-1]
        raise OrcaControlError(
            "UPSTREAM_ERROR",
            f"向 Orca Worker 回复失败: {last.get('error') or 'orca 命令执行失败'}",
            {
                "dispatch_id": dispatch or None,
                "reply_id": reply,
                "environment": env,
                "attempts": attempts,
            },
            502,
        )

    send_args: List[str] = [
        "orchestration",
        "send",
        "--to",
        f"dispatch:{dispatch}",
        "--subject",
        subject_value,
        "--body",
        text,
        "--type",
        msg_type,
    ]
    if task:
        send_args.extend(["--task-id", task])
    send_args.extend(["--dispatch-id", dispatch])
    if caller:
        send_args.extend(["--from", caller])
    if interrupt:
        send_args.append("--interrupt")
    if delivery:
        send_args.extend(["--delivery", delivery])
    if env != "local":
        send_args.extend(["--on", env])
    send_args.append("--json")
    send_record = await attempt(send_args)
    if send_record["ok"]:
        return _send_success(
            method="send",
            dispatch_id=dispatch,
            task_id=task,
            environment=env,
            subject=subject_value,
            message_type=msg_type,
            reply_id=reply,
            attempts=attempts,
            result=send_record,
            reply_fallback=bool(reply),
        )

    last = attempts[-1]
    raise OrcaControlError(
        "UPSTREAM_ERROR",
        f"向 Orca Worker 发送指令失败: {last.get('error') or 'orca 命令执行失败'}",
        {
            "dispatch_id": dispatch,
            "reply_id": reply,
            "environment": env,
            "attempts": attempts,
        },
        502,
    )


async def focus_or_open_step(
    binary: str,
    *,
    worktree_path: Optional[str],
    environment: Optional[str] = None,
    terminal_handle: Optional[str] = None,
    mode: Optional[str] = None,
    file: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> Dict[str, Any]:
    """优先聚焦 Orca Worker 终端；不可用时优雅降级为打开 Worktree / Diff。"""
    env = validate_environment(environment)
    mode_value = (mode or "auto").strip().lower()
    if mode_value not in VALID_STEP_OPEN_MODES:
        raise OrcaControlError(
            "VALIDATION_ERROR",
            "mode 只能是 auto、session、worktree 或 diff",
            {"field": "mode"},
            400,
        )
    handle = str(terminal_handle or "").strip()
    attempts: List[Dict[str, Any]] = []
    if mode_value in ("auto", "session") and handle:
        args = [
            "terminal",
            "switch",
            "--terminal",
            handle,
            "--environment",
            env,
            "--json",
        ]
        result = await _run_command(binary, args, timeout)
        record = command_record(args, result)
        attempts.append(record)
        if record["ok"]:
            return {
                "ok": True,
                "degraded": False,
                "focused_terminal": True,
                "terminal_handle": handle,
                "mode": "session",
                "environment": env,
                "worktree_path": str(Path(worktree_path).expanduser().resolve())
                if worktree_path
                else None,
                "file": None,
                "attempts": attempts,
                "result": record,
                "command": record.get("argv"),
            }

    fallback_mode = "diff" if mode_value == "diff" else "worktree"
    try:
        opened = await open_in_orca(
            binary,
            worktree_path=worktree_path,
            mode=fallback_mode,
            file=file,
            environment=env,
            timeout=timeout,
        )
    except OrcaControlError as exc:
        details = dict(exc.details or {})
        details["attempts"] = attempts + list(details.get("attempts") or [])
        details["terminal_handle"] = handle or None
        raise OrcaControlError(exc.code, exc.message, details, exc.http_status) from exc

    return {
        "ok": True,
        "degraded": True,
        "focused_terminal": False,
        "terminal_handle": handle or None,
        "mode": opened["mode"],
        "environment": env,
        "worktree_path": opened["worktree_path"],
        "file": opened["file"],
        "attempts": attempts + opened["attempts"],
        "result": opened["result"],
        "command": opened["command"],
        "fallback_reason": (
            attempts[-1].get("error") if attempts else "未记录 Orca 终端句柄"
        ),
    }
