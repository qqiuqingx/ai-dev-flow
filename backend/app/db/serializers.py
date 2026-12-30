"""数据库行到 API 响应对象的序列化（含敏感字段掩码）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from .database import parse_profile_row, parse_repo_row
from .models import (
    QUESTION_ANSWER_STATUSES,
    QUESTION_CATEGORIES,
    STAGES,
)
from ..utils import json_loads, mask_secrets


def _normalize_blocking(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no")
    return True if value is None else bool(value)


def _normalize_category(value: Any) -> str:
    text = str(value or "general").strip().lower()
    return text if text in QUESTION_CATEGORIES else "general"


def _extract_qa_items(output: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    raw_items = output.get("question_items")
    if isinstance(raw_items, list) and raw_items:
        for index, raw in enumerate(raw_items):
            if isinstance(raw, str):
                raw = {"question": raw}
            if not isinstance(raw, dict):
                continue
            question = str(raw.get("question") or raw.get("title") or "").strip()
            if not question:
                continue
            item_id = str(raw.get("id") or f"Q{index + 1}").strip() or f"Q{index + 1}"
            items.append(
                {
                    "id": item_id,
                    "question": question,
                    "category": _normalize_category(raw.get("category")),
                    "blocking": _normalize_blocking(raw.get("blocking", True)),
                    "recommended_answer": str(raw.get("recommended_answer") or "").strip(),
                    "owner": str(raw.get("owner") or "").strip(),
                }
            )
        return items

    raw_questions = output.get("open_questions")
    if isinstance(raw_questions, list):
        for raw in raw_questions:
            if isinstance(raw, str):
                text = raw.strip()
            elif isinstance(raw, dict):
                primary = (
                    raw.get("question")
                    or raw.get("title")
                    or raw.get("item")
                    or raw.get("risk")
                    or raw.get("detail")
                    or ""
                )
                text = str(primary).strip()
                if not text:
                    text = str(raw.get("suggestion") or "").strip()
            else:
                continue
            if not text:
                continue
            items.append(
                {
                    "id": f"Q{len(items) + 1}",
                    "question": text,
                    "category": "general",
                    "blocking": True,
                    "recommended_answer": "",
                    "owner": "",
                }
            )
    return items


def build_decompose_qa_view(
    db: Any,
    run_id: str,
    decompose_step: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    step = decompose_step or db.find_latest_step(run_id, "decompose")
    items: List[Dict[str, Any]] = []
    step_id: Optional[str] = None
    if step is not None:
        step_id = step.get("id")
        parsed = json_loads(step.get("output_json"), {}) or {}
        base_items = _extract_qa_items(parsed if isinstance(parsed, dict) else {})
        saved_rows = (
            db.list_decompose_qa(run_id, step_id)
            if step_id is not None
            else []
        )
        saved_map = {str(row.get("question_id")): row for row in saved_rows}
        for base in base_items:
            saved = saved_map.get(base["id"]) or {}
            status = str(saved.get("status") or "pending").strip().lower()
            if status not in QUESTION_ANSWER_STATUSES:
                status = "pending"
            items.append(
                {
                    **base,
                    "status": status,
                    "answer": str(saved.get("answer") or ""),
                    "updated_at": saved.get("updated_at"),
                }
            )
    stats = {
        "total": len(items),
        "pending": sum(1 for item in items if item["status"] == "pending"),
        "confirmed": sum(1 for item in items if item["status"] == "confirmed"),
        "adopt_recommended": sum(
            1 for item in items if item["status"] == "adopt_recommended"
        ),
        "deferred": sum(1 for item in items if item["status"] == "deferred"),
        "blocking_pending": sum(
            1
            for item in items
            if item["status"] == "pending" and item["blocking"]
        ),
    }
    return {"step_id": step_id, "items": items, "stats": stats}


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def compute_duration_ms(row: Dict[str, Any]) -> Optional[int]:
    created = _parse_iso(row.get("created_at"))
    if created is None:
        return None
    finished = _parse_iso(row.get("finished_at"))
    if finished is not None:
        delta = finished - created
    else:
        try:
            delta = datetime.now().astimezone() - created
        except TypeError:
            delta = datetime.now(created.tzinfo) - created
    return max(0, int(delta.total_seconds() * 1000))


def compute_next_stage(row: Dict[str, Any]) -> Optional[str]:
    status = row.get("status")
    if status not in ("WAITING_NEXT_STEP", "WAITING_DECOMPOSE_CONFIRM"):
        return None
    current = row.get("current_stage")
    if current not in STAGES:
        return None
    index = STAGES.index(current)
    if index >= len(STAGES) - 1:
        return None
    return STAGES[index + 1]


def serialize_run_summary(row: Dict[str, Any]) -> Dict[str, Any]:
    stage_agents = json_loads(row.get("stage_agents_json"), {}) or {}
    return {
        "id": row["id"],
        "source_type": row["source_type"],
        "source_key": row.get("source_key"),
        "title": row.get("title") or "",
        "repo_id": row["repo_id"],
        "base_branch": row["base_branch"],
        "feature_branch": row.get("feature_branch"),
        "status": row["status"],
        "current_stage": row.get("current_stage"),
        "execution_mode": row.get("execution_mode") or "auto",
        "group_id": row.get("group_id"),
        "next_stage": compute_next_stage(row),
        "iteration": int(row.get("iteration") or 1),
        "risk_score": row.get("risk_score"),
        "stage_agents": stage_agents,
        "duration_ms": compute_duration_ms(row),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "finished_at": row.get("finished_at"),
    }


def serialize_step(row: Dict[str, Any]) -> Dict[str, Any]:
    metrics = json_loads(row.get("metrics_json"), None)
    return {
        "id": row["id"],
        "stage": row["stage"],
        "iteration": int(row.get("iteration") or 1),
        "attempt": int(row.get("attempt") or 1),
        "agent_profile_id": row.get("agent_profile_id"),
        "status": row["status"],
        "metrics": metrics if isinstance(metrics, dict) else None,
        "error_message": row.get("error_message"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
    }


def serialize_human_action(row: Dict[str, Any]) -> Dict[str, Any]:
    payload = json_loads(row.get("payload_json"), None)
    return {
        "id": row["id"],
        "iteration": int(row.get("iteration") or 1),
        "action": row["action"],
        "comment": row.get("comment"),
        "payload": payload if isinstance(payload, dict) else None,
        "created_at": row.get("created_at"),
    }


def serialize_run_detail(
    db: Any, row: Dict[str, Any]
) -> Dict[str, Any]:
    data = serialize_run_summary(row)
    steps = [serialize_step(item) for item in db.list_steps(row["id"])]
    actions = [serialize_human_action(item) for item in db.list_human_actions(row["id"])]
    latest_decompose = None
    decompose_step = db.find_latest_step(row["id"], "decompose")
    if decompose_step is not None and decompose_step.get("output_json"):
        parsed_decompose = json_loads(decompose_step.get("output_json"), None)
        latest_decompose = parsed_decompose if isinstance(parsed_decompose, dict) else None
    decompose_qa = build_decompose_qa_view(db, row["id"], decompose_step)
    latest_gate = None
    gate_step = db.find_latest_step(row["id"], "gate_eval")
    if gate_step is not None and gate_step.get("output_json"):
        parsed = json_loads(gate_step.get("output_json"), None)
        latest_gate = parsed if isinstance(parsed, dict) else None
    input_spec = json_loads(row.get("input_spec_json"), None)
    group_obj = None
    group_id = row.get("group_id")
    if group_id:
        group_row = db.get_run_group(group_id)
        if group_row is not None:
            siblings = db.list_runs_by_group(group_id)
            group_obj = {
                "id": group_row["id"],
                "title": group_row["title"],
                "source_type": group_row.get("source_type"),
                "source_key": group_row.get("source_key"),
                "runs": [
                    {
                        "id": item["id"],
                        "repo_id": item["repo_id"],
                        "status": item["status"],
                        "current_stage": item.get("current_stage"),
                        "risk_score": item.get("risk_score"),
                    }
                    for item in siblings
                ],
            }
    data.update(
        {
            "worktree_path": row.get("worktree_path"),
            "auto_merge": bool(row.get("auto_merge")),
            "pause_after_decompose": bool(row.get("pause_after_decompose")),
            "risk_threshold": row.get("risk_threshold"),
            "input_spec": input_spec if isinstance(input_spec, dict) else None,
            "steps": steps,
            "human_actions": actions,
            "latest_decompose": latest_decompose,
            "decompose_qa": decompose_qa,
            "latest_gate": latest_gate,
            "group": group_obj,
            "error_message": row.get("error_message"),
        }
    )
    return data


def serialize_run_group(db: Any, group_row: Dict[str, Any]) -> Dict[str, Any]:
    runs_rows = db.list_runs_by_group(group_row["id"])
    runs = [serialize_run_summary(item) for item in runs_rows]
    statuses = [item["status"] for item in runs]
    total = len(statuses)
    running = sum(1 for status in statuses if status in ("QUEUED", "RUNNING"))
    waiting = sum(
        1
        for status in statuses
        if status in ("WAITING_DECOMPOSE_CONFIRM", "WAITING_NEXT_STEP", "WAITING_HUMAN")
    )
    merged = sum(1 for status in statuses if status == "MERGED")
    failed = sum(1 for status in statuses if status == "FAILED")
    completed = sum(1 for status in statuses if status in ("MERGED", "AUTO_PASSED"))
    if total == 0:
        overall_status = "EMPTY"
    elif running > 0:
        overall_status = "RUNNING"
    elif waiting > 0:
        overall_status = "WAITING"
    elif merged == total:
        overall_status = "MERGED"
    elif completed == total:
        overall_status = "COMPLETED"
    elif failed == total:
        overall_status = "FAILED"
    else:
        overall_status = "PARTIAL"
    return {
        "id": group_row["id"],
        "title": group_row["title"],
        "source_type": group_row["source_type"],
        "source_key": group_row.get("source_key"),
        "description": group_row.get("description"),
        "created_at": group_row.get("created_at"),
        "updated_at": group_row.get("updated_at"),
        "runs": runs,
        "summary": {
            "total": total,
            "running": running,
            "waiting": waiting,
            "merged": merged,
            "failed": failed,
            "completed": completed,
            "overall_status": overall_status,
        },
    }


def serialize_profile(row: Dict[str, Any], include_updated_at: bool = True) -> Dict[str, Any]:
    parsed = parse_profile_row(row)
    config = mask_secrets(parsed.get("config") or {})
    data = {
        "id": parsed["id"],
        "name": parsed["name"],
        "adapter_type": parsed["adapter_type"],
        "supported_stages": parsed["supported_stages"],
        "config": config,
        "enabled": parsed["enabled"],
    }
    if include_updated_at:
        data["updated_at"] = parsed.get("updated_at")
    return data


def serialize_repo(row: Dict[str, Any], include_updated_at: bool = True) -> Dict[str, Any]:
    parsed = parse_repo_row(row)
    parsed.pop("updated_at", None)
    if include_updated_at:
        parsed["updated_at"] = row.get("updated_at")
    return parsed


def serialize_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    return mask_secrets(settings)


def serialize_requirement_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source_type": spec.get("source_type"),
        "source_key": spec.get("source_key"),
        "title": spec.get("title") or "",
        "description": spec.get("description") or "",
        "acceptance_criteria": spec.get("acceptance_criteria") or [],
        "comments": spec.get("comments") or [],
        "metadata": spec.get("metadata") or {},
    }
