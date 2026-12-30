"""Gate Engine：硬门禁 + 软风险分双层判定。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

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


def evaluate_gate(
    review: Dict[str, Any],
    verify: Dict[str, Any],
    diff: Dict[str, Any],
    gate_settings: Optional[Dict[str, Any]],
    risk_threshold_override: Optional[int] = None,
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

    verify_exit = int(verify.get("exit_code", 0) or 0)
    summary = (diff or {}).get("summary") or {}
    files = (diff or {}).get("files") or []
    changed_files = int(summary.get("files_changed", len(files)))
    insertions = int(summary.get("insertions", 0))
    deletions = int(summary.get("deletions", 0))
    changed_lines = int(summary.get("changed_lines", insertions + deletions))
    sensitive_hits = list(summary.get("sensitive_hits") or [])
    if not sensitive_hits:
        sensitive_hits = [item.get("path") for item in files if item.get("is_sensitive")]

    questions = list(review.get("questions") or [])
    blocking_questions = [
        q for q in questions if str(q.get("severity", "")).strip().lower() in block_severities
    ]
    risk_score = int(review.get("risk_score", 0) or 0)

    hard_gates: List[Dict[str, Any]] = [
        _rule(
            "verify_exit_code",
            "验证命令退出码",
            verify_exit != 0,
            f"验证命令失败，exit_code={verify_exit}",
            verify_exit,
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
