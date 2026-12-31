"""节点（Step）重试与日志查询 / SSE 实时订阅接口。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from .common import AppContext, ok
from ..db.models import RetryStepRequest
from ..db.serializers import serialize_run_summary, serialize_step
from ..errors import not_found, validation_error

router = APIRouter(prefix="/api/v1/runs", tags=["steps"])

LOG_STREAMS = ("stdout", "stderr", "system")


def _require_step(ctx: AppContext, run_id: str, step_id: str):
    if ctx.db.get_run(run_id) is None:
        raise not_found("Run 不存在")
    step = ctx.db.get_step(step_id)
    if step is None or step["run_id"] != run_id:
        raise not_found("Step 不存在")
    return step


@router.post("/{run_id}/steps/{step_id}/retry")
async def retry_step(
    run_id: str,
    step_id: str,
    request: Request,
    body: Optional[RetryStepRequest] = None,
):
    ctx = AppContext(request)
    payload = body or RetryStepRequest()
    result = await ctx.orchestrator.retry_step(
        run_id,
        step_id,
        agent_profile_id=payload.agent_profile_id,
        extra_instruction=payload.extra_instruction,
    )
    run_row = result.get("run")
    step_row = result.get("step")
    run_summary = serialize_run_summary(run_row) if run_row else None
    step_summary = serialize_step(step_row) if step_row else None
    return ok(
        {
            "run_id": run_id,
            "step_id": step_summary["id"] if step_summary else None,
            "step": step_summary,
            "run": run_summary,
            "status": run_summary["status"] if run_summary else None,
            "run_status": run_summary["status"] if run_summary else None,
            "iteration": step_summary["iteration"] if step_summary else None,
            "current_stage": step_summary["stage"] if step_summary else None,
        }
    )


@router.get("/{run_id}/steps/{step_id}/logs")
async def get_step_logs(
    run_id: str,
    step_id: str,
    request: Request,
    from_seq: int = Query(default=0),
    limit: int = Query(default=500),
    stream: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
    tail: bool = Query(default=False),
):
    ctx = AppContext(request)
    step = _require_step(ctx, run_id, step_id)
    if from_seq < 0:
        raise validation_error("from_seq 必须 >= 0", field="from_seq")
    if limit < 1 or limit > 5000:
        raise validation_error("limit 必须在 1~5000 之间", field="limit")
    if stream is not None and stream != "" and stream not in LOG_STREAMS:
        raise validation_error(
            f"stream 只能是 {list(LOG_STREAMS)}", field="stream"
        )
    stream_filter = stream or None
    if tail:
        # 最近日志预览：忽略 from_seq，返回末尾 limit 行（seq 仍为升序）。
        result = ctx.log_store.read_tail(
            run_id,
            step_id,
            limit=limit,
            stream=stream_filter,
            keyword=keyword,
        )
    else:
        result = ctx.log_store.read_lines(
            run_id,
            step_id,
            from_seq=from_seq,
            limit=limit,
            stream=stream_filter,
            keyword=keyword,
        )
    return ok(
        {
            "step_id": step_id,
            "step_status": step["status"],
            "next_seq": result["next_seq"],
            "has_more": result["has_more"],
            "lines": result["lines"],
        }
    )


@router.get("/{run_id}/steps/{step_id}/logs/stream")
async def stream_step_logs(
    run_id: str,
    step_id: str,
    request: Request,
    from_seq: int = Query(default=0),
):
    ctx = AppContext(request)
    step = _require_step(ctx, run_id, step_id)
    if from_seq < 0:
        raise validation_error("from_seq 必须 >= 0", field="from_seq")
    generator = ctx.log_store.subscribe(
        run_id, step_id, from_seq, step["status"], heartbeat_interval=15.0
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
