"""Pydantic 数据模型：结构化产物 Schema、API 请求体模型与状态枚举。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------
# 状态与枚举常量
# ---------------------------------------------------------------------------
STAGES: List[str] = [
    "fetch_input",
    "decompose",
    "implement",
    "verify_diff",
    "review",
    "gate_eval",
]
AGENT_STAGES = ("decompose", "implement", "review")

RUN_STATUSES = [
    "QUEUED",
    "RUNNING",
    "WAITING_DECOMPOSE_CONFIRM",
    "WAITING_NEXT_STEP",
    "WAITING_HUMAN",
    "AUTO_PASSED",
    "MERGED",
    "REJECTED",
    "FAILED",
    "CANCELLED",
]
TERMINAL_RUN_STATUSES = ("MERGED", "REJECTED", "CANCELLED")
STEP_STATUSES = [
    "PENDING",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "SKIPPED",
]
TERMINAL_STEP_STATUSES = ("SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED")
ACTION_TYPES = (
    "approve_decompose",
    "approve_merge",
    "request_changes",
    "reject",
    "proceed_next",
)
EXECUTION_MODES = ("step_by_step", "pause_after_decompose", "auto")
ADAPTER_TYPES = ("cli", "openai_api", "orca")
SEVERITY_LEVELS = ("blocker", "high", "medium", "low", "info")

JIRA_KEY_RE = r"^[A-Z][A-Z0-9_]+-\d+$"
PROFILE_ID_RE = r"^[a-z0-9][a-z0-9_-]{1,63}$"


# ---------------------------------------------------------------------------
# 结构化阶段产物 Schema
# ---------------------------------------------------------------------------
class Subtask(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    title: str
    description: str = ""
    files: List[str] = Field(default_factory=list)


class DecomposeResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    subtasks: List[Subtask] = Field(default_factory=list)
    affected_files: List[str] = Field(default_factory=list)
    acceptance_criteria: List[str] = Field(default_factory=list)
    open_questions: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)

    @field_validator("subtasks", mode="before")
    @classmethod
    def _coerce_subtasks(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        coerced: List[Any] = []
        for item in value:
            if isinstance(item, str):
                coerced.append({"title": item})
            else:
                coerced.append(item)
        return coerced

    @field_validator("open_questions", "risks", mode="before")
    @classmethod
    def _coerce_string_items(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        coerced: List[str] = []
        for item in value:
            if isinstance(item, str):
                text = item.strip()
                if text:
                    coerced.append(text)
            elif isinstance(item, dict):
                primary = (
                    item.get("question")
                    or item.get("title")
                    or item.get("item")
                    or item.get("risk")
                    or item.get("detail")
                    or ""
                )
                extra = item.get("suggestion") or item.get("note") or item.get("impact") or ""
                text = str(primary).strip()
                extra_text = str(extra).strip()
                if text and extra_text:
                    coerced.append(f"{text}（建议：{extra_text}）")
                elif text:
                    coerced.append(text)
                elif extra_text:
                    coerced.append(extra_text)
        return coerced


class Question(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = "Q1"
    severity: str = "medium"
    category: str = ""
    file: str = ""
    line: Optional[int] = None
    title: str = ""
    detail: str = ""
    suggestion: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, value: Any) -> str:
        text = str(value or "medium").strip().lower()
        return text if text in SEVERITY_LEVELS else "medium"


class ChecklistItemResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    item: str = ""
    status: str = "na"
    note: str = ""

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: Any) -> str:
        text = str(value or "na").strip().lower()
        return text if text in ("pass", "warn", "fail", "na") else "na"


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    risk_score: int = Field(default=0, ge=0, le=100)
    requirement_coverage: str = "unknown"
    questions: List[Question] = Field(default_factory=list)
    test_gaps: List[str] = Field(default_factory=list)
    recommendation: str = "human_review"
    checklist_results: List[ChecklistItemResult] = Field(default_factory=list)


class ImplementSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    notes: List[str] = Field(default_factory=list)
    files_changed: List[str] = Field(default_factory=list)


class RequirementSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_type: str
    source_key: Optional[str] = None
    title: str = ""
    description: str = ""
    acceptance_criteria: List[str] = Field(default_factory=list)
    comments: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# API 请求体模型
# ---------------------------------------------------------------------------
class CreateRunRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_type: str
    source_key: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    repo_id: str = Field(min_length=1)
    base_branch: Optional[str] = Field(default=None, max_length=120)
    stage_agents: Optional[Dict[str, str]] = None
    pause_after_decompose: bool = False
    execution_mode: Optional[str] = None
    auto_merge: Optional[bool] = None
    risk_threshold: Optional[int] = Field(default=None, ge=0, le=100)


class ActionRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: str
    comment: Optional[str] = Field(default=None, max_length=10000)
    edited_decompose: Optional[Dict[str, Any]] = None
    override_implement_agent: Optional[str] = None
    merge_strategy: Optional[str] = None
    override_agent: Optional[str] = None
    extra_instruction: Optional[str] = Field(default=None, max_length=10000)
    run_remaining_auto: bool = False


class RetryStepRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent_profile_id: Optional[str] = None
    extra_instruction: Optional[str] = Field(default=None, max_length=10000)


class CancelRunRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: Optional[str] = None


class AgentProfilePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    name: Optional[str] = None
    adapter_type: Optional[str] = None
    supported_stages: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None
    enabled: Optional[bool] = None


class RepoPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: Optional[str] = None
    name: Optional[str] = None
    local_path: Optional[str] = None
    default_base_branch: Optional[str] = None
    verify_commands: Optional[List[str]] = None
    sensitive_paths: Optional[List[str]] = None
    env: Optional[Dict[str, str]] = None
    timeout_sec: Optional[int] = None
    repo_guidelines: Optional[str] = None
    review_checklist: Optional[List[str]] = None


class RunGroupRepoRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repo_id: str = Field(min_length=1)
    base_branch: Optional[str] = Field(default=None, max_length=120)
    stage_agents: Optional[Dict[str, str]] = None


class CreateRunGroupRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_type: str
    source_key: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    execution_mode: Optional[str] = None
    pause_after_decompose: bool = False
    auto_merge: Optional[bool] = None
    risk_threshold: Optional[int] = Field(default=None, ge=0, le=100)
    repos: List[RunGroupRepoRequest]
