"""Gate Engine：硬门禁 + 软风险分双层判定（fail-closed）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..db.models import (
    REQUIREMENT_COVERAGES,
    REVIEW_RECOMMENDATIONS,
    SEVERITY_LEVELS,
)

DEFAULT_GATE_SETTINGS: Dict[str, Any] = {
    "risk_score_threshold": 25,
    "max_changed_files": 15,
    "max_changed_lines": 500,
    "max_questions": 3,
    "block_severities": ["blocker", "high"],
    "default_auto_merge": False,
}


def _rule(
    key: str,
    label: str,
    triggered: bool,
    message: str,
    value: Any,
    threshold: Any = None,
) -> Dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "triggered": bool(triggered),
        "value": value,
        "threshold": threshold,
        "message": message,
    }


def _normalize_severity(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in SEVERITY_LEVELS else "blocker"


def _validate_review_payload(
    review: Any,
) -> Tuple[List[str], int, str, str, List[Any], List[Dict[str, Any]]]:
    """校验 review 关键字段并 fail-closed 归一化。

    返回 (schema_errors, risk_score, requirement_coverage, recommendation,
          questions, checklist_results)。
    """
    if not isinstance(review, dict):
        return (
            ["review 必须是对象"],
            100,
            "",
            "",
            [],
            [],
        )
    schema_errors: List[str] = []

    summary = review.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        schema_errors.append("summary 缺失或为空")

    risk_raw = review.get("risk_score")
    risk_score = 100
    if isinstance(risk_raw, bool) or not isinstance(risk_raw, (int, float)):
        schema_errors.append("risk_score 缺失或不是数字")
    elif isinstance(risk_raw, float) and not risk_raw.is_integer():
        schema_errors.append("risk_score 必须为整数")
    elif int(risk_raw) < 0 or int(risk_raw) > 100:
        schema_errors.append("risk_score 超出 0~100 范围")
    else:
        risk_score = int(risk_raw)

    coverage_raw = review.get("requirement_coverage")
    coverage = str(coverage_raw or "").strip().lower()
    if coverage not in REQUIREMENT_COVERAGES:
        schema_errors.append(
            f"requirement_coverage 缺失或非法（仅允许 {list(REQUIREMENT_COVERAGES)}）"
        )

    recommendation_raw = review.get("recommendation")
    recommendation = str(recommendation_raw or "").strip().lower()
    if recommendation not in REVIEW_RECOMMENDATIONS:
        schema_errors.append(
            f"recommendation 缺失或非法（仅允许 {list(REVIEW_RECOMMENDATIONS)}）"
        )

    questions_raw = review.get("questions")
    questions: List[Any] = []
    if questions_raw is None:
        questions = []
    elif not isinstance(questions_raw, list):
        schema_errors.append("questions 必须是数组")
    else:
        for item in questions_raw:
            if isinstance(item, dict):
                questions.append(item)
            else:
                schema_errors.append("questions 条目必须是对象")
                break

    checklist_raw = review.get("checklist_results")
    checklist_results: List[Dict[str, Any]] = []
    if checklist_raw is None:
        checklist_results = []
    elif not isinstance(checklist_raw, list):
        schema_errors.append("checklist_results 必须是数组")
    else:
        for item in checklist_raw:
            if isinstance(item, dict):
                checklist_results.append(item)
            else:
                schema_errors.append("checklist_results 条目必须是对象")
                break

    return (
        schema_errors,
        risk_score,
        coverage,
        recommendation,
        questions,
        checklist_results,
    )


def evaluate_gate(
    review: Dict[str, Any],
    verify: Dict[str, Any],
    diff: Dict[str, Any],
    gate_settings: Optional[Dict[str, Any]],
    risk_threshold_override: Optional[int] = None,
    auto_merge: bool = False,
) -> Dict[str, Any]:
    settings = dict(DEFAULT_GATE_SETTINGS)
    if isinstance(gate_settings, dict):
        settings.update(gate_settings)

    max_changed_files = int(settings.get("max_changed_files", 15))
    max_changed_lines = int(settings.get("max_changed_lines", 500))
    max_questions = int(settings.get("max_questions", 3))
    default_threshold = int(settings.get("risk_score_threshold", 25))
    threshold = (
        int(risk_threshold_override)
        if risk_threshold_override is not None
        else default_threshold
    )
    block_severities = [
        str(item).strip().lower() for item in (settings.get("block_severities") or [])
    ]

    verify = verify if isinstance(verify, dict) else {}
    diff = diff if isinstance(diff, dict) else {}

    verify_exit = int(verify.get("exit_code", 0) or 0)
    verify_skipped = verify.get("skipped") is True
    if (
        not verify_skipped
        and "skipped" in verify
        and isinstance(verify.get("commands"), list)
        and len(verify.get("commands")) == 0
    ):
        verify_skipped = True

    summary = (diff or {}).get("summary") or {}
    files = (diff or {}).get("files") or []
    changed_files = int(summary.get("files_changed", len(files)))
    insertions = int(summary.get("insertions", 0))
    deletions = int(summary.get("deletions", 0))
    changed_lines = int(summary.get("changed_lines", insertions + deletions))
    sensitive_hits = list(summary.get("sensitive_hits") or [])
    if not sensitive_hits:
        sensitive_hits = [item.get("path") for item in files if item.get("is_sensitive")]

    (
        schema_errors,
        risk_score,
        coverage,
        recommendation,
        questions,
        checklist_results,
    ) = _validate_review_payload(review)

    blocking_questions = [
        q
        for q in questions
        if _normalize_severity(q.get("severity")) in block_severities
    ]
    checklist_fail_items = [
        item
        for item in checklist_results
        if str(item.get("status", "")).strip().lower() == "fail"
    ]

    hard_gates: List[Dict[str, Any]] = [
        _rule(
            "review_schema_invalid",
            "审查报告结构非法",
            len(schema_errors) > 0,
            "审查报告缺失关键字段或字段非法: " + "; ".join(schema_errors),
            schema_errors,
            0,
        ),
        _rule(
            "verify_exit_code",
            "验证命令退出码",
            verify_exit != 0,
            f"验证命令失败，exit_code={verify_exit}",
            verify_exit,
            0,
        ),
        _rule(
            "verify_skipped",
            "未配置验证命令",
            verify_skipped,
            "仓库未配置验证命令，无法自动放行/合并，需人工确认",
            verify_skipped,
            False,
        ),
        _rule(
            "requirement_coverage",
            "需求覆盖率不足",
            coverage != "complete",
            f"需求覆盖状态为 {coverage or '缺失'}，非 complete，需人工确认",
            coverage or None,
            "complete",
        ),
        _rule(
            "recommendation",
            "审查建议非通过",
            recommendation != "approve_or_human",
            f"审查建议为 {recommendation or '缺失'}，非 approve_or_human，需人工确认",
            recommendation or None,
            "approve_or_human",
        ),
        _rule(
            "checklist_failed",
            "审查核对清单未通过",
            len(checklist_fail_items) > 0,
            "审查核对清单存在 fail 项: "
            + ", ".join(str(item.get("item") or "") for item in checklist_fail_items[:5]),
            [item.get("item") for item in checklist_fail_items],
            0,
        ),
        _rule(
            "no_changes",
            "无任何代码改动",
            changed_files == 0,
            "本次变更没有任何文件改动",
            changed_files,
            ">=1",
        ),
        _rule(
            "max_changed_files",
            "变更文件数超限",
            changed_files > max_changed_files,
            f"变更文件数 {changed_files} 超过阈值 {max_changed_files}",
            changed_files,
            max_changed_files,
        ),
        _rule(
            "max_changed_lines",
            "变更行数超限",
            changed_lines > max_changed_lines,
            f"变更行数 {changed_lines} 超过阈值 {max_changed_lines}",
            changed_lines,
            max_changed_lines,
        ),
        _rule(
            "sensitive_paths",
            "敏感路径命中",
            len(sensitive_hits) > 0,
            f"改动命中敏感路径: {', '.join(str(x) for x in sensitive_hits[:5])}",
            sensitive_hits,
            0,
        ),
        _rule(
            "blocking_questions",
            "存在阻塞级疑问",
            len(blocking_questions) > 0,
            f"存在 {len(blocking_questions)} 个严重度为 {block_severities} 的疑问点",
            [q.get("id") for q in blocking_questions],
            0,
        ),
    ]
    soft_rules: List[Dict[str, Any]] = [
        _rule(
            "risk_score",
            "综合风险分",
            risk_score > threshold,
            f"风险分 {risk_score} 超过阈值 {threshold}",
            risk_score,
            threshold,
        ),
        _rule(
            "question_count",
            "疑问总数",
            len(questions) > max_questions,
            f"疑问数 {len(questions)} 超过阈值 {max_questions}",
            len(questions),
            max_questions,
        ),
    ]

    hits: List[Dict[str, Any]] = []
    for item in hard_gates:
        if item["triggered"]:
            hit = dict(item)
            hit["type"] = "hard"
            hits.append(hit)
    for item in soft_rules:
        if item["triggered"]:
            hit = dict(item)
            hit["type"] = "soft"
            hits.append(hit)

    passed = len(hits) == 0
    decision = "AUTO_PASSED" if passed else "WAITING_HUMAN"
    result = {
        "passed": passed,
        "decision": decision,
        "risk_score": risk_score,
        "risk_threshold": threshold,
        "auto_merge": bool(auto_merge),
        "hard_gates": hard_gates,
        "soft_rules": soft_rules,
        "hits": hits,
        "summary": (
            "全部门禁规则通过"
            if passed
            else f"命中 {len(hits)} 条门禁规则: " + ", ".join(str(h["key"]) for h in hits)
        ),
    }
    return result
