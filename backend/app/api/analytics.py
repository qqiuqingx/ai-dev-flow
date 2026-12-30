"""质量与门禁校准统计分析接口。"""
from __future__ import annotations

from statistics import median
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query, Request

from .common import AppContext, ok
from ..errors import validation_error
from ..utils import json_loads

router = APIRouter(prefix="/api/v1/analytics", tags=["analytics"])

RISK_BUCKETS = (
    ("0-10", 0, 10),
    ("11-25", 11, 25),
    ("26-50", 26, 50),
    ("51-100", 51, 100),
)


def _ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def _latest_gate_statuses(db: Any) -> Dict[str, Optional[str]]:
    rows = db.fetchall(
        """
        SELECT run_id, output_json FROM run_steps
         WHERE stage = 'gate_eval' AND output_json IS NOT NULL
         ORDER BY rowid ASC
        """
    )
    statuses: Dict[str, Optional[str]] = {}
    for row in rows:
        parsed = json_loads(row.get("output_json"), None)
        if not isinstance(parsed, dict):
            continue
        gate_status = parsed.get("status") or parsed.get("decision")
        if gate_status:
            statuses[row["run_id"]] = str(gate_status)
    return statuses


def _first_iteration_gate_results(db: Any) -> Dict[str, Dict[str, Any]]:
    rows = db.fetchall(
        """
        SELECT run_id, output_json FROM run_steps
         WHERE stage = 'gate_eval' AND iteration = 1 AND output_json IS NOT NULL
         ORDER BY rowid ASC
        """
    )
    results: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        parsed = json_loads(row.get("output_json"), None)
        if isinstance(parsed, dict):
            results[row["run_id"]] = parsed
    return results


def _first_pass_succeeded(run: Dict[str, Any], first_gate: Dict[str, Any]) -> bool:
    gate = first_gate.get(run["id"]) if isinstance(first_gate, dict) else None
    if not isinstance(gate, dict):
        return False
    if gate.get("passed") is True:
        return True
    return gate.get("status") in ("AUTO_PASSED", "MERGED") or gate.get("decision") in (
        "AUTO_PASSED",
        "MERGED",
    )


def _request_changes_runs(db: Any) -> set:
    rows = db.fetchall(
        "SELECT DISTINCT run_id FROM human_actions WHERE action = 'request_changes'"
    )
    return {row["run_id"] for row in rows}


def _is_auto_passed(run: Dict[str, Any], gate_status: Optional[str]) -> bool:
    status = run.get("status")
    if status == "AUTO_PASSED":
        return True
    if status == "MERGED":
        return gate_status in (None, "MERGED", "AUTO_PASSED")
    return False


@router.get("/quality")
async def get_quality_analytics(
    request: Request,
    repo_id: Optional[str] = Query(default=None),
    limit: int = Query(default=100),
):
    ctx = AppContext(request)
    if limit < 1 or limit > 1000:
        raise validation_error("limit 必须在 1~1000 之间", field="limit")

    all_rows = ctx.db.fetchall("SELECT * FROM runs ORDER BY created_at DESC, rowid DESC")
    rows = [row for row in all_rows if not repo_id or row["repo_id"] == repo_id]
    total = len(rows)

    changes_runs = _request_changes_runs(ctx.db)
    gate_statuses = _latest_gate_statuses(ctx.db)
    first_gates = _first_iteration_gate_results(ctx.db)

    def had_changes(run: Dict[str, Any]) -> bool:
        return run["id"] in changes_runs

    statuses = [row["status"] for row in rows]
    merged = sum(1 for status in statuses if status == "MERGED")
    auto_passed = sum(1 for status in statuses if status == "AUTO_PASSED")
    failed = sum(1 for status in statuses if status == "FAILED")
    waiting = sum(
        1
        for status in statuses
        if status in ("WAITING_DECOMPOSE_CONFIRM", "WAITING_NEXT_STEP", "WAITING_HUMAN")
    )
    active = sum(1 for status in statuses if status in ("QUEUED", "RUNNING"))
    completed = merged + auto_passed

    scores = [
        int(row["risk_score"])
        for row in rows
        if row.get("risk_score") is not None
    ]
    bucket_counts: Dict[str, int] = {label: 0 for label, _min, _max in RISK_BUCKETS}
    for score in scores:
        for label, min_value, max_value in RISK_BUCKETS:
            if min_value <= score <= max_value:
                bucket_counts[label] += 1
                break
        else:
            if score > 100:
                bucket_counts["51-100"] += 1
            elif score < 0:
                bucket_counts["0-10"] += 1

    changes_count = sum(1 for row in rows if had_changes(row))
    auto_pass_count = sum(
        1 for row in rows if _is_auto_passed(row, gate_statuses.get(row["id"]))
    )
    rework_after_first_pass = sum(
        1
        for row in rows
        if had_changes(row) and _first_pass_succeeded(row, first_gates)
    )
    iterations = [int(row.get("iteration") or 1) for row in rows]

    trend = []
    for row in rows[:limit]:
        trend.append(
            {
                "run_id": row["id"],
                "title": row.get("title") or "",
                "repo_id": row["repo_id"],
                "risk_score": row.get("risk_score"),
                "status": row["status"],
                "iterations": int(row.get("iteration") or 1),
                "had_changes_requested": had_changes(row),
                "created_at": row.get("created_at"),
            }
        )

    by_repo: List[Dict[str, Any]] = []
    repo_ids = sorted({row["repo_id"] for row in rows})
    for current_repo in repo_ids:
        repo_rows = [row for row in rows if row["repo_id"] == current_repo]
        repo_scores = [
            int(row["risk_score"])
            for row in repo_rows
            if row.get("risk_score") is not None
        ]
        rework_or_reject = sum(
            1
            for row in repo_rows
            if had_changes(row) or row["status"] == "REJECTED"
        )
        by_repo.append(
            {
                "repo_id": current_repo,
                "total": len(repo_rows),
                "avg_risk_score": (
                    round(sum(repo_scores) / len(repo_scores), 2)
                    if repo_scores
                    else None
                ),
                "reject_or_rework_rate": _ratio(rework_or_reject, len(repo_rows)),
                "merged_count": sum(
                    1 for row in repo_rows if row["status"] == "MERGED"
                ),
            }
        )
    by_repo.sort(key=lambda item: (-item["total"], item["repo_id"]))

    settings = ctx.db.get_settings()
    risk_threshold = int((settings.get("gate") or {}).get("risk_score_threshold", 25))

    return ok(
        {
            "summary": {
                "total_runs": total,
                "completed_runs": completed,
                "completed_or_merged": completed,
                "merged_runs": merged,
                "auto_passed_runs": auto_passed,
                "failed_runs": failed,
                "waiting_human_runs": waiting,
                "active_runs": active,
            },
            "risk_score": {
                "sample_count": len(scores),
                "avg": round(sum(scores) / len(scores), 2) if scores else None,
                "median": float(median(scores)) if scores else None,
                "buckets": [
                    {
                        "label": label,
                        "min": min_value,
                        "max": max_value,
                        "count": bucket_counts[label],
                    }
                    for label, min_value, max_value in RISK_BUCKETS
                ],
            },
            "quality": {
                "request_changes_count": changes_count,
                "request_changes_rate": _ratio(changes_count, total),
                "auto_pass_count": auto_pass_count,
                "auto_pass_rate": _ratio(auto_pass_count, total),
                "rework_after_first_pass_count": rework_after_first_pass,
                "avg_iterations": (
                    round(sum(iterations) / len(iterations), 2) if iterations else 0
                ),
            },
            "trend": trend,
            "by_repo": by_repo,
            "threshold": risk_threshold,
            "filters": {"repo_id": repo_id, "limit": limit},
        }
    )
