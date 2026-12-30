"""人工介入决策接口。"""
from __future__ import annotations

from fastapi import APIRouter, Request

from .common import AppContext, ok
from ..db.models import ActionRequest

router = APIRouter(prefix="/api/v1/runs", tags=["actions"])


@router.post("/{run_id}/actions")
async def submit_action(run_id: str, body: ActionRequest, request: Request):
    ctx = AppContext(request)
    result = await ctx.orchestrator.apply_action(
        run_id,
        action=body.action,
        comment=body.comment,
        edited_decompose=body.edited_decompose,
        override_implement_agent=body.override_implement_agent,
        merge_strategy=body.merge_strategy,
        override_agent=body.override_agent,
        extra_instruction=body.extra_instruction,
        run_remaining_auto=body.run_remaining_auto,
        qa_answers=body.qa_answers,
    )
    return ok(result, message="accepted")
