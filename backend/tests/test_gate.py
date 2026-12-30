from app.engine.gate import evaluate_gate


def _inputs(**overrides):
    review = {
        "summary": "ok",
        "risk_score": 10,
        "requirement_coverage": "complete",
        "questions": [],
        "test_gaps": [],
        "recommendation": "approve_or_human",
    }
    verify = {"exit_code": 0, "commands": [], "duration_ms": 1}
    diff = {
        "summary": {
            "files_changed": 2,
            "insertions": 10,
            "deletions": 5,
            "changed_lines": 15,
            "sensitive_hits": [],
        },
        "files": [
            {"path": "src/a.py", "is_sensitive": False},
            {"path": "src/b.py", "is_sensitive": False},
        ],
    }
    review.update(overrides.get("review", {}))
    verify.update(overrides.get("verify", {}))
    if "diff_summary" in overrides:
        diff["summary"].update(overrides["diff_summary"])
    if "files" in overrides:
        diff["files"] = overrides["files"]
    settings = overrides.get("settings", {})
    threshold = overrides.get("risk_threshold")
    return evaluate_gate(review, verify, diff, settings, threshold)


def test_gate_passes_when_all_rules_ok():
    decision = _inputs()
    assert decision["passed"] is True
    assert decision["decision"] == "AUTO_PASSED"
    assert decision["hits"] == []
    assert all(not item["triggered"] for item in decision["hard_gates"])


def test_hard_gates_each_trigger():
    assert "verify_exit_code" in {
        h["key"] for h in _inputs(verify={"exit_code": 2})["hits"]
    }
    assert "no_changes" in {
        h["key"]
        for h in _inputs(diff_summary={"files_changed": 0, "changed_lines": 0}, files=[])["hits"]
    }
    assert "max_changed_files" in {
        h["key"] for h in _inputs(diff_summary={"files_changed": 16})["hits"]
    }
    assert "max_changed_lines" in {
        h["key"] for h in _inputs(diff_summary={"changed_lines": 501})["hits"]
    }
    assert "sensitive_paths" in {
        h["key"]
        for h in _inputs(
            diff_summary={"sensitive_hits": ["pom.xml"]},
            files=[{"path": "pom.xml", "is_sensitive": True}],
        )["hits"]
    }
    high_question = {
        "review": {
            "questions": [
                {
                    "id": "Q1",
                    "severity": "high",
                    "title": "t",
                    "detail": "d",
                    "suggestion": "s",
                }
            ]
        }
    }
    decision = _inputs(**high_question)
    assert decision["passed"] is False
    assert decision["decision"] == "WAITING_HUMAN"
    assert "blocking_questions" in {h["key"] for h in decision["hits"]}

    blocker = _inputs(
        review={"questions": [{"id": "Q1", "severity": "blocker", "title": "t"}]}
    )
    assert "blocking_questions" in {h["key"] for h in blocker["hits"]}


def test_soft_rules_and_threshold_override():
    risky = _inputs(review={"risk_score": 26})
    assert risky["passed"] is False
    assert "risk_score" in {h["key"] for h in risky["hits"]}

    allowed = _inputs(review={"risk_score": 26}, risk_threshold=30)
    assert allowed["passed"] is True
    assert allowed["risk_threshold"] == 30

    many_questions = _inputs(
        review={
            "questions": [
                {"id": "Q%d" % i, "severity": "medium", "title": "q"}
                for i in range(1, 5)
            ]
        }
    )
    assert "question_count" in {h["key"] for h in many_questions["hits"]}
    assert many_questions["passed"] is False

    # 自定义门禁阈值
    custom = _inputs(settings={"max_questions": 5, "max_changed_files": 1})
    hit_keys = {h["key"] for h in custom["hits"]}
    assert "max_changed_files" in hit_keys
    assert "question_count" not in hit_keys


def test_severity_and_soft_settings():
    medium_only = _inputs(
        review={"questions": [{"id": "Q1", "severity": "medium", "title": "t"}]},
        settings={"block_severities": ["medium"]},
    )
    assert "blocking_questions" in {h["key"] for h in medium_only["hits"]}


# ---------------------------------------------------------------------------
# Fail-closed regression tests
# ---------------------------------------------------------------------------
import pytest
from pydantic import ValidationError

from app.db.models import Question, ReviewReport


def _valid_review():
    return {
        "summary": "ok",
        "risk_score": 10,
        "requirement_coverage": "complete",
        "questions": [],
        "test_gaps": [],
        "recommendation": "approve_or_human",
        "checklist_results": [],
    }


def _gate(review, verify=None, diff=None, settings=None, auto_merge=False):
    if verify is None:
        verify = {"exit_code": 0, "commands": [{"exit_code": 0}], "skipped": False}
    if diff is None:
        diff = {
            "summary": {
                "files_changed": 1,
                "insertions": 5,
                "deletions": 1,
                "changed_lines": 6,
                "sensitive_hits": [],
            },
            "files": [{"path": "src/a.py", "is_sensitive": False}],
        }
    return evaluate_gate(review, verify, diff, settings or {}, auto_merge=auto_merge)


def test_review_report_schema_rejects_empty_error_and_invalid_payloads():
    invalid_payloads = [
        {},
        {"error": "rate limited"},
        {"summary": "ok"},
        {
            "summary": "ok",
            "risk_score": 10,
            "requirement_coverage": "complete",
            "recommendation": "approve_or_human",
        } | {"summary": ""},
        {
            "summary": "ok",
            "risk_score": 101,
            "requirement_coverage": "complete",
            "recommendation": "approve_or_human",
        },
        {
            "summary": "ok",
            "risk_score": 10,
            "requirement_coverage": "unknown",
            "recommendation": "approve_or_human",
        },
        {
            "summary": "ok",
            "risk_score": 10,
            "requirement_coverage": "complete",
            "recommendation": "ship_it",
        },
        {
            "summary": "ok",
            "risk_score": "not-a-number",
            "requirement_coverage": "complete",
            "recommendation": "approve_or_human",
        },
    ]
    for payload in invalid_payloads:
        with pytest.raises(ValidationError):
            ReviewReport.model_validate(payload)

    parsed = ReviewReport.model_validate(_valid_review())
    assert parsed.risk_score == 10
    assert parsed.requirement_coverage == "complete"
    assert parsed.recommendation == "approve_or_human"


def test_question_unknown_severity_fails_closed_to_blocker():
    for value in ("critical", "severe", "", None, "unknown-level", "CRITICAL"):
        assert Question.model_validate({"severity": value}).severity == "blocker"
    for known in ("high", "medium", "low", "info"):
        assert Question.model_validate({"severity": known}).severity == known


def test_gate_fail_closed_on_empty_or_error_review_payloads():
    for review in ({}, {"error": "rate limited"}, {"summary": "ok"}):
        decision = _gate(review)
        assert decision["passed"] is False
        assert decision["decision"] == "WAITING_HUMAN"
        keys = {h["key"] for h in decision["hits"]}
        assert "review_schema_invalid" in keys


def test_gate_fail_closed_when_key_review_fields_missing():
    for missing in ("risk_score", "requirement_coverage", "recommendation"):
        review = _valid_review()
        review.pop(missing)
        decision = _gate(review)
        assert decision["passed"] is False
        assert decision["decision"] == "WAITING_HUMAN"
        keys = {h["key"] for h in decision["hits"]}
        assert "review_schema_invalid" in keys


def test_gate_blocks_non_complete_requirement_coverage():
    for coverage in ("partial", "none", "unknown", None):
        review = _valid_review()
        review["requirement_coverage"] = coverage
        decision = _gate(review)
        assert decision["passed"] is False
        assert decision["decision"] == "WAITING_HUMAN"
        assert "requirement_coverage" in {h["key"] for h in decision["hits"]}


def test_gate_blocks_non_approve_recommendation():
    for recommendation in ("human_review", "reject", "weird", None):
        review = _valid_review()
        review["recommendation"] = recommendation
        decision = _gate(review)
        assert decision["passed"] is False
        assert decision["decision"] == "WAITING_HUMAN"
        assert "recommendation" in {h["key"] for h in decision["hits"]}


def test_gate_blocks_checklist_fail_items():
    review = _valid_review()
    review["checklist_results"] = [
        {"item": "核对项 A", "status": "pass", "note": "ok"},
        {"item": "核对项 B", "status": "FAIL", "note": "未通过"},
    ]
    decision = _gate(review)
    assert decision["passed"] is False
    assert decision["decision"] == "WAITING_HUMAN"
    assert "checklist_failed" in {h["key"] for h in decision["hits"]}

    ok_review = _valid_review()
    ok_review["checklist_results"] = [
        {"item": "核对项 A", "status": "pass"},
        {"item": "核对项 B", "status": "warn"},
    ]
    ok_decision = _gate(ok_review)
    assert ok_decision["passed"] is True


def test_gate_blocks_unknown_severity_question_fail_closed():
    review = _valid_review()
    review["questions"] = [{"id": "Q1", "severity": "critical", "title": "t"}]
    decision = _gate(review)
    assert decision["passed"] is False
    assert "blocking_questions" in {h["key"] for h in decision["hits"]}

    # 经 ReviewReport 归一化后仍为 blocker
    normalized = ReviewReport.model_validate(review).model_dump()
    assert normalized["questions"][0]["severity"] == "blocker"
    decision2 = _gate(normalized)
    assert decision2["passed"] is False
    assert "blocking_questions" in {h["key"] for h in decision2["hits"]}


def test_gate_blocks_when_verify_skipped():
    verify = {"exit_code": 0, "commands": [], "skipped": True}
    for auto_merge in (False, True):
        decision = _gate(_valid_review(), verify=verify, auto_merge=auto_merge)
        assert decision["passed"] is False
        assert decision["decision"] == "WAITING_HUMAN"
        hit = next(h for h in decision["hits"] if h["key"] == "verify_skipped")
        assert "未配置验证命令" in hit["message"]
