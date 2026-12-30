"""需求预览输入接口：Jira 只读拉取（仅 GET）。"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Query, Request

from .common import AppContext, ok
from ..db.models import JIRA_KEY_RE
from ..db.serializers import serialize_requirement_spec
from ..adapters.inputs import JiraNotFoundError, JiraProvider, JiraUpstreamError
from ..errors import not_found, upstream_error, validation_error

router = APIRouter(prefix="/api/v1/inputs", tags=["inputs"])

PROJECT_KEY_RE = r"^[A-Z][A-Z0-9_]*$"


# 注意：/jira/mine 必须在 /jira/{issue_key} 之前注册，避免 mine 被当作 issue_key
@router.get("/jira/mine")
async def list_my_jira_issues(
    request: Request,
    project: Optional[str] = Query(default=None),
    types: Optional[str] = Query(default=None),
    include_done: bool = Query(default=False),
    include_dev_owner: bool = Query(default=True),
    keyword: Optional[str] = Query(default=None),
    limit: int = Query(default=50),
):
    if limit < 1 or limit > 200:
        raise validation_error("limit 必须在 1~200 之间", field="limit")
    project_value = (project or "").strip() or None
    if project_value is not None and not re.fullmatch(PROJECT_KEY_RE, project_value):
        raise validation_error(
            f"project 格式非法: {project_value}，应为如 PROJ 的项目 Key",
            field="project",
        )
    type_list = [item.strip() for item in (types or "").split(",") if item.strip()] or None
    keyword_value = (keyword or "").strip() or None
    ctx = AppContext(request)
    settings = ctx.db.get_settings()
    provider = JiraProvider(settings.get("jira") or {})
    try:
        result = await provider.fetch_my_issues(
            project=project_value,
            types=type_list,
            include_done=include_done,
            include_dev_owner=include_dev_owner,
            keyword=keyword_value,
            limit=limit,
        )
    except JiraNotFoundError as exc:
        raise not_found(str(exc))
    except JiraUpstreamError as exc:
        raise upstream_error(str(exc))
    return ok(result)


@router.get("/jira/{issue_key}")
async def get_jira_issue(issue_key: str, request: Request):
    if not re.fullmatch(JIRA_KEY_RE, issue_key or ""):
        raise validation_error(
            f"Jira 单号格式非法: {issue_key}，应为如 PROJ-1234 的格式",
            field="issue_key",
        )
    ctx = AppContext(request)
    settings = ctx.db.get_settings()
    provider = JiraProvider(settings.get("jira") or {})
    try:
        spec = await provider.fetch_issue(issue_key)
    except JiraNotFoundError:
        raise not_found(f"Jira 单据不存在: {issue_key}")
    except JiraUpstreamError as exc:
        raise upstream_error(str(exc))
    return ok(serialize_requirement_spec(spec))
