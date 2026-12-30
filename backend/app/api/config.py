"""配置管理接口：Agent Profiles、仓库注册与全局门禁 / 通知 / Jira 设置。"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Request

from .common import AppContext, ok
from ..adapters import git_manager
from ..adapters.agents.orca import (
    ORCA_EFFORT_LEVELS,
    probe_orca_status,
)
from ..db.database import parse_profile_row, parse_repo_row
from ..db.models import (
    ADAPTER_TYPES,
    AGENT_STAGES,
    EXECUTION_MODES,
    PROFILE_ID_RE,
    SEVERITY_LEVELS,
    AgentProfilePayload,
    RepoPayload,
)
from ..db.serializers import (
    serialize_profile,
    serialize_repo,
    serialize_settings,
)
from ..errors import conflict, not_found, precondition_failed, validation_error

router = APIRouter(prefix="/api/v1", tags=["config"])

def _require_non_empty_str(value: Any, field: str, max_len: int = 500) -> str:
    if not isinstance(value, str) or not value.strip():
        raise validation_error(f"字段 {field} 不能为空", field=field)
    text = value.strip()
    if len(text) > max_len:
        raise validation_error(f"字段 {field} 长度不能超过 {max_len}", field=field)
    return text


def _validate_profile_config(adapter_type: str, config: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(config, dict):
        raise validation_error("config 必须是对象", field="config")
    clean = dict(config)

    def _check_timeout() -> None:
        if "timeout_sec" in clean and clean["timeout_sec"] is not None:
            try:
                timeout_value = int(clean["timeout_sec"])
            except (TypeError, ValueError):
                raise validation_error("timeout_sec 必须是整数", field="config.timeout_sec")
            if timeout_value <= 0:
                raise validation_error("timeout_sec 必须 > 0", field="config.timeout_sec")
            clean["timeout_sec"] = timeout_value

    if adapter_type == "cli":
        command = clean.get("command")
        if isinstance(command, str):
            command = shlex.split(command)
        if not isinstance(command, list) or not command or not all(
            isinstance(item, str) and item for item in command
        ):
            raise validation_error(
                "cli 适配器 config.command 必须为非空命令数组或字符串",
                field="config.command",
            )
        clean["command"] = list(command)
        env = clean.get("env", {})
        if env is None:
            env = {}
        if not isinstance(env, dict):
            raise validation_error("config.env 必须是对象", field="config.env")
        clean["env"] = {str(key): str(value) for key, value in env.items()}
        _check_timeout()
    elif adapter_type == "openai_api":
        base_url = _require_non_empty_str(clean.get("base_url"), "config.base_url", 500)
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise validation_error(
                "config.base_url 必须以 http:// 或 https:// 开头",
                field="config.base_url",
            )
        _require_non_empty_str(clean.get("model"), "config.model", 200)
        if "api_key_env" in clean and clean["api_key_env"] is not None:
            _require_non_empty_str(clean.get("api_key_env"), "config.api_key_env", 200)
        if "temperature" in clean and clean["temperature"] is not None:
            try:
                temp = float(clean["temperature"])
            except (TypeError, ValueError):
                raise validation_error(
                    "config.temperature 必须是数字", field="config.temperature"
                )
            if temp < 0 or temp > 2:
                raise validation_error(
                    "config.temperature 必须在 0~2 之间", field="config.temperature"
                )
            clean["temperature"] = temp
        _check_timeout()
    elif adapter_type == "orca":
        agent = _require_non_empty_str(clean.get("agent"), "config.agent", 200)
        clean["agent"] = agent

        def _optional_string(key: str, default: str = "") -> str:
            value = clean.get(key)
            if value is None:
                return default
            if not isinstance(value, str):
                raise validation_error(
                    f"config.{key} 必须是字符串", field=f"config.{key}"
                )
            text = value.strip()
            return text if text else default

        model = clean.get("model")
        if model is not None and not isinstance(model, str):
            raise validation_error("config.model 必须是字符串", field="config.model")
        clean["model"] = (model or "").strip()

        effort = clean.get("effort")
        if effort is not None and not isinstance(effort, str):
            raise validation_error("config.effort 必须是字符串", field="config.effort")
        effort_value = (effort or "").strip()
        if effort_value and effort_value not in ORCA_EFFORT_LEVELS:
            raise validation_error(
                f"config.effort 只能是 {list(ORCA_EFFORT_LEVELS)}",
                field="config.effort",
            )
        clean["effort"] = effort_value

        clean["environment"] = _optional_string("environment", "local")
        clean["on"] = _optional_string("on", "")
        clean["worktree"] = _optional_string("worktree", "")
        clean["orca_bin"] = _optional_string("orca_bin", "")
        clean["caller_handle"] = _optional_string("caller_handle", "")

        keep_open = clean.get("keep_open", False)
        if keep_open is None:
            keep_open = False
        if not isinstance(keep_open, bool):
            raise validation_error(
                "config.keep_open 必须是布尔值", field="config.keep_open"
            )
        clean["keep_open"] = keep_open

        poll_raw = clean.get("poll_interval_sec", 2.0)
        if poll_raw is None:
            poll_raw = 2.0
        if isinstance(poll_raw, bool):
            raise validation_error(
                "config.poll_interval_sec 必须是数字", field="config.poll_interval_sec"
            )
        try:
            poll_value = float(poll_raw)
        except (TypeError, ValueError):
            raise validation_error(
                "config.poll_interval_sec 必须是数字", field="config.poll_interval_sec"
            )
        if poll_value < 0.2 or poll_value > 30:
            raise validation_error(
                "config.poll_interval_sec 必须在 0.2~30 之间",
                field="config.poll_interval_sec",
            )
        clean["poll_interval_sec"] = poll_value

        timeout_raw = clean.get("timeout_sec", 1800)
        if timeout_raw is None:
            clean["timeout_sec"] = 1800
        _check_timeout()
        if clean.get("timeout_sec") is None:
            clean["timeout_sec"] = 1800
    return clean


def _build_profile_data(
    payload: AgentProfilePayload,
    existing: Optional[Dict[str, Any]],
    profile_id: str,
) -> Dict[str, Any]:
    base = dict(existing or {})
    name = payload.name if payload.name is not None else base.get("name")
    if name is None:
        raise validation_error("字段 name 不能为空", field="name")
    name = _require_non_empty_str(name, "name", 200)
    adapter_type = (
        payload.adapter_type if payload.adapter_type is not None else base.get("adapter_type")
    )
    if adapter_type is None:
        raise validation_error("字段 adapter_type 不能为空", field="adapter_type")
    if adapter_type not in ADAPTER_TYPES:
        raise validation_error(
            f"adapter_type 只能是 {list(ADAPTER_TYPES)}", field="adapter_type"
        )
    stages_raw = (
        payload.supported_stages
        if payload.supported_stages is not None
        else base.get("supported_stages")
    )
    if stages_raw is None:
        raise validation_error("字段 supported_stages 不能为空", field="supported_stages")
    if not isinstance(stages_raw, list):
        raise validation_error("supported_stages 必须是数组", field="supported_stages")
    stages: List[str] = []
    for item in stages_raw:
        if item not in AGENT_STAGES:
            raise validation_error(
                f"supported_stages 仅支持 {list(AGENT_STAGES)}: {item}",
                field="supported_stages",
            )
        if item not in stages:
            stages.append(item)
    if not stages:
        raise validation_error("supported_stages 不能为空数组", field="supported_stages")
    config = payload.config if payload.config is not None else base.get("config")
    if config is None:
        raise validation_error("字段 config 不能为空", field="config")
    config = _validate_profile_config(adapter_type, config)
    enabled = payload.enabled if payload.enabled is not None else base.get("enabled", True)
    return {
        "id": profile_id,
        "name": name,
        "adapter_type": adapter_type,
        "supported_stages": stages,
        "config": config,
        "enabled": bool(enabled),
    }


@router.get("/agent-profiles")
async def list_agent_profiles(request: Request):
    ctx = AppContext(request)
    rows = ctx.db.list_profiles()
    items = [serialize_profile(row) for row in rows]
    return ok({"items": items, "total": len(items)})


@router.post("/agent-profiles")
async def create_agent_profile(payload: AgentProfilePayload, request: Request):
    ctx = AppContext(request)
    profile_id = payload.id
    if not profile_id or not re.fullmatch(PROFILE_ID_RE, profile_id):
        raise validation_error(
            "id 必须匹配 ^[a-z0-9][a-z0-9_-]{1,63}$", field="id"
        )
    if ctx.db.get_profile(profile_id) is not None:
        raise conflict(f"Agent Profile ID 已存在: {profile_id}", profile_id=profile_id)
    data = _build_profile_data(payload, None, profile_id)
    row = ctx.db.create_profile(data)
    return ok(serialize_profile(row), message="created", status_code=201)


@router.put("/agent-profiles/{profile_id}")
async def update_agent_profile(
    profile_id: str, payload: AgentProfilePayload, request: Request
):
    ctx = AppContext(request)
    row = ctx.db.get_profile(profile_id)
    if row is None:
        raise not_found("Agent Profile 不存在")
    if payload.id is not None and payload.id != profile_id:
        raise validation_error("请求体 id 与路径参数不一致", field="id")
    existing = parse_profile_row(row)
    data = _build_profile_data(payload, existing, profile_id)
    updated = ctx.db.update_profile(profile_id, data)
    return ok(serialize_profile(updated or row))


@router.delete("/agent-profiles/{profile_id}")
async def delete_agent_profile(profile_id: str, request: Request):
    ctx = AppContext(request)
    if ctx.db.get_profile(profile_id) is None:
        raise not_found("Agent Profile 不存在")
    ctx.db.delete_profile(profile_id)
    return ok({"id": profile_id, "deleted": True})


@router.post("/agent-profiles/{profile_id}/test")
async def test_agent_profile(profile_id: str, request: Request):
    ctx = AppContext(request)
    row = ctx.db.get_profile(profile_id)
    if row is None:
        raise not_found("Agent Profile 不存在")
    profile = parse_profile_row(row)
    config = profile.get("config") or {}
    if profile["adapter_type"] == "orca":
        return ok(await probe_orca_status(config))
    if profile["adapter_type"] == "cli":
        command = config.get("command")
        if isinstance(command, str):
            command = shlex.split(command)
        if not command:
            return ok(
                {
                    "ok": False,
                    "adapter_type": "cli",
                    "message": "命令模板未配置",
                }
            )
        executable = str(command[0])
        if "/" in executable or executable.startswith("."):
            found = Path(executable).expanduser().exists()
        else:
            found = shutil.which(executable) is not None
        return ok(
            {
                "ok": bool(found),
                "adapter_type": "cli",
                "message": f"命令可用: {executable}" if found else f"命令不可用: {executable}",
                "command": executable,
            }
        )
    env_name = str(config.get("api_key_env") or "OPENAI_API_KEY")
    if not os.environ.get(env_name):
        return ok(
            {
                "ok": False,
                "adapter_type": "openai_api",
                "message": f"环境变量 {env_name} 未设置",
            }
        )
    base_url = str(config.get("base_url") or "").rstrip("/")
    if not base_url:
        return ok(
            {
                "ok": False,
                "adapter_type": "openai_api",
                "message": "base_url 未配置",
            }
        )
    headers = {"Authorization": f"Bearer {os.environ.get(env_name, '')}"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
            response = await client.get(f"{base_url}/models", headers=headers)
        ok_flag = response.status_code < 400
        return ok(
            {
                "ok": ok_flag,
                "adapter_type": "openai_api",
                "message": "模型服务连通" if ok_flag else f"模型服务返回 HTTP {response.status_code}",
                "status_code": response.status_code,
            }
        )
    except httpx.HTTPError as exc:
        return ok(
            {
                "ok": False,
                "adapter_type": "openai_api",
                "message": f"模型服务不可达: {exc.__class__.__name__}",
            }
        )


# ---------------------------------------------------------------------------
# Repos
# ---------------------------------------------------------------------------
async def _validate_repo_data(data: Dict[str, Any]) -> Dict[str, Any]:
    repo_id = str(data.get("id") or "")
    if not re.fullmatch(PROFILE_ID_RE, repo_id):
        raise validation_error("id 必须匹配 ^[a-z0-9][a-z0-9_-]{1,63}$", field="id")
    name = _require_non_empty_str(data.get("name"), "name", 200)
    local_path = _require_non_empty_str(data.get("local_path"), "local_path", 1000)
    resolved_path = str(Path(local_path).expanduser())
    if not await asyncio.to_thread(
        git_manager.validate_git_repo, resolved_path, False
    ):
        raise precondition_failed(
            f"local_path 必须是存在的合法 Git 仓库根目录: {local_path}",
            field="local_path",
        )
    base_branch = _require_non_empty_str(
        data.get("default_base_branch"), "default_base_branch", 120
    )
    verify_commands = data.get("verify_commands") or []
    if not isinstance(verify_commands, list) or not all(
        isinstance(item, str) for item in verify_commands
    ):
        raise validation_error("verify_commands 必须是字符串数组", field="verify_commands")
    sensitive_paths = data.get("sensitive_paths") or []
    if not isinstance(sensitive_paths, list) or not all(
        isinstance(item, str) for item in sensitive_paths
    ):
        raise validation_error("sensitive_paths 必须是字符串数组", field="sensitive_paths")
    for pattern in sensitive_paths:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise validation_error(
                f"sensitive_paths 存在非法正则 {pattern!r}: {exc}",
                field="sensitive_paths",
            )
    env_raw = data.get("env") or {}
    if not isinstance(env_raw, dict):
        raise validation_error("env 必须是对象", field="env")
    env = {}
    for key, value in env_raw.items():
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise validation_error(
                f"env.{key} 必须是字符串", field=f"env.{key}"
            )
        env[str(key)] = "" if value is None else str(value)
    timeout_raw = data.get("timeout_sec")
    if timeout_raw is None:
        timeout_sec = 600
    else:
        timeout_sec = _require_int_range(timeout_raw, "timeout_sec", 1, 86400)
    repo_guidelines_raw = data.get("repo_guidelines")
    if repo_guidelines_raw is None:
        repo_guidelines = ""
    elif not isinstance(repo_guidelines_raw, str):
        raise validation_error(
            "repo_guidelines 必须是字符串", field="repo_guidelines"
        )
    else:
        repo_guidelines = repo_guidelines_raw
        if len(repo_guidelines) > 20000:
            raise validation_error(
                "repo_guidelines 长度不能超过 20000", field="repo_guidelines"
            )
    checklist_raw = data.get("review_checklist")
    if checklist_raw is None:
        checklist_raw = []
    if not isinstance(checklist_raw, list) or not all(
        isinstance(item, str) for item in checklist_raw
    ):
        raise validation_error(
            "review_checklist 必须是字符串数组", field="review_checklist"
        )
    review_checklist = [item.strip() for item in checklist_raw if item.strip()]
    if len(review_checklist) > 50:
        raise validation_error(
            "review_checklist 最多允许 50 条", field="review_checklist"
        )
    if any(len(item) > 1000 for item in review_checklist):
        raise validation_error(
            "review_checklist 单条长度不能超过 1000", field="review_checklist"
        )
    return {
        "id": repo_id,
        "name": name,
        "local_path": resolved_path,
        "default_base_branch": base_branch,
        "verify_commands": [str(item) for item in verify_commands],
        "sensitive_paths": [str(item) for item in sensitive_paths],
        "env": env,
        "timeout_sec": timeout_sec,
        "repo_guidelines": repo_guidelines,
        "review_checklist": review_checklist,
    }


async def _build_repo_data(
    payload: RepoPayload, existing: Optional[Dict[str, Any]], repo_id: str
) -> Dict[str, Any]:
    base = dict(existing or {})
    merged: Dict[str, Any] = {"id": repo_id}
    for field in (
        "name",
        "local_path",
        "default_base_branch",
        "verify_commands",
        "sensitive_paths",
        "env",
        "timeout_sec",
        "repo_guidelines",
        "review_checklist",
    ):
        value = getattr(payload, field)
        merged[field] = value if value is not None else base.get(field)
    return await _validate_repo_data(merged)


@router.get("/repos")
async def list_repos(request: Request):
    ctx = AppContext(request)
    rows = ctx.db.list_repos()
    items = [serialize_repo(row) for row in rows]
    return ok({"items": items, "total": len(items)})


@router.post("/repos")
async def create_repo(payload: RepoPayload, request: Request):
    ctx = AppContext(request)
    repo_id = payload.id
    if not repo_id or not re.fullmatch(PROFILE_ID_RE, repo_id):
        raise validation_error("id 必须匹配 ^[a-z0-9][a-z0-9_-]{1,63}$", field="id")
    if ctx.db.get_repo(repo_id) is not None:
        raise conflict(f"仓库 ID 已存在: {repo_id}", repo_id=repo_id)
    data = await _build_repo_data(payload, None, repo_id)
    row = ctx.db.create_repo(data)
    return ok(serialize_repo(row), message="created", status_code=201)


@router.put("/repos/{repo_id}")
async def update_repo(repo_id: str, payload: RepoPayload, request: Request):
    ctx = AppContext(request)
    row = ctx.db.get_repo(repo_id)
    if row is None:
        raise not_found("仓库不存在")
    if payload.id is not None and payload.id != repo_id:
        raise validation_error("请求体 id 与路径参数不一致", field="id")
    existing = parse_repo_row(row)
    data = await _build_repo_data(payload, existing, repo_id)
    updated = ctx.db.update_repo(repo_id, data)
    return ok(serialize_repo(updated or row))


@router.delete("/repos/{repo_id}")
async def delete_repo(repo_id: str, request: Request):
    ctx = AppContext(request)
    if ctx.db.get_repo(repo_id) is None:
        raise not_found("仓库不存在")
    ctx.db.delete_repo(repo_id)
    return ok({"id": repo_id, "deleted": True})


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _require_int_range(value: Any, field: str, min_value: int, max_value: Optional[int]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise validation_error(f"{field} 必须是整数", field=field)
    if value < min_value or (max_value is not None and value > max_value):
        bound = f"{min_value}~{max_value}" if max_value is not None else f">= {min_value}"
        raise validation_error(f"{field} 必须在 {bound} 范围内", field=field)
    return value


def _validate_settings(ctx: AppContext, settings: Dict[str, Any]) -> None:
    workflow = settings.get("workflow")
    if not isinstance(workflow, dict):
        raise validation_error("workflow 必须是对象", field="workflow")
    default_execution_mode = workflow.get("default_execution_mode")
    if default_execution_mode not in EXECUTION_MODES:
        raise validation_error(
            f"workflow.default_execution_mode 只能是 {list(EXECUTION_MODES)}",
            field="workflow.default_execution_mode",
        )

    prompt_templates = settings.get("prompt_templates")
    if not isinstance(prompt_templates, dict):
        raise validation_error("prompt_templates 必须是对象", field="prompt_templates")
    global_guidelines = prompt_templates.get("global_guidelines", "")
    if not isinstance(global_guidelines, str):
        raise validation_error(
            "prompt_templates.global_guidelines 必须是字符串",
            field="prompt_templates.global_guidelines",
        )
    if len(global_guidelines) > 20000:
        raise validation_error(
            "prompt_templates.global_guidelines 长度不能超过 20000",
            field="prompt_templates.global_guidelines",
        )
    global_checklist = prompt_templates.get("global_review_checklist", [])
    if not isinstance(global_checklist, list) or not all(
        isinstance(item, str) for item in global_checklist
    ):
        raise validation_error(
            "prompt_templates.global_review_checklist 必须是字符串数组",
            field="prompt_templates.global_review_checklist",
        )
    if len(global_checklist) > 50:
        raise validation_error(
            "prompt_templates.global_review_checklist 最多允许 50 条",
            field="prompt_templates.global_review_checklist",
        )

    agents = settings.get("default_stage_agents")
    if not isinstance(agents, dict):
        raise validation_error("default_stage_agents 必须是对象", field="default_stage_agents")
    for key in agents:
        if key not in AGENT_STAGES:
            raise validation_error(
                f"default_stage_agents 仅支持 {list(AGENT_STAGES)}", field="default_stage_agents"
            )
    for stage in AGENT_STAGES:
        profile_id = agents.get(stage)
        if not profile_id:
            raise validation_error(
                f"default_stage_agents 缺少 {stage} 阶段配置", field="default_stage_agents"
            )
        row = ctx.db.get_profile(str(profile_id))
        if row is None:
            raise not_found(f"Agent Profile 不存在: {profile_id}")
        profile = parse_profile_row(row)
        if not profile["enabled"] or stage not in profile["supported_stages"]:
            raise validation_error(
                f"Agent Profile {profile_id} 不可用或不支持阶段 {stage}",
                field=f"default_stage_agents.{stage}",
            )

    gate = settings.get("gate")
    if not isinstance(gate, dict):
        raise validation_error("gate 必须是对象", field="gate")
    _require_int_range(gate.get("risk_score_threshold"), "gate.risk_score_threshold", 0, 100)
    _require_int_range(gate.get("max_changed_files"), "gate.max_changed_files", 0, None)
    _require_int_range(gate.get("max_changed_lines"), "gate.max_changed_lines", 0, None)
    _require_int_range(gate.get("max_questions"), "gate.max_questions", 0, None)
    severities = gate.get("block_severities")
    if not isinstance(severities, list) or not all(
        isinstance(item, str) and item in SEVERITY_LEVELS for item in severities
    ):
        raise validation_error(
            f"gate.block_severities 必须是 {list(SEVERITY_LEVELS)} 的子集",
            field="gate.block_severities",
        )
    if not isinstance(gate.get("default_auto_merge"), bool):
        raise validation_error(
            "gate.default_auto_merge 必须是布尔值", field="gate.default_auto_merge"
        )

    notifications = settings.get("notifications")
    if not isinstance(notifications, dict):
        raise validation_error("notifications 必须是对象", field="notifications")
    macos = notifications.get("macos_desktop") or {}
    if not isinstance(macos, dict) or not isinstance(macos.get("enabled"), bool):
        raise validation_error(
            "notifications.macos_desktop.enabled 必须是布尔值",
            field="notifications.macos_desktop.enabled",
        )
    smtp = notifications.get("smtp") or {}
    if not isinstance(smtp, dict):
        raise validation_error("notifications.smtp 必须是对象", field="notifications.smtp")
    if not isinstance(smtp.get("enabled"), bool):
        raise validation_error(
            "notifications.smtp.enabled 必须是布尔值", field="notifications.smtp.enabled"
        )
    port = smtp.get("port", 465)
    _require_int_range(port, "notifications.smtp.port", 1, 65535)
    to_list = smtp.get("to") or []
    if not isinstance(to_list, list) or not all(isinstance(item, str) for item in to_list):
        raise validation_error("notifications.smtp.to 必须是字符串数组", field="notifications.smtp.to")
    webhook = notifications.get("webhook") or {}
    if not isinstance(webhook, dict):
        raise validation_error("notifications.webhook 必须是对象", field="notifications.webhook")
    if not isinstance(webhook.get("enabled"), bool):
        raise validation_error(
            "notifications.webhook.enabled 必须是布尔值",
            field="notifications.webhook.enabled",
        )
    if webhook.get("url") is not None and not isinstance(webhook.get("url"), str):
        raise validation_error(
            "notifications.webhook.url 必须是字符串", field="notifications.webhook.url"
        )

    jira = settings.get("jira")
    if not isinstance(jira, dict):
        raise validation_error("jira 必须是对象", field="jira")
    base_url = jira.get("base_url")
    if not isinstance(base_url, str) or not base_url.strip():
        raise validation_error("jira.base_url 不能为空", field="jira.base_url")
    no_proxy = jira.get("no_proxy_hosts") or []
    if not isinstance(no_proxy, list) or not all(isinstance(item, str) for item in no_proxy):
        raise validation_error("jira.no_proxy_hosts 必须是字符串数组", field="jira.no_proxy_hosts")
    if jira.get("credential_source") not in ("rbw", "env"):
        raise validation_error(
            "jira.credential_source 只能是 rbw 或 env", field="jira.credential_source"
        )
    if jira.get("rbw_entry") is not None and not isinstance(jira.get("rbw_entry"), str):
        raise validation_error("jira.rbw_entry 必须是字符串", field="jira.rbw_entry")
    if jira.get("me") is not None and not isinstance(jira.get("me"), str):
        raise validation_error("jira.me 必须是字符串", field="jira.me")


@router.get("/settings")
async def get_settings(request: Request):
    ctx = AppContext(request)
    return ok(serialize_settings(ctx.db.get_settings()))


@router.put("/settings")
async def update_settings(request: Request):
    ctx = AppContext(request)
    try:
        body = await request.json()
    except Exception:
        raise validation_error("请求体必须是合法 JSON 对象", field="body")
    if not isinstance(body, dict):
        raise validation_error("请求体必须是 JSON 对象", field="body")
    current = ctx.db.get_settings()
    merged = _deep_merge(current, body)
    _validate_settings(ctx, merged)
    saved = ctx.db.save_settings(merged)
    return ok(serialize_settings(saved))
