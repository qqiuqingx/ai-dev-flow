"""Orca 深度联动接口：一键打开、会话中继与步骤级聚焦。"""
from __future__ import annotations

import logging
from typing import Any, Dict, NoReturn, Optional

from fastapi import APIRouter, Request

from .common import AppContext, ok
from ..adapters import orca_ops
from ..adapters.agents.orca import locate_orca_bin, resolve_orca_caller_handle
from ..adapters.orca_ops import (
    OrcaControlError,
    validate_environment,
)
from ..db.database import parse_profile_row
from ..db.models import (
    ORCA_DELIVERY_MODES,
    ORCA_MESSAGE_TYPES,
    ORCA_OPEN_MODES,
    ORCA_STEP_OPEN_MODES,
    OpenInOrcaRequest,
    OrcaOpenRequest,
    OrcaSendRequest,
)
from ..db.serializers import normalize_step_metrics
from ..errors import ApiError, not_found, precondition_failed, upstream_error, validation_error
from ..utils import json_loads

logger = logging.getLogger("ai_dev_flow")

router = APIRouter(prefix="/api/v1/runs", tags=["orca"])


def _require_run(ctx: AppContext, run_id: str) -> Dict[str, Any]:
    row = ctx.db.get_run(run_id)
    if row is None:
        raise not_found("Run 不存在")
    return row


def _require_step(ctx: AppContext, run_id: str, step_id: str) -> Dict[str, Any]:
    _require_run(ctx, run_id)
    step = ctx.db.get_step(step_id)
    if step is None or step.get("run_id") != run_id:
        raise not_found("Step 不存在")
    return step


def _orca_profile_config(
    ctx: AppContext, profile_id: Optional[str] = None
) -> Dict[str, Any]:
    if profile_id:
        row = ctx.db.get_profile(str(profile_id))
        if row is not None:
            profile = parse_profile_row(row)
            if profile.get("adapter_type") == "orca":
                return dict(profile.get("config") or {})
    orca_configs: list = []
    for row in ctx.db.list_profiles():
        profile = parse_profile_row(row)
        if profile.get("adapter_type") == "orca" and profile.get("enabled"):
            orca_configs.append(dict(profile.get("config") or {}))
    for config in orca_configs:
        if str(config.get("orca_bin") or "").strip():
            return config
    if orca_configs:
        return orca_configs[0]
    return {}


def _require_orca_binary(config: Dict[str, Any]) -> str:
    binary = locate_orca_bin(config)
    if not binary:
        raise upstream_error(
            "未找到 orca 可执行文件（可配置 Orca Agent Profile 的 orca_bin 或 ORCA_CLI_COMMAND）",
            field="orca_bin",
        )
    return binary


def _step_metrics(step: Dict[str, Any]) -> Dict[str, Any]:
    metrics = normalize_step_metrics(json_loads(step.get("metrics_json"), None))
    return metrics if isinstance(metrics, dict) else {}


def _raise_control(exc: OrcaControlError) -> NoReturn:
    raise ApiError(
        exc.http_status,
        exc.code,
        exc.message,
        exc.details or None,
    )


def _append_step_log(
    ctx: AppContext,
    run_id: str,
    step_id: str,
    text: str,
    level: str = "info",
) -> None:
    try:
        ctx.log_store.append_line(run_id, step_id, text, stream="system", level=level)
    except Exception as exc:  # noqa: BLE001 - 日志写入 best-effort，不影响接口结果
        logger.warning("写入 Orca 人工指令日志失败: %s", exc)


@router.post("/{run_id}/open-in-orca")
async def open_run_in_orca(
    run_id: str,
    request: Request,
    body: Optional[OpenInOrcaRequest] = None,
):
    ctx = AppContext(request)
    run = _require_run(ctx, run_id)
    payload = body or OpenInOrcaRequest()
    mode = (payload.mode or "worktree").strip().lower()
    if mode not in ORCA_OPEN_MODES:
        raise validation_error(
            f"mode 只能是 {list(ORCA_OPEN_MODES)}", field="mode"
        )
    environment = payload.environment or "local"
    try:
        environment = validate_environment(environment)
    except OrcaControlError as exc:
        _raise_control(exc)
    config = _orca_profile_config(ctx)
    binary = _require_orca_binary(config)
    try:
        result = await orca_ops.open_in_orca(
            binary,
            worktree_path=run.get("worktree_path"),
            mode=mode,
            file=payload.file,
            environment=environment,
        )
    except OrcaControlError as exc:
        _raise_control(exc)
    return ok({"run_id": run_id, **result})


@router.post("/{run_id}/steps/{step_id}/orca-send")
async def send_step_orca_message(
    run_id: str,
    step_id: str,
    body: OrcaSendRequest,
    request: Request,
):
    ctx = AppContext(request)
    run = _require_run(ctx, run_id)
    step = _require_step(ctx, run_id, step_id)
    message = str(body.message or "").strip()
    if not message:
        raise validation_error("message 不能为空", field="message")
    if len(message) > 10000:
        raise validation_error("message 长度不能超过 10000", field="message")
    metrics = _step_metrics(step)
    dispatch_id = str(
        metrics.get("orca_dispatch_id") or metrics.get("dispatch_id") or ""
    ).strip()
    task_id = str(metrics.get("orca_task_id") or metrics.get("task_id") or "").strip()
    reply_id = str(body.message_id or "").strip() or None
    if reply_id is None and body.use_reply is not False:
        candidate = str(metrics.get("orca_wait_message_id") or "").strip()
        if candidate:
            reply_id = candidate
    if not dispatch_id and not reply_id:
        raise precondition_failed(
            "该 Step 未记录 Orca 会话（缺少 orca_dispatch_id）",
            field="orca_dispatch_id",
        )
    msg_type = (body.type or "question").strip().lower()
    if msg_type not in ORCA_MESSAGE_TYPES:
        raise validation_error(
            f"type 只能是 {list(ORCA_MESSAGE_TYPES)}", field="type"
        )
    delivery: Optional[str] = None
    if body.delivery is not None:
        delivery = body.delivery.strip().lower()
        if delivery not in ORCA_DELIVERY_MODES:
            raise validation_error(
                f"delivery 只能是 {list(ORCA_DELIVERY_MODES)}", field="delivery"
            )

    config = _orca_profile_config(ctx, step.get("agent_profile_id"))
    binary = _require_orca_binary(config)
    caller_handle = resolve_orca_caller_handle(config)
    environment = (
        body.environment
        or metrics.get("orca_environment")
        or config.get("environment")
        or "local"
    )
    try:
        environment = validate_environment(environment)
    except OrcaControlError as exc:
        _raise_control(exc)

    subject = " ".join(str(body.subject or "").split())
    if not subject:
        subject = f"ai-dev-flow 人工指令 · {run_id}"
    iteration = int(step.get("iteration") or run.get("iteration") or 1)
    try:
        result = await orca_ops.send_orca_message(
            binary,
            dispatch_id=dispatch_id or None,
            task_id=task_id or None,
            environment=environment,
            message=message,
            subject=subject,
            message_type=msg_type,
            reply_id=reply_id,
            interrupt=bool(body.interrupt),
            delivery=delivery,
            caller_handle=caller_handle,
        )
    except OrcaControlError as exc:
        _append_step_log(
            ctx,
            run_id,
            step_id,
            f"Orca 人工指令发送失败（dispatch={dispatch_id or '-'}）: {exc.message}",
            "error",
        )
        ctx.db.add_human_action(
            run_id,
            iteration,
            "orca_send",
            comment=message,
            payload={
                "step_id": step_id,
                "dispatch_id": dispatch_id or None,
                "method": None,
                "reply_id": reply_id,
                "subject": subject,
                "message_type": msg_type,
                "environment": environment,
                "ok": False,
                "error": exc.message,
            },
        )
        _raise_control(exc)

    method = result.get("method")
    _append_step_log(
        ctx,
        run_id,
        step_id,
        f"[Orca 人工指令] 已通过 {method} 发送至 dispatch={dispatch_id or '-'}: {message}",
        "info",
    )
    record = result.get("result") or {}
    if record.get("error"):
        _append_step_log(
            ctx,
            run_id,
            step_id,
            f"Orca {method} 返回警告: {record.get('error')}",
            "warning",
        )
    action = ctx.db.add_human_action(
        run_id,
        iteration,
        "orca_send",
        comment=message,
        payload={
            "step_id": step_id,
            "dispatch_id": dispatch_id or None,
            "method": method,
            "reply_id": result.get("reply_id"),
            "subject": subject,
            "message_type": msg_type,
            "environment": environment,
            "ok": True,
            "returncode": record.get("returncode"),
            "reply_fallback": bool(result.get("reply_fallback")),
        },
    )
    return ok(
        {
            "run_id": run_id,
            "step_id": step_id,
            "human_action_id": action.get("id"),
            **result,
        }
    )


@router.post("/{run_id}/steps/{step_id}/orca-open")
async def open_step_in_orca(
    run_id: str,
    step_id: str,
    request: Request,
    body: Optional[OrcaOpenRequest] = None,
):
    ctx = AppContext(request)
    run = _require_run(ctx, run_id)
    step = _require_step(ctx, run_id, step_id)
    payload = body or OrcaOpenRequest()
    mode = (payload.mode or "auto").strip().lower()
    if mode not in ORCA_STEP_OPEN_MODES:
        raise validation_error(
            f"mode 只能是 {list(ORCA_STEP_OPEN_MODES)}", field="mode"
        )
    metrics = _step_metrics(step)
    dispatch_id = str(
        metrics.get("orca_dispatch_id") or metrics.get("dispatch_id") or ""
    ).strip()
    config = _orca_profile_config(ctx, step.get("agent_profile_id"))
    binary = _require_orca_binary(config)
    environment = (
        payload.environment
        or metrics.get("orca_environment")
        or config.get("environment")
        or "local"
    )
    try:
        environment = validate_environment(environment)
    except OrcaControlError as exc:
        _raise_control(exc)

    terminal_handle = str(metrics.get("orca_terminal_handle") or "").strip()
    worker_show_record: Optional[Dict[str, Any]] = None
    if mode in ("auto", "session") and not terminal_handle and dispatch_id:
        probe = await orca_ops.fetch_worker_show(
            binary,
            dispatch_id=dispatch_id,
            environment=environment,
        )
        worker_show_record = probe.get("record")
        if probe.get("ok"):
            terminal_handle = str(probe.get("terminal") or "").strip()

    try:
        result = await orca_ops.focus_or_open_step(
            binary,
            worktree_path=run.get("worktree_path"),
            environment=environment,
            terminal_handle=terminal_handle,
            mode=mode,
            file=payload.file,
        )
    except OrcaControlError as exc:
        _raise_control(exc)

    return ok(
        {
            "run_id": run_id,
            "step_id": step_id,
            "dispatch_id": dispatch_id or None,
            "worker_show": worker_show_record,
            **result,
        }
    )
