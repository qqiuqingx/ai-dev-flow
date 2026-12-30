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
