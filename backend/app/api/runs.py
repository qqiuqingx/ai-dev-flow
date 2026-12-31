"""流水线管理接口：创建、列表、详情、取消、Worktree 清理、产物与 Diff。"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from .common import AppContext, ok
from ..adapters import git_manager
from ..db.database import parse_profile_row, parse_repo_row
from ..db.models import (
    AGENT_STAGES,
    EXECUTION_MODES,
    JIRA_KEY_RE,
    QUESTION_CATEGORIES,
    QUESTION_CATEGORY_LABELS,
    QUESTION_STATUS_LABELS,
    CreateRunRequest,
    RUN_STATUSES,
    CancelRunRequest,
    SaveDecomposeQARequest,
)
from ..db.serializers import (
    build_decompose_qa_view,
    serialize_run_detail,
    serialize_run_summary,
    serialize_step,
)
from ..errors import conflict, not_found, precondition_failed, validation_error
from ..engine.report_builder import build_run_markdown
from ..utils import json_loads, now_iso

router = APIRouter(prefix="/api/v1/runs", tags=["runs"])

ARTIFACT_STAGE_MAP = {
    "decompose": "decompose",
    "verify": "verify_diff",
    "review": "review",
    "gate": "gate_eval",
}


def _validate_agent_assignments(ctx: AppContext, provided: Dict[str, str]) -> Dict[str, str]:
    for stage in provided:
        if stage not in AGENT_STAGES:
            raise validation_error(
                f"stage_agents 仅支持 {list(AGENT_STAGES)}: {stage}",
                field="stage_agents",
            )
    settings = ctx.db.get_settings()
    resolved: Dict[str, str] = {}
    defaults = settings.get("default_stage_agents") or {}
    if isinstance(defaults, dict):
        for stage in AGENT_STAGES:
            if defaults.get(stage):
                resolved[stage] = str(defaults[stage])
    resolved.update({k: str(v) for k, v in provided.items()})
    for stage in AGENT_STAGES:
        profile_id = resolved.get(stage)
        if not profile_id:
            raise validation_error(f"缺少 {stage} 阶段对应的 Agent Profile", field="stage_agents")
        row = ctx.db.get_profile(profile_id)
        if row is None:
            raise not_found(f"Agent Profile 不存在: {profile_id}")
        profile = parse_profile_row(row)
        if not profile["enabled"]:
            raise validation_error(
                f"Agent Profile 已禁用: {profile_id}", field="stage_agents"
            )
        if stage not in profile["supported_stages"]:
            raise validation_error(
                f"Agent Profile {profile_id} 不支持阶段 {stage}", field="stage_agents"
            )
    return resolved


def resolve_execution_mode(
    execution_mode: Optional[str],
    pause_after_decompose: bool,
    settings: Dict[str, Any],
) -> str:
    if execution_mode is not None:
        if execution_mode not in EXECUTION_MODES:
            raise validation_error(
                f"execution_mode 只能是 {list(EXECUTION_MODES)}",
                field="execution_mode",
            )
        return execution_mode
    if pause_after_decompose:
        return "pause_after_decompose"
    workflow = settings.get("workflow") or {}
    default_mode = (
        workflow.get("default_execution_mode") if isinstance(workflow, dict) else None
    )
    return default_mode if default_mode in EXECUTION_MODES else "step_by_step"


@router.post("")
async def create_run(body: CreateRunRequest, request: Request):
    ctx = AppContext(request)
    if body.source_type not in ("jira", "manual"):
        raise validation_error(
            "source_type 只能是 jira 或 manual", field="source_type"
        )
    title_override: Optional[str] = body.title
    description_override: Optional[str] = body.description
    if body.source_type == "jira":
        source_key = body.source_key or ""
        if not re.fullmatch(JIRA_KEY_RE, source_key):
            raise validation_error(
                "source_type=jira 时 source_key 必填且格式如 PROJ-1234",
                field="source_key",
            )
        if title_override is not None and len(title_override) > 200:
            raise validation_error("title 长度不能超过 200", field="title")
        if description_override is not None and len(description_override) > 50000:
            raise validation_error("description 长度不能超过 50000", field="description")
        provisional_title = title_override or None
        provisional_desc = description_override if description_override else None
        run_title = provisional_title or source_key
        run_source_key: Optional[str] = source_key
        provisional = {
            "source_type": "jira",
            "source_key": source_key,
            "title": provisional_title,
            "description": provisional_desc,
            "acceptance_criteria": [],
            "comments": [],
            "metadata": {},
        }
    else:
        if title_override is None or not title_override.strip():
            raise validation_error("source_type=manual 时 title 必填", field="title")
        if len(title_override) > 200:
            raise validation_error("title 长度不能超过 200", field="title")
        if description_override is None or not description_override.strip():
            raise validation_error(
                "source_type=manual 时 description 必填", field="description"
            )
        if len(description_override) > 50000:
            raise validation_error("description 长度不能超过 50000", field="description")
        if body.source_key is not None and len(body.source_key) > 200:
            raise validation_error("source_key 长度不能超过 200", field="source_key")
        run_title = title_override
        run_source_key = body.source_key
        provisional = {
            "source_type": "manual",
            "source_key": run_source_key,
            "title": title_override,
            "description": description_override,
            "acceptance_criteria": [],
            "comments": [],
            "metadata": {"source_type": "manual"},
        }

    repo_row = ctx.db.get_repo(body.repo_id)
    if repo_row is None:
        raise not_found(f"仓库不存在: {body.repo_id}")
    repo = parse_repo_row(repo_row)
    if not await asyncio.to_thread(
        git_manager.validate_git_repo, repo["local_path"], False
    ):
        raise precondition_failed(
            f"目标仓库路径无效或不是 Git 仓库根目录: {repo['local_path']}",
            field="repo_id",
        )
    if body.base_branch is not None and len(body.base_branch) == 0:
        raise validation_error("base_branch 不能为空字符串", field="base_branch")
    base_branch = body.base_branch or repo["default_base_branch"]
    if not await asyncio.to_thread(
        git_manager.branch_exists, repo["local_path"], base_branch
    ):
        raise precondition_failed(
            f"基准分支不存在: {base_branch}", field="base_branch"
        )

    stage_agents = _validate_agent_assignments(ctx, body.stage_agents or {})
    settings = ctx.db.get_settings()
    execution_mode = resolve_execution_mode(
        body.execution_mode, body.pause_after_decompose, settings
    )
    if body.auto_merge is not None:
        auto_merge = bool(body.auto_merge)
    else:
        auto_merge = bool((settings.get("gate") or {}).get("default_auto_merge", False))

    run_id = ctx.db.next_run_id()
    created = ctx.db.create_run(
        {
            "id": run_id,
            "source_type": body.source_type,
            "source_key": run_source_key,
            "title": run_title,
            "repo_id": body.repo_id,
            "base_branch": base_branch,
            "status": "QUEUED",
            "current_stage": "fetch_input",
            "iteration": 1,
            "auto_merge": auto_merge,
            "pause_after_decompose": body.pause_after_decompose,
            "execution_mode": execution_mode,
            "risk_threshold": body.risk_threshold,
            "stage_agents": stage_agents,
            "input_spec": provisional,
        }
    )
    response_data = serialize_run_summary(created)
    ctx.orchestrator.submit(run_id, start_stage="fetch_input", iteration=1)
    return ok(response_data, message="created", status_code=201)


@router.get("")
async def list_runs(
    request: Request,
    status: Optional[str] = Query(default=None),
    repo_id: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
    group_id: Optional[str] = Query(default=None),
    page: int = Query(default=1),
    page_size: int = Query(default=20),
):
    ctx = AppContext(request)
    if page < 1:
        raise validation_error("page 必须 >= 1", field="page")
    if page_size < 1 or page_size > 100:
        raise validation_error("page_size 必须在 1~100 之间", field="page_size")
    statuses: Optional[List[str]] = None
    if status:
        statuses = [item.strip() for item in status.split(",") if item.strip()]
        for item in statuses:
            if item not in RUN_STATUSES:
                raise validation_error(f"非法状态值: {item}", field="status")
    rows, total = ctx.db.list_runs(
        statuses=statuses,
        repo_id=repo_id,
        keyword=keyword,
        group_id=group_id,
        page=page,
        page_size=page_size,
    )
    return ok(
        {
            "items": [
                serialize_run_summary(row, steps=ctx.db.list_steps(row["id"]))
                for row in rows
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


def _build_qa_export_markdown(
    run_row: Dict[str, Any],
    view: Dict[str, Any],
    items: List[Dict[str, Any]],
    *,
    only_pending: bool,
    category: Optional[str],
) -> str:
    title = run_row.get("title") or run_row["id"]
    source_key = run_row.get("source_key") or "—"
    lines: List[str] = [
        "# 需求拆解待确认清单",
        "",
        f"- 需求标题：{title}",
        f"- Jira 单号：{source_key}",
        f"- Run ID：`{run_row['id']}`",
        f"- 拆解 Step：`{view.get('step_id') or '—'}`",
        f"- 导出范围：{'仅待确认' if only_pending else '全部条目'}"
        + (f"，分类：{QUESTION_CATEGORY_LABELS.get(category, category)}" if category else ""),
        f"- 条目数：{len(items)}",
        "",
    ]
    if not items:
        lines.append("（当前筛选条件下没有待确认条目）")
        lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    for cat in list(QUESTION_CATEGORIES) + [
        value
        for value in {item.get("category") for item in items}
        if value not in QUESTION_CATEGORIES
    ]:
        group = [item for item in items if item.get("category") == cat]
        if not group:
            continue
        lines.append(
            f"## {QUESTION_CATEGORY_LABELS.get(cat, cat)}（{cat}） · {len(group)} 条"
        )
        lines.append("")
        for item in group:
            blocking_text = "阻塞" if item.get("blocking") else "非阻塞"
            header = f"### {item.get('id')} · {blocking_text}"
            if item.get("owner"):
                header += f" · 建议确认方：{item['owner']}"
            if not only_pending:
                status = item.get("status") or "pending"
                header += f" · 状态：{QUESTION_STATUS_LABELS.get(status, status)}"
            lines.append(header)
            lines.append("")
            lines.append(f"**问题**：{item.get('question') or ''}")
            lines.append("")
            if item.get("recommended_answer"):
                lines.append(f"**AI 推荐方案**：{item['recommended_answer']}")
                lines.append("")
            if item.get("answer"):
                lines.append(f"**当前答复**：{item['answer']}")
                lines.append("")
            lines.append("**答复模板**：")
            lines.append("")
            lines.append("- [ ] 已拍板：")
            lines.append("- [ ] 采纳推荐方案")
            lines.append("- [ ] 暂缓 / Mock")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


@router.get("/{run_id}")
async def get_run(run_id: str, request: Request):
    ctx = AppContext(request)
    row = ctx.db.get_run(run_id)
    if row is None:
        raise not_found("Run 不存在")
    return ok(serialize_run_detail(ctx.db, row))


@router.put("/{run_id}/decompose-qa")
async def save_decompose_qa(run_id: str, body: SaveDecomposeQARequest, request: Request):
    ctx = AppContext(request)
    row = ctx.db.get_run(run_id)
    if row is None:
        raise not_found("Run 不存在")
    if row["status"] != "WAITING_DECOMPOSE_CONFIRM":
        raise conflict(
            f"当前状态 {row['status']} 不允许保存拆解 Q&A 草稿",
            current_status=row["status"],
        )
    step_id = body.step_id
    if step_id is not None:
        step = ctx.db.get_step(step_id)
        if (
            step is None
            or step["run_id"] != run_id
            or step["stage"] != "decompose"
        ):
            raise not_found(f"拆解 Step 不存在: {step_id}")
    else:
        step = ctx.db.find_latest_step(run_id, "decompose")
        if step is None:
            raise not_found("尚未生成拆解结果，无法保存 Q&A 草稿")
        step_id = step["id"]
    ctx.orchestrator._save_qa_answers(run_id, step_id, body.answers)
    ctx.db.update_run(run_id)
    return ok(build_decompose_qa_view(ctx.db, run_id, step))


@router.get("/{run_id}/decompose-qa/export")
async def export_decompose_qa(
    run_id: str,
    request: Request,
    only_pending: bool = Query(default=True),
    category: Optional[str] = Query(default=None),
):
    ctx = AppContext(request)
    row = ctx.db.get_run(run_id)
    if row is None:
        raise not_found("Run 不存在")
    if category is not None and category not in QUESTION_CATEGORIES:
        raise validation_error(
            f"category 只能是 {list(QUESTION_CATEGORIES)}", field="category"
        )
    step = ctx.db.find_latest_step(run_id, "decompose")
    if step is None:
        raise not_found("尚未生成拆解结果")
    view = build_decompose_qa_view(ctx.db, run_id, step)
    selected = [
        item
        for item in view["items"]
        if (not only_pending or item["status"] == "pending")
        and (category is None or item["category"] == category)
    ]
    markdown = _build_qa_export_markdown(
        row, view, selected, only_pending=only_pending, category=category
    )
    return ok({"markdown": markdown, "count": len(selected), "step_id": step["id"]})


@router.post("/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    request: Request,
    body: Optional[CancelRunRequest] = None,
):
    ctx = AppContext(request)
    reason = body.reason if body is not None else None
    result = await ctx.orchestrator.cancel_run(run_id, reason=reason)
    return ok(result)


@router.delete("/{run_id}/worktree")
async def cleanup_worktree(run_id: str, request: Request):
    ctx = AppContext(request)
    row = ctx.db.get_run(run_id)
    if row is None:
        raise not_found("Run 不存在")
    active_task = ctx.orchestrator.tasks.get(run_id)
    if row["status"] in ("RUNNING", "QUEUED") or (
        active_task is not None and not active_task.done()
    ):
        raise conflict("Run 仍处于运行状态，不允许清理 Worktree")
    repo_row = ctx.db.get_repo(row["repo_id"])
    repo_path = parse_repo_row(repo_row)["local_path"] if repo_row else None
    cleaned = await asyncio.to_thread(
        git_manager.cleanup_worktree, repo_path, row.get("worktree_path")
    )
    if cleaned:
        ctx.db.update_run(run_id, worktree_path=None)
    return ok({"run_id": run_id, "cleaned": bool(cleaned)})


@router.get("/{run_id}/artifacts/{artifact_type}")
async def get_artifact(
    run_id: str,
    artifact_type: str,
    request: Request,
    iteration: Optional[int] = Query(default=None),
):
    ctx = AppContext(request)
    if ctx.db.get_run(run_id) is None:
        raise not_found("Run 不存在")
    if artifact_type not in ARTIFACT_STAGE_MAP:
        raise validation_error(
            f"不支持的 artifact_type: {artifact_type}", field="artifact_type"
        )
    if iteration is not None and iteration < 1:
        raise validation_error("iteration 必须 >= 1", field="iteration")
    stage = ARTIFACT_STAGE_MAP[artifact_type]
    step = ctx.db.find_latest_step(run_id, stage, iteration)
    if step is None or not step.get("output_json"):
        raise not_found(f"尚未生成 {artifact_type} 产物")
    output = json_loads(step.get("output_json"), {}) or {}
    if artifact_type == "verify":
        verify = output.get("verify") or {}
        diff = output.get("diff") or {}
        content: Dict[str, Any] = dict(verify)
        content["diff_summary"] = diff.get("summary") or {}
        content["head_commit"] = output.get("head_commit") or diff.get("head_commit")
        content["dirty_files"] = output.get("dirty_files") or []
    else:
        content = output
    return ok(
        {
            "iteration": int(step["iteration"]),
            "step_id": step["id"],
            "content": content,
        }
    )


@router.get("/{run_id}/diff")
async def get_diff(
    run_id: str,
    request: Request,
    iteration: Optional[int] = Query(default=None),
    file: Optional[str] = Query(default=None),
):
    ctx = AppContext(request)
    if ctx.db.get_run(run_id) is None:
        raise not_found("Run 不存在")
    if iteration is not None and iteration < 1:
        raise validation_error("iteration 必须 >= 1", field="iteration")
    step = ctx.db.find_latest_step(run_id, "verify_diff", iteration)
    if step is None or not step.get("output_json"):
        raise not_found("Diff 尚未生成")
    output = json_loads(step.get("output_json"), {}) or {}
    diff = output.get("diff")
    if not isinstance(diff, dict):
        raise not_found("Diff 尚未生成")
    files = list(diff.get("files") or [])
    if file:
        files = [item for item in files if item.get("path") == file]
    return ok(
        {
            "base_branch": diff.get("base_branch"),
            "feature_branch": diff.get("feature_branch"),
            "head_commit": diff.get("head_commit"),
            "commits": diff.get("commits") or [],
            "summary": diff.get("summary") or {},
            "files": files,
        }
    )


@router.get("/{run_id}/report")
async def get_run_report(
    run_id: str,
    request: Request,
    format: str = Query(default="markdown"),
):
    ctx = AppContext(request)
    row = ctx.db.get_run(run_id)
    if row is None:
        raise not_found("Run 不存在")
    fmt = (format or "markdown").strip().lower()
    if fmt not in ("markdown", "json"):
        raise validation_error("format 只能是 markdown 或 json", field="format")
    live_diff: Optional[Dict[str, Any]] = None
    worktree = row.get("worktree_path")
    if worktree:
        worktree_path = Path(worktree)
        if worktree_path.exists():
            repo_row = ctx.db.get_repo(row["repo_id"])
            repo = parse_repo_row(repo_row) if repo_row is not None else {}
            try:
                live_diff = await asyncio.to_thread(
                    git_manager.collect_diff,
                    worktree_path,
                    row["base_branch"],
                    row.get("feature_branch"),
                    repo.get("sensitive_paths") or [],
                )
            except Exception:
                live_diff = None
    markdown = build_run_markdown(ctx.db, row, live_diff=live_diff)
    filename = f"{run_id}_report.md"
    if fmt == "json":
        return ok({"run_id": run_id, "filename": filename, "markdown": markdown})
    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
