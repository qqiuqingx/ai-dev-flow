"""多仓库联动任务组（RunGroup）接口：跨仓需求批量创建、列表与聚合进度。"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query, Request

from .common import AppContext, ok
from .runs import _validate_agent_assignments, resolve_execution_mode
from ..adapters import git_manager
from ..db.database import parse_repo_row
from ..db.models import (
    JIRA_KEY_RE,
    CreateRunGroupRequest,
)
from ..db.serializers import serialize_run_group
from ..errors import not_found, precondition_failed, validation_error

router = APIRouter(prefix="/api/v1/run-groups", tags=["run-groups"])


async def _validate_group_request(
    ctx: AppContext, body: CreateRunGroupRequest
) -> Dict[str, Any]:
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
            raise validation_error(
                "description 长度不能超过 50000", field="description"
            )
        run_title = title_override or source_key
        run_source_key: Optional[str] = source_key
        provisional = {
            "source_type": "jira",
            "source_key": source_key,
            "title": title_override or None,
            "description": description_override if description_override else None,
            "acceptance_criteria": [],
            "comments": [],
            "metadata": {},
        }
    else:
        if title_override is None or not title_override.strip():
            raise validation_error(
                "source_type=manual 时 title 必填", field="title"
            )
        if len(title_override) > 200:
            raise validation_error("title 长度不能超过 200", field="title")
        if description_override is None or not description_override.strip():
            raise validation_error(
                "source_type=manual 时 description 必填", field="description"
            )
        if len(description_override) > 50000:
            raise validation_error(
                "description 长度不能超过 50000", field="description"
            )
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

    settings = ctx.db.get_settings()
    execution_mode = resolve_execution_mode(
        body.execution_mode, body.pause_after_decompose, settings
    )
    if body.auto_merge is not None:
        auto_merge = bool(body.auto_merge)
    else:
        auto_merge = bool((settings.get("gate") or {}).get("default_auto_merge", False))

    if not body.repos:
        raise validation_error("repos 至少包含 1 个目标仓库", field="repos")

    prepared_repos: List[Dict[str, Any]] = []
    seen: set = set()
    for index, item in enumerate(body.repos):
        repo_id = item.repo_id
        if not repo_id or not repo_id.strip():
            raise validation_error(
                "repo_id 不能为空", field=f"repos[{index}].repo_id"
            )
        if repo_id in seen:
            raise validation_error(
                f"repos 中存在重复的 repo_id: {repo_id}",
                field=f"repos[{index}].repo_id",
            )
        seen.add(repo_id)
        repo_row = ctx.db.get_repo(repo_id)
        if repo_row is None:
            raise not_found(f"仓库不存在: {repo_id}")
        repo = parse_repo_row(repo_row)
        if not await asyncio.to_thread(
            git_manager.validate_git_repo, repo["local_path"], False
        ):
            raise precondition_failed(
                f"目标仓库路径无效或不是 Git 仓库根目录: {repo['local_path']}",
                field=f"repos[{index}].repo_id",
            )
        if item.base_branch is not None and len(item.base_branch) == 0:
            raise validation_error(
                "base_branch 不能为空字符串",
                field=f"repos[{index}].base_branch",
            )
        base_branch = item.base_branch or repo["default_base_branch"]
        if not await asyncio.to_thread(
            git_manager.branch_exists, repo["local_path"], base_branch
        ):
            raise precondition_failed(
                f"基准分支不存在: {base_branch}",
                field=f"repos[{index}].base_branch",
            )
        stage_agents = _validate_agent_assignments(ctx, item.stage_agents or {})
        prepared_repos.append(
            {
                "repo_id": repo_id,
                "base_branch": base_branch,
                "stage_agents": stage_agents,
            }
        )

    return {
        "source_type": body.source_type,
        "source_key": run_source_key,
        "title": run_title,
        "description": description_override,
        "provisional": provisional,
        "execution_mode": execution_mode,
        "auto_merge": auto_merge,
        "risk_threshold": body.risk_threshold,
        "pause_after_decompose": body.pause_after_decompose,
        "repos": prepared_repos,
    }


@router.post("")
async def create_run_group(body: CreateRunGroupRequest, request: Request):
    ctx = AppContext(request)
    # 先完成全部仓库 / 分支 / Agent 校验，全部合法后再落库，避免产生半截脏数据
    data = await _validate_group_request(ctx, body)

    group_id = ctx.db.next_group_id()
    group_row = ctx.db.create_run_group(
        {
            "id": group_id,
            "title": data["title"],
            "source_type": data["source_type"],
            "source_key": data["source_key"],
            "description": data["description"],
        }
    )
    run_ids: List[str] = []
    for repo_item in data["repos"]:
        run_id = ctx.db.next_run_id()
        ctx.db.create_run(
            {
                "id": run_id,
                "source_type": data["source_type"],
                "source_key": data["source_key"],
                "title": data["title"],
                "repo_id": repo_item["repo_id"],
                "base_branch": repo_item["base_branch"],
                "status": "QUEUED",
                "current_stage": "fetch_input",
                "iteration": 1,
                "auto_merge": data["auto_merge"],
                "pause_after_decompose": data["pause_after_decompose"],
                "execution_mode": data["execution_mode"],
                "group_id": group_id,
                "risk_threshold": data["risk_threshold"],
                "stage_agents": repo_item["stage_agents"],
                "input_spec": data["provisional"],
            }
        )
        run_ids.append(run_id)
    for run_id in run_ids:
        ctx.orchestrator.submit(run_id, start_stage="fetch_input", iteration=1)
    return ok(
        serialize_run_group(ctx.db, group_row), message="created", status_code=201
    )


@router.get("")
async def list_run_groups(
    request: Request,
    page: int = Query(default=1),
    page_size: int = Query(default=20),
):
    ctx = AppContext(request)
    if page < 1:
        raise validation_error("page 必须 >= 1", field="page")
    if page_size < 1 or page_size > 100:
        raise validation_error("page_size 必须在 1~100 之间", field="page_size")
    rows = ctx.db.list_run_groups()
    total = len(rows)
    offset = (page - 1) * page_size
    paged = rows[offset : offset + page_size]
    items = [serialize_run_group(ctx.db, row) for row in paged]
    return ok(
        {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/{group_id}")
async def get_run_group(group_id: str, request: Request):
    ctx = AppContext(request)
    group_row = ctx.db.get_run_group(group_id)
    if group_row is None:
        raise not_found("任务组不存在")
    return ok(serialize_run_group(ctx.db, group_row))
