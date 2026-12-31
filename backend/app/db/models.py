"""Pydantic 数据模型：结构化产物 Schema、API 请求体模型与状态枚举。"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
    "refine_decompose",
    "approve_merge",
    "request_changes",
    "reject",
    "proceed_next",
)
EXECUTION_MODES = ("step_by_step", "pause_after_decompose", "auto")
ORCA_OPEN_MODES = ("worktree", "diff")
ORCA_STEP_OPEN_MODES = ("auto", "session", "worktree", "diff")
ORCA_MESSAGE_TYPES = ("status", "dispatch", "question", "handoff", "escalation")
ORCA_DELIVERY_MODES = ("queue", "immediate")
ADAPTER_TYPES = ("cli", "openai_api", "orca")
SEVERITY_LEVELS = ("blocker", "high", "medium", "low", "info")
REQUIREMENT_COVERAGES = ("complete", "partial", "none")
REVIEW_RECOMMENDATIONS = ("approve_or_human", "human_review", "reject")

QUESTION_CATEGORIES = ("internal_tech", "external_contract", "business_rule", "general")
QUESTION_ANSWER_STATUSES = ("pending", "confirmed", "adopt_recommended", "deferred")
QUESTION_CATEGORY_LABELS = {
    "internal_tech": "内部技术",
    "external_contract": "外部契约",
    "business_rule": "业务拍板",
    "general": "一般",
}
QUESTION_STATUS_LABELS = {
    "pending": "待确认",
    "confirmed": "已拍板",
    "adopt_recommended": "采纳推荐",
    "deferred": "暂缓/Mock",
}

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


class DecomposeQuestionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = "Q1"
    question: str
    category: str = "general"
    blocking: bool = True
    recommended_answer: str = ""
    owner: str = ""

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, value: Any) -> str:
        text = str(value or "general").strip().lower()
        return text if text in QUESTION_CATEGORIES else "general"

    @field_validator("blocking", mode="before")
    @classmethod
    def _normalize_blocking(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() not in ("false", "0", "no")
        return True if value is None else bool(value)


class DecomposeResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    subtasks: List[Subtask] = Field(default_factory=list)
    affected_files: List[str] = Field(default_factory=list)
    acceptance_criteria: List[str] = Field(default_factory=list)
    open_questions: List[str] = Field(default_factory=list)
    question_items: List[DecomposeQuestionItem] = Field(default_factory=list)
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

    @field_validator("question_items", mode="before")
    @classmethod
    def _coerce_question_items(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        coerced: List[Any] = []
        for item in value:
            if isinstance(item, str):
                text = item.strip()
                if text:
                    coerced.append({"question": text})
            elif isinstance(item, dict):
                coerced.append(item)
        return coerced

    @model_validator(mode="before")
    @classmethod
    def _sync_question_items(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        raw_questions = data.get("open_questions")
        raw_items = data.get("question_items")
        if not raw_items and isinstance(raw_questions, list) and raw_questions:
            generated: List[Dict[str, Any]] = []
            for item in raw_questions:
                if isinstance(item, str):
                    text = item.strip()
                    if not text:
                        continue
                    generated.append(
                        {"id": f"Q{len(generated) + 1}", "question": text}
                    )
                elif isinstance(item, dict):
                    primary = (
                        item.get("question")
                        or item.get("title")
                        or item.get("item")
                        or item.get("risk")
                        or item.get("detail")
                        or ""
                    )
                    text = str(primary).strip()
                    if not text:
                        continue
                    recommended = (
                        item.get("recommended_answer")
                        or item.get("suggestion")
                        or ""
                    )
                    generated.append(
                        {
                            "id": str(item.get("id") or f"Q{len(generated) + 1}"),
                            "question": text,
                            "category": item.get("category", "general"),
                            "blocking": item.get("blocking", True),
                            "recommended_answer": str(recommended or ""),
                            "owner": str(item.get("owner") or ""),
                        }
                    )
            data["question_items"] = generated
        elif not raw_questions and isinstance(raw_items, list) and raw_items:
            derived: List[str] = []
            for item in raw_items:
                if isinstance(item, str):
                    text = item.strip()
                    if text:
                        derived.append(text)
                elif isinstance(item, dict):
                    question = str(item.get("question") or "").strip()
                    recommended = str(
                        item.get("recommended_answer")
                        or item.get("suggestion")
                        or ""
                    ).strip()
                    if question and recommended:
                        derived.append(f"{question}（建议：{recommended}）")
                    elif question:
                        derived.append(question)
                    elif recommended:
                        derived.append(recommended)
            data["open_questions"] = derived
        return data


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
        # Fail-closed：任何未知严重度（包括 critical/severe/空值）一律按 blocker 处理，
        # 避免被静默降级后绕过 block_severities 门禁。
        text = str(value or "").strip().lower()
        return text if text in SEVERITY_LEVELS else "blocker"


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
    """审查报告 Schema：关键字段必填且枚举受限，缺字段/无效结构必须校验失败（fail-closed）。"""

    model_config = ConfigDict(extra="ignore")

    summary: str
    risk_score: int = Field(ge=0, le=100)
    requirement_coverage: Literal["complete", "partial", "none"]
    questions: List[Question] = Field(default_factory=list)
    test_gaps: List[str] = Field(default_factory=list)
    recommendation: Literal["approve_or_human", "human_review", "reject"]
    checklist_results: List[ChecklistItemResult] = Field(default_factory=list)

    @field_validator("summary", mode="before")
    @classmethod
    def _require_non_empty_summary(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("summary 必须为非空字符串")
        return value

    @field_validator("risk_score", mode="before")
    @classmethod
    def _validate_risk_score(cls, value: Any) -> Any:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("risk_score 必须为 0~100 的整数")
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError("risk_score 必须为 0~100 的整数")
            return int(value)
        return value

    @field_validator("requirement_coverage", mode="before")
    @classmethod
    def _validate_requirement_coverage(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        if text not in REQUIREMENT_COVERAGES:
            raise ValueError(
                f"requirement_coverage 只能是 {list(REQUIREMENT_COVERAGES)}"
            )
        return text

    @field_validator("recommendation", mode="before")
    @classmethod
    def _validate_recommendation(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        if text not in REVIEW_RECOMMENDATIONS:
            raise ValueError(
                f"recommendation 只能是 {list(REVIEW_RECOMMENDATIONS)}"
            )
        return text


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


class QuestionAnswerInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question_id: str = Field(min_length=1, max_length=64)
    status: str = "pending"
    answer: str = Field(default="", max_length=4000)


class SaveDecomposeQARequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    step_id: Optional[str] = None
    answers: List[QuestionAnswerInput] = Field(default_factory=list)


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
    qa_answers: Optional[List[QuestionAnswerInput]] = None


class OpenInOrcaRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Optional[str] = Field(default=None, max_length=32)
    file: Optional[str] = Field(default=None, max_length=1000)
    environment: Optional[str] = Field(default=None, max_length=128)


class OrcaSendRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = Field(min_length=1, max_length=10000)
    subject: Optional[str] = Field(default=None, max_length=200)
    message_id: Optional[str] = Field(default=None, max_length=200)
    type: Optional[str] = Field(default=None, max_length=32)
    interrupt: bool = False
    delivery: Optional[str] = Field(default=None, max_length=16)
    environment: Optional[str] = Field(default=None, max_length=128)
    use_reply: Optional[bool] = None


class OrcaOpenRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Optional[str] = Field(default=None, max_length=32)
    file: Optional[str] = Field(default=None, max_length=1000)
    environment: Optional[str] = Field(default=None, max_length=128)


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
