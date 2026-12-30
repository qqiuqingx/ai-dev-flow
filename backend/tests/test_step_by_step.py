import json
import sqlite3
import time

from fastapi.testclient import TestClient

from app.main import create_app
from helpers import (
    all_stages,
    create_run,
    find_step,
    register_repo,
    setup_mock_profile,
    wait_for_run,
)


def _action(client, run_id, payload):
    response = client.post("/api/v1/runs/%s/actions" % run_id, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _has_stage(detail, stage, iteration=None):
    return any(
        step["stage"] == stage
        and (iteration is None or step["iteration"] == iteration)
        for step in detail["steps"]
    )


def test_step_by_step_full_flow_with_override_extra_instruction_and_reject(client, make_git_repo):
    repo = make_git_repo("step-flow-repo")
    register_repo(client, repo_id="step-flow-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    setup_mock_profile(client, "mock-cli-2", env={"MOCK_ALWAYS_PASS": "1"})

    # 不显式传 execution_mode：继承全局默认 step_by_step
    run = create_run(
        client, "step-flow-repo", all_stages("mock-cli"), execution_mode=None
    )
    run_id = run["id"]
    assert run["execution_mode"] == "step_by_step"
    assert run["next_stage"] is None

    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["execution_mode"] == "step_by_step"
    assert detail["current_stage"] == "fetch_input"
    assert detail["next_stage"] == "decompose"
    assert _has_stage(detail, "fetch_input", iteration=1)
    assert not _has_stage(detail, "decompose")
    assert detail["worktree_path"]

    # 非法 override_agent：Profile 不支持目标阶段
    setup_mock_profile(
        client, "review-only", supported_stages=["review"], env={"MOCK_ALWAYS_PASS": "1"}
    )
    bad_override = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "proceed_next",
            "override_agent": "review-only",
        },
    )
    assert bad_override.status_code == 400
    assert bad_override.json()["details"]["field"] == "override_agent"

    missing_override = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={"action": "proceed_next", "override_agent": "ghost-profile"},
    )
    assert missing_override.status_code == 404

    # 推进到 decompose，同时切换 Agent 并注入补充指令
    proceed = _action(
        client,
        run_id,
        {
            "action": "proceed_next",
            "override_agent": "mock-cli-2",
            "extra_instruction": "请重点关注 channelId 空值处理",
        },
    )
    assert proceed["status"] == "RUNNING"
    assert proceed["current_stage"] == "decompose"
    assert proceed["next_stage"] == "decompose"
    assert proceed["override_agent"] == "mock-cli-2"

    detail = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    assert detail["current_stage"] == "decompose"
    assert detail["next_stage"] == "implement"
    decompose_step = find_step(detail, "decompose", iteration=1, status="SUCCEEDED")
    assert decompose_step["agent_profile_id"] == "mock-cli-2"
    logs = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run_id, decompose_step["id"])
    ).json()["data"]
    assert any("extra_instruction received" in line["text"] for line in logs["lines"])

    # 非 Agent 阶段不允许切换 Agent
    _action(client, run_id, {"action": "approve_decompose"})
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "implement"
    assert detail["next_stage"] == "verify_diff"
    assert find_step(detail, "implement", iteration=1, status="SUCCEEDED")
    assert not _has_stage(detail, "verify_diff")
    non_agent_override = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={"action": "proceed_next", "override_agent": "mock-cli"},
    )
    assert non_agent_override.status_code == 400
    assert non_agent_override.json()["details"]["field"] == "override_agent"

    # 推进到 verify_diff（非 Agent 阶段）
    _action(client, run_id, {"action": "proceed_next"})
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "verify_diff"
    assert detail["next_stage"] == "review"
    assert find_step(detail, "verify_diff", iteration=1, status="SUCCEEDED")
    assert not _has_stage(detail, "review")

    # 推进到 review；注意前台状态是 WAITING_DECOMPOSE_CONFIRM 之外的状态，审批后暂停
    _action(
        client,
        run_id,
        {"action": "proceed_next", "extra_instruction": "重点检查异常分支"},
    )
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "review"
    assert detail["next_stage"] == "gate_eval"
    review_step = find_step(detail, "review", iteration=1, status="SUCCEEDED")
    logs = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run_id, review_step["id"])
    ).json()["data"]
    assert any("extra_instruction received" in line["text"] for line in logs["lines"])
    assert not _has_stage(detail, "gate_eval")

    # 推进到最后一步 gate_eval，进入原有门禁终态
    _action(client, run_id, {"action": "proceed_next"})
    detail = wait_for_run(client, run_id, "AUTO_PASSED")
    assert detail["current_stage"] == "gate_eval"
    assert detail["next_stage"] is None
    assert find_step(detail, "gate_eval", iteration=1, status="SUCCEEDED")
    actions = [item["action"] for item in detail["human_actions"]]
    assert actions.count("proceed_next") == 4
    assert "approve_decompose" in actions

    # WAITING_NEXT_STEP 下允许 reject 直接关闭
    run2 = create_run(
        client, "step-flow-repo", all_stages("mock-cli"), execution_mode="step_by_step"
    )
    wait_for_run(client, run2["id"], "WAITING_NEXT_STEP")
    rejected = _action(
        client, run2["id"], {"action": "reject", "comment": "需求变更，关闭任务"}
    )
    assert rejected["status"] == "REJECTED"
    assert wait_for_run(client, run2["id"], "REJECTED")["finished_at"] is not None


def test_step_by_step_retry_and_request_changes_keep_pausing(client, make_git_repo):
    repo = make_git_repo("step-retry-repo")
    register_repo(client, repo_id="step-retry-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli")
    run = create_run(
        client, "step-retry-repo", all_stages("mock-cli"), execution_mode="step_by_step"
    )
    run_id = run["id"]

    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "fetch_input"
    fetch_step = find_step(detail, "fetch_input", iteration=1, status="SUCCEEDED")

    # 单步重跑 fetch_input 完成后仍停留在 WAITING_NEXT_STEP
    retry = client.post(
        "/api/v1/runs/%s/steps/%s/retry" % (run_id, fetch_step["id"]), json={}
    )
    assert retry.status_code == 200, retry.text
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "fetch_input"
    assert detail["next_stage"] == "decompose"
    assert find_step(detail, "fetch_input", iteration=1, status="SUCCEEDED", attempt=2)
    assert not _has_stage(detail, "decompose")

    _action(client, run_id, {"action": "proceed_next"})
    wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    _action(client, run_id, {"action": "approve_decompose"})
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "implement"
    implement_step = find_step(detail, "implement", iteration=1, status="SUCCEEDED")

    # 单步重跑 implement 后同样暂停，不自动连跑 verify_diff
    retry_impl = client.post(
        "/api/v1/runs/%s/steps/%s/retry" % (run_id, implement_step["id"]), json={}
    )
    assert retry_impl.status_code == 200, retry_impl.text
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["current_stage"] == "implement"
    assert detail["next_stage"] == "verify_diff"
    assert find_step(detail, "implement", iteration=1, status="SUCCEEDED", attempt=2)
    assert not _has_stage(detail, "verify_diff")

    # 推进到 review 后进入门禁（默认 risk=30 转 WAITING_HUMAN）
    _action(client, run_id, {"action": "proceed_next"})
    wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    _action(client, run_id, {"action": "proceed_next"})
    wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    _action(client, run_id, {"action": "proceed_next"})
    detail = wait_for_run(client, run_id, "WAITING_HUMAN")
    assert detail["current_stage"] == "gate_eval"

    # 打回重做进入第 2 轮，完成后仍在 implement 处暂停
    changes = _action(
        client,
        run_id,
        {
            "action": "request_changes",
            "comment": "修复 Q1：补充空值校验",
            "override_implement_agent": "mock-cli",
        },
    )
    assert changes["iteration"] == 2
    assert changes["status"] == "RUNNING"
    detail = wait_for_run(client, run_id, "WAITING_NEXT_STEP")
    assert detail["iteration"] == 2
    assert detail["current_stage"] == "implement"
    assert detail["next_stage"] == "verify_diff"
    assert find_step(detail, "implement", iteration=2, status="SUCCEEDED")
    assert not _has_stage(detail, "verify_diff", iteration=2)
    assert not _has_stage(detail, "review", iteration=2)


def test_run_remaining_auto_from_proceed_next_and_approve_decompose(client, make_git_repo):
    repo = make_git_repo("step-auto-repo")
    register_repo(client, repo_id="step-auto-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})

    # proceed_next 携带 run_remaining_auto
    run = create_run(
        client, "step-auto-repo", all_stages("mock-cli"), execution_mode="step_by_step"
    )
    wait_for_run(client, run["id"], "WAITING_NEXT_STEP")
    proceed = _action(
        client, run["id"], {"action": "proceed_next", "run_remaining_auto": True}
    )
    assert proceed["run_remaining_auto"] is True
    assert proceed["current_stage"] == "decompose"
    detail = wait_for_run(client, run["id"], "AUTO_PASSED")
    assert detail["execution_mode"] == "auto"
    assert detail["pause_after_decompose"] is False

    # approve_decompose 携带 run_remaining_auto
    run2 = create_run(
        client, "step-auto-repo", all_stages("mock-cli"), execution_mode="step_by_step"
    )
    wait_for_run(client, run2["id"], "WAITING_NEXT_STEP")
    _action(client, run2["id"], {"action": "proceed_next"})
    detail2 = wait_for_run(client, run2["id"], "WAITING_DECOMPOSE_CONFIRM")
    assert detail2["next_stage"] == "implement"
    approve = _action(
        client, run2["id"], {"action": "approve_decompose", "run_remaining_auto": True}
    )
    assert approve["run_remaining_auto"] is True
    detail2 = wait_for_run(client, run2["id"], "AUTO_PASSED")
    assert detail2["execution_mode"] == "auto"
    assert detail2["pause_after_decompose"] is False


def test_pause_after_decompose_mode_and_execution_mode_settings(client, make_git_repo):
    repo = make_git_repo("mode-repo")
    register_repo(client, repo_id="mode-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})

    settings = client.get("/api/v1/settings").json()["data"]
    assert settings["workflow"]["default_execution_mode"] == "step_by_step"

    bad_mode = client.put(
        "/api/v1/settings",
        json={"workflow": {"default_execution_mode": "chaos"}},
    )
    assert bad_mode.status_code == 400
    assert bad_mode.json()["details"]["field"] == "workflow.default_execution_mode"

    # 显式 execution_mode=pause_after_decompose：跑 fetch_input + decompose 后暂停
    run = create_run(
        client,
        "mode-repo",
        all_stages("mock-cli"),
        execution_mode="pause_after_decompose",
    )
    detail = wait_for_run(client, run["id"], "WAITING_DECOMPOSE_CONFIRM")
    assert detail["execution_mode"] == "pause_after_decompose"
    assert detail["next_stage"] == "implement"
    _action(client, run["id"], {"action": "approve_decompose"})
    detail = wait_for_run(client, run["id"], "AUTO_PASSED")

    # 兼容旧字段 pause_after_decompose=true（未显式传 execution_mode）
    legacy = create_run(
        client,
        "mode-repo",
        all_stages("mock-cli"),
        execution_mode=None,
        pause_after_decompose=True,
    )
    assert legacy["execution_mode"] == "pause_after_decompose"

    # 修改全局默认执行模式为 auto，新任务默认全程自动
    updated = client.put(
        "/api/v1/settings",
        json={"workflow": {"default_execution_mode": "auto"}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["workflow"]["default_execution_mode"] == "auto"
    auto_run = create_run(
        client, "mode-repo", all_stages("mock-cli"), execution_mode=None
    )
    assert auto_run["execution_mode"] == "auto"
    detail_auto = wait_for_run(client, auto_run["id"], "AUTO_PASSED")
    assert _has_stage(detail_auto, "gate_eval")

    # 非法 execution_mode 请求校验
    bad_request = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "t",
            "description": "d",
            "repo_id": "mode-repo",
            "stage_agents": all_stages("mock-cli"),
            "execution_mode": "invalid",
        },
    )
    assert bad_request.status_code == 400
    assert bad_request.json()["details"]["field"] == "execution_mode"


def test_legacy_sqlite_migration_and_recover_keeps_waiting_next_step(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "app.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE runs (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,
                source_key TEXT,
                title TEXT NOT NULL,
                repo_id TEXT NOT NULL,
                base_branch TEXT NOT NULL,
                feature_branch TEXT,
                worktree_path TEXT,
                status TEXT NOT NULL,
                current_stage TEXT,
                iteration INTEGER NOT NULL DEFAULT 1,
                risk_score INTEGER,
                auto_merge INTEGER NOT NULL DEFAULT 0,
                pause_after_decompose INTEGER NOT NULL DEFAULT 0,
                stage_agents_json TEXT NOT NULL,
                input_spec_json TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO runs
                (id, source_type, source_key, title, repo_id, base_branch, status,
                 current_stage, iteration, auto_merge, pause_after_decompose,
                 stage_agents_json, created_at, updated_at)
            VALUES ('run_legacy_001', 'manual', NULL, 'legacy run', 'demo', 'main',
                    'WAITING_NEXT_STEP', 'fetch_input', 1, 0, 0, '{}',
                    '2026-12-29T00:00:00.000+08:00', '2026-12-29T00:00:00.000+08:00')
            """
        )
        conn.commit()
    finally:
        conn.close()

    app = create_app(data_dir)
    assert app is not None
    conn = sqlite3.connect(str(db_path))
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()]
        assert "execution_mode" in columns
        row = conn.execute(
            "SELECT execution_mode, status FROM runs WHERE id = 'run_legacy_001'"
        ).fetchone()
        assert row == ("auto", "WAITING_NEXT_STEP")
    finally:
        conn.close()

    # recover_interrupted 不修改 WAITING_NEXT_STEP / WAITING_DECOMPOSE_CONFIRM
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.headers.update({"X-API-Token": app.state.api_token})
        detail = client.get("/api/v1/runs/run_legacy_001").json()["data"]
        assert detail["status"] == "WAITING_NEXT_STEP"
        assert detail["execution_mode"] == "auto"
        assert detail["next_stage"] == "decompose"
        settings = client.get("/api/v1/settings").json()["data"]
        assert settings["workflow"]["default_execution_mode"] == "step_by_step"
