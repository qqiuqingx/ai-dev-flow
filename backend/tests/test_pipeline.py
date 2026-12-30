import json
import subprocess

import pytest
import time
from pathlib import Path

from helpers import (
    all_stages,
    create_run,
    find_step,
    register_repo,
    setup_mock_profile,
    wait_for_run,
    wait_until,
)


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_full_pipeline_pause_approve_gate_request_changes_merge(
    client, make_git_repo
):
    repo = make_git_repo("pipe-repo")
    register_repo(client, repo_id="pipe-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli")

    run = create_run(
        client,
        "pipe-repo",
        all_stages(),
        title="订单查询接口新增渠道过滤参数",
        description="支持按 channelId 过滤，并保持旧版兼容",
        source_key="PROJ-1234",
        pause_after_decompose=True,
        auto_merge=False,
    )
    run_id = run["id"]
    assert run["status"] == "QUEUED"
    assert run["current_stage"] == "fetch_input"

    detail = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    assert detail["current_stage"] == "decompose"
    assert detail["iteration"] == 1
    assert detail["feature_branch"].startswith("ai/PROJ-1234-")
    worktree = Path(detail["worktree_path"])
    assert worktree.exists()
    assert detail["input_spec"]["source_type"] == "manual"
    assert detail["input_spec"]["title"] == "订单查询接口新增渠道过滤参数"
    find_step(detail, "fetch_input", status="SUCCEEDED")
    find_step(detail, "decompose", status="SUCCEEDED")

    decompose_artifact = client.get(
        "/api/v1/runs/%s/artifacts/decompose" % run_id
    ).json()["data"]
    assert decompose_artifact["iteration"] == 1
    content = decompose_artifact["content"]
    assert content["subtasks"][0]["title"] == "Implement feature change"
    assert "src/feature.py" in content["affected_files"]

    # 人工修订拆解后放行
    edited = dict(content)
    edited["summary"] = "人工修订后的拆解"
    approve = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "approve_decompose",
            "comment": "拆解确认",
            "edited_decompose": edited,
        },
    )
    assert approve.status_code == 200, approve.text
    assert approve.json()["code"] == "OK"
    assert approve.json()["data"]["status"] == "RUNNING"
    assert approve.json()["data"]["current_stage"] == "implement"
    assert approve.json()["data"]["iteration"] == 1

    detail = wait_for_run(client, run_id, "WAITING_HUMAN")
    assert detail["iteration"] == 1
    assert detail["current_stage"] == "gate_eval"
    assert detail["risk_score"] == 30
    gate = detail["latest_gate"]
    assert gate["passed"] is False
    assert gate["decision"] == "WAITING_HUMAN"
    hit_keys = {hit["key"] for hit in gate["hits"]}
    assert "blocking_questions" in hit_keys
    assert "risk_score" in hit_keys

    # 拆解编辑结果已生效
    updated_decompose = client.get(
        "/api/v1/runs/%s/artifacts/decompose" % run_id
    ).json()["data"]["content"]
    assert updated_decompose["summary"] == "人工修订后的拆解"

    review_artifact = client.get(
        "/api/v1/runs/%s/artifacts/review" % run_id
    ).json()["data"]
    review_content = review_artifact["content"]
    assert review_content["risk_score"] == 30
    assert review_content["questions"][0]["severity"] == "high"
    assert review_content["questions"][0]["id"] == "Q1"

    verify_artifact = client.get(
        "/api/v1/runs/%s/artifacts/verify" % run_id
    ).json()["data"]["content"]
    assert verify_artifact["exit_code"] == 0
    assert verify_artifact["commands"][0]["exit_code"] == 0
    assert verify_artifact["diff_summary"]["files_changed"] >= 1

    diff = client.get("/api/v1/runs/%s/diff" % run_id).json()["data"]
    assert diff["base_branch"] == "main"
    assert diff["feature_branch"].startswith("ai/PROJ-1234-")
    assert diff["summary"]["files_changed"] >= 1
    assert diff["summary"]["sensitive_hits"] == []
    assert len(diff["commits"]) >= 1
    feature_file = next(
        item for item in diff["files"] if item["path"] == "src/feature.py"
    )
    assert feature_file["is_sensitive"] is False
    assert "impl-iter-1" in feature_file["patch"]

    filtered_diff = client.get(
        "/api/v1/runs/%s/diff" % run_id,
        params={"file": "src/feature.py"},
    ).json()["data"]
    assert len(filtered_diff["files"]) == 1
    assert filtered_diff["files"][0]["path"] == "src/feature.py"

    implement_step_i1 = find_step(detail, "implement", iteration=1, status="SUCCEEDED")
    assert implement_step_i1["metrics"]["exit_code"] == 0

    # 打回修改：迭代轮次递增
    changes = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "request_changes",
            "comment": "请修复 Q1：使用 isNotBlank 判断 channelId，并补一条单测",
            "override_implement_agent": "mock-cli",
        },
    )
    assert changes.status_code == 200, changes.text
    changes_data = changes.json()["data"]
    assert changes_data["status"] == "RUNNING"
    assert changes_data["iteration"] == 2
    assert changes_data["current_stage"] == "implement"

    detail = wait_for_run(client, run_id, "AUTO_PASSED")
    assert detail["iteration"] == 2
    assert detail["risk_score"] == 5
    gate2 = detail["latest_gate"]
    assert gate2["passed"] is True
    assert gate2["decision"] == "AUTO_PASSED"
    assert gate2["hits"] == []
    find_step(detail, "implement", iteration=2, status="SUCCEEDED")
    find_step(detail, "verify_diff", iteration=2, status="SUCCEEDED")
    find_step(detail, "review", iteration=2, status="SUCCEEDED")
    find_step(detail, "gate_eval", iteration=2, status="SUCCEEDED")

    actions = detail["human_actions"]
    assert [a["action"] for a in actions] == ["approve_decompose", "request_changes"]
    assert actions[1]["iteration"] == 2
    assert "isNotBlank" in actions[1]["comment"]

    # 人工批准合并（no_ff）
    merge = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "approve_merge",
            "comment": "同意合并",
            "merge_strategy": "no_ff",
        },
    )
    assert merge.status_code == 200, merge.text
    merge_data = merge.json()["data"]
    assert merge_data["status"] == "MERGED"
    assert merge_data["merge"]["commit_hash"]

    detail = wait_for_run(client, run_id, "MERGED")
    assert detail["finished_at"] is not None
    assert "impl-iter-2" in (repo / "src" / "feature.py").read_text(encoding="utf-8")
    assert "FIXED = True" in (repo / "src" / "feature.py").read_text(encoding="utf-8")
    last_subject = _git(repo, "log", "-1", "--format=%s")
    assert "Merge branch" in last_subject
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert len(parents) == 3  # no_ff 生成真实合并提交（两个父节点）

    # 终态后再执行动作应返回 409
    late = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={"action": "reject", "comment": "too late"},
    )
    assert late.status_code == 409
    assert late.json()["code"] == "CONFLICT"


def test_auto_merge_pipeline_merges_automatically(client, make_git_repo):
    repo = make_git_repo("auto-repo")
    register_repo(client, repo_id="auto-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})

    run = create_run(client, "auto-repo", all_stages(), auto_merge=True)
    detail = wait_for_run(client, run["id"], "MERGED")
    assert detail["latest_gate"]["passed"] is True
    assert detail["latest_gate"]["merge"]["strategy"] == "no_ff"
    assert (repo / "src" / "feature.py").read_text(encoding="utf-8").startswith(
        'VALUE = "impl-iter-1"'
    )
    assert detail["finished_at"] is not None


def test_auto_merge_conflict_returns_409_and_aborts_cleanly(client, make_git_repo):
    repo = make_git_repo("conflict-repo")
    register_repo(client, repo_id="conflict-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})

    run = create_run(
        client,
        "conflict-repo",
        all_stages(),
        pause_after_decompose=True,
        auto_merge=True,
    )
    run_id = run["id"]
    wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")

    # 在基准分支制造与后续实现同文件同行的冲突变更
    (repo / "src" / "feature.py").write_text('VALUE = "base-conflict"\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base conflict commit")

    approve = client.post(
        "/api/v1/runs/%s/actions" % run_id, json={"action": "approve_decompose"}
    )
    assert approve.status_code == 200

    detail = wait_for_run(client, run_id, "WAITING_HUMAN")
    gate = detail["latest_gate"]
    assert gate["passed"] is True
    assert "src/feature.py" in gate.get("merge_conflict_files", [])
    assert detail["status"] == "WAITING_HUMAN"

    merge = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={"action": "approve_merge", "merge_strategy": "no_ff"},
    )
    assert merge.status_code == 409
    body = merge.json()
    assert body["code"] == "CONFLICT"
    assert "src/feature.py" in body["details"]["conflict_files"]

    # 合并冲突已干净中止，主工作区无残留
    assert _git(repo, "status", "--porcelain") == ""
    merge_head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "-q", "--verify", "MERGE_HEAD"],
        capture_output=True,
        text=True,
    )
    assert merge_head.returncode != 0
    assert (repo / "src" / "feature.py").read_text(encoding="utf-8") == 'VALUE = "base-conflict"\n'


def test_squash_merge(client, make_git_repo):
    repo = make_git_repo("squash-repo")
    register_repo(client, repo_id="squash-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(
        client, "squash-repo", all_stages(), title="压缩合并测试", auto_merge=False
    )
    detail = wait_for_run(client, run["id"], "AUTO_PASSED")
    merge = client.post(
        "/api/v1/runs/%s/actions" % detail["id"],
        json={"action": "approve_merge", "merge_strategy": "squash"},
    )
    assert merge.status_code == 200, merge.text
    assert merge.json()["data"]["status"] == "MERGED"
    assert merge.json()["data"]["merge"]["strategy"] == "squash"
    assert "impl-iter-1" in (repo / "src" / "feature.py").read_text(encoding="utf-8")
    subject = _git(repo, "log", "-1", "--format=%s")
    assert subject == "feat(manual): 压缩合并测试"
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert len(parents) == 2  # squash 生成单父提交


def test_step_retry_with_agent_override_and_worktree_cleanup(client, make_git_repo):
    repo = make_git_repo("retry-repo")
    register_repo(client, repo_id="retry-repo", local_path=repo)
    setup_mock_profile(client, "good-cli")
    setup_mock_profile(client, "bad-cli", env={"MOCK_FAIL_STAGE": "implement"})

    run = create_run(
        client,
        "retry-repo",
        {"decompose": "good-cli", "implement": "bad-cli", "review": "good-cli"},
    )
    run_id = run["id"]
    detail = wait_for_run(client, run_id, "FAILED")
    assert "bad-cli" in detail["error_message"]
    failed_step = find_step(detail, "implement", status="FAILED", attempt=1)
    assert failed_step["agent_profile_id"] == "bad-cli"

    retry = client.post(
        "/api/v1/runs/%s/steps/%s/retry" % (run_id, failed_step["id"]),
        json={
            "agent_profile_id": "good-cli",
            "extra_instruction": "请补充 channelId 空值校验",
        },
    )
    assert retry.status_code == 200, retry.text
    retry_data = retry.json()["data"]
    assert retry_data["step"]["stage"] == "implement"
    assert retry_data["step"]["attempt"] == 2
    assert retry_data["step"]["agent_profile_id"] == "good-cli"
    assert retry_data["run"]["status"] == "RUNNING"

    detail = wait_for_run(client, run_id, "WAITING_HUMAN")
    retried_step = find_step(detail, "implement", status="SUCCEEDED", attempt=2)
    assert retried_step["agent_profile_id"] == "good-cli"

    logs = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run_id, retried_step["id"]),
        params={"keyword": "extra_instruction"},
    ).json()["data"]
    assert len(logs["lines"]) >= 1
    assert any("extra_instruction received" in line["text"] for line in logs["lines"])

    stderr_logs = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run_id, retried_step["id"]),
        params={"stream": "stderr"},
    ).json()["data"]
    assert stderr_logs["lines"]
    assert all(line["stream"] == "stderr" for line in stderr_logs["lines"])

    worktree = Path(detail["worktree_path"])
    assert worktree.exists()
    cleaned = client.delete("/api/v1/runs/%s/worktree" % run_id)
    assert cleaned.status_code == 200
    assert cleaned.json()["data"]["cleaned"] is True
    assert not worktree.exists()
    worktree_list = _git(repo, "worktree", "list")
    assert str(worktree) not in worktree_list
    assert client.get("/api/v1/runs/%s" % run_id).json()["data"]["worktree_path"] is None
    # 幂等清理
    again = client.delete("/api/v1/runs/%s/worktree" % run_id)
    assert again.status_code == 200
    assert again.json()["data"]["cleaned"] is True

    # 重试不存在的 step 返回 404
    missing = client.post(
        "/api/v1/runs/%s/steps/step_9999/retry" % run_id, json={}
    )
    assert missing.status_code == 404


def test_run_cancellation_and_conflict_retry(client, make_git_repo):
    repo = make_git_repo("cancel-repo")
    register_repo(client, repo_id="cancel-repo", local_path=repo)
    setup_mock_profile(client, "slow-cli", env={"MOCK_SLEEP_SEC": "30"})

    run = create_run(client, "cancel-repo", all_stages("slow-cli"))
    run_id = run["id"]

    def _implement_running():
        detail = client.get("/api/v1/runs/%s" % run_id).json()["data"]
        if detail["status"] == "RUNNING" and detail["current_stage"] == "implement":
            for step in detail["steps"]:
                if step["stage"] == "implement" and step["status"] == "RUNNING":
                    return detail
        return None

    detail = wait_until(_implement_running, timeout=15, message="implement did not start")
    running_step = find_step(detail, "implement", status="RUNNING")
    decompose_step = find_step(detail, "decompose", status="SUCCEEDED")

    # 运行中不允许并行重试
    blocked_retry = client.post(
        "/api/v1/runs/%s/steps/%s/retry" % (run_id, decompose_step["id"]), json={}
    )
    assert blocked_retry.status_code == 409
    assert blocked_retry.json()["code"] == "CONFLICT"

    cancel = client.post(
        "/api/v1/runs/%s/cancel" % run_id, json={"reason": "用户终止"}
    )
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["data"]["status"] == "CANCELLED"

    detail = client.get("/api/v1/runs/%s" % run_id).json()["data"]
    assert detail["status"] == "CANCELLED"
    cancelled_step = next(
        step for step in detail["steps"] if step["id"] == running_step["id"]
    )
    assert cancelled_step["status"] == "CANCELLED"
    assert detail["finished_at"] is not None

    logs = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run_id, running_step["id"])
    ).json()["data"]
    texts = [line["text"] for line in logs["lines"]]
    assert any("取消" in text or "cancel" in text.lower() for text in texts)

    # 再次取消已处于终态 -> 409
    again = client.post("/api/v1/runs/%s/cancel" % run_id, json={})
    assert again.status_code == 409

    # 取消后可清理 Worktree
    cleaned = client.delete("/api/v1/runs/%s/worktree" % run_id)
    assert cleaned.status_code == 200
    assert cleaned.json()["data"]["cleaned"] is True


def test_schema_guard_format_repair_retry(client, make_git_repo):
    repo = make_git_repo("repair-repo")
    register_repo(client, repo_id="repair-repo", local_path=repo)
    setup_mock_profile(
        client,
        "mock-cli",
        env={"MOCK_BAD_DECOMPOSE_ONCE": "1", "MOCK_ALWAYS_PASS": "1"},
    )
    run = create_run(client, "repair-repo", all_stages(), auto_merge=False)
    detail = wait_for_run(client, run["id"], "AUTO_PASSED")
    decompose_step = find_step(detail, "decompose", status="SUCCEEDED")
    logs = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run["id"], decompose_step["id"])
    ).json()["data"]
    assert any("格式修正重试" in line["text"] for line in logs["lines"])
    artifact = client.get(
        "/api/v1/runs/%s/artifacts/decompose" % run["id"]
    ).json()["data"]["content"]
    assert artifact["subtasks"]


def test_hard_gates_sensitive_path_verify_failure_no_changes(client, make_git_repo):
    repo = make_git_repo("gate-repo")
    register_repo(client, repo_id="gate-repo", local_path=repo)
    setup_mock_profile(
        client,
        "sensitive-cli",
        env={"MOCK_ALWAYS_PASS": "1", "MOCK_WRITE_SENSITIVE": "1"},
    )
    run = create_run(
        client, "gate-repo", all_stages("sensitive-cli"), auto_merge=True
    )
    detail = wait_for_run(client, run["id"], "WAITING_HUMAN")
    hits = {hit["key"] for hit in detail["latest_gate"]["hits"]}
    assert "sensitive_paths" in hits
    diff = client.get("/api/v1/runs/%s/diff" % run["id"]).json()["data"]
    sensitive_file = next(
        item
        for item in diff["files"]
        if item["path"] == "config/datasource-prod.properties"
    )
    assert sensitive_file["is_sensitive"] is True
    assert "config/datasource-prod.properties" in diff["summary"]["sensitive_hits"]

    # 验证命令失败
    repo2 = make_git_repo("verify-fail-repo")
    register_repo(
        client,
        repo_id="verify-fail-repo",
        local_path=repo2,
        verify_commands=["exit 3"],
    )
    setup_mock_profile(client, "pass-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run2 = create_run(client, "verify-fail-repo", all_stages("pass-cli"), auto_merge=True)
    detail2 = wait_for_run(client, run2["id"], "WAITING_HUMAN")
    hits2 = {hit["key"]: hit for hit in detail2["latest_gate"]["hits"]}
    assert "verify_exit_code" in hits2
    assert hits2["verify_exit_code"]["value"] == 3
    verify_artifact = client.get(
        "/api/v1/runs/%s/artifacts/verify" % run2["id"]
    ).json()["data"]["content"]
    assert verify_artifact["exit_code"] == 3

    # 无代码改动
    repo3 = make_git_repo("no-change-repo")
    register_repo(client, repo_id="no-change-repo", local_path=repo3)
    setup_mock_profile(
        client,
        "nochange-cli",
        env={"MOCK_ALWAYS_PASS": "1", "MOCK_NO_CHANGES": "1"},
    )
    run3 = create_run(client, "no-change-repo", all_stages("nochange-cli"), auto_merge=True)
    detail3 = wait_for_run(client, run3["id"], "WAITING_HUMAN")
    hits3 = {hit["key"] for hit in detail3["latest_gate"]["hits"]}
    assert "no_changes" in hits3


def test_risk_threshold_override_and_agent_self_commit(client, make_git_repo):
    repo = make_git_repo("risk-repo")
    register_repo(client, repo_id="risk-repo", local_path=repo)
    setup_mock_profile(
        client,
        "risky-cli",
        env={
            "MOCK_ALWAYS_PASS": "1",
            "MOCK_RISK_SCORE": "60",
            "MOCK_COMMIT": "1",
        },
    )
    blocked = create_run(client, "risk-repo", all_stages("risky-cli"), auto_merge=False)
    detail = wait_for_run(client, blocked["id"], "WAITING_HUMAN")
    assert detail["risk_score"] == 60
    assert any(hit["key"] == "risk_score" for hit in detail["latest_gate"]["hits"])

    allowed = create_run(
        client,
        "risk-repo",
        all_stages("risky-cli"),
        auto_merge=False,
        risk_threshold=80,
    )
    detail2 = wait_for_run(client, allowed["id"], "AUTO_PASSED")
    assert detail2["latest_gate"]["passed"] is True
    assert detail2["latest_gate"]["risk_threshold"] == 80
    diff = client.get("/api/v1/runs/%s/diff" % allowed["id"]).json()["data"]
    assert len(diff["commits"]) == 1
    assert diff["commits"][0]["message"] == "mock agent commit iter 1"


def test_concurrency_semaphore_and_queued_cancel(client, make_git_repo):
    repo = make_git_repo("queue-repo")
    register_repo(client, repo_id="queue-repo", local_path=repo)
    setup_mock_profile(
        client,
        "slow-cli",
        env={"MOCK_SLEEP_SEC": "1.2", "MOCK_ALWAYS_PASS": "1"},
    )

    def _stage(detail):
        return detail["status"], detail["current_stage"]

    run1 = create_run(client, "queue-repo", all_stages("slow-cli"))
    wait_until(
        lambda: (
            lambda d: d
            if d["status"] == "RUNNING" and d["current_stage"] == "implement"
            else None
        )(client.get("/api/v1/runs/%s" % run1["id"]).json()["data"]),
        timeout=10,
        message="run1 not implementing",
    )
    run2 = create_run(client, "queue-repo", all_stages("slow-cli"))
    wait_until(
        lambda: (
            lambda d: d
            if d["status"] == "RUNNING" and d["current_stage"] == "implement"
            else None
        )(client.get("/api/v1/runs/%s" % run2["id"]).json()["data"]),
        timeout=10,
        message="run2 not implementing",
    )

    run3 = create_run(client, "queue-repo", all_stages("slow-cli"))
    time.sleep(0.2)
    detail3 = client.get("/api/v1/runs/%s" % run3["id"]).json()["data"]
    assert detail3["status"] == "QUEUED"

    started = time.monotonic()
    cancel3 = client.post("/api/v1/runs/%s/cancel" % run3["id"], json={"reason": "排队取消"})
    elapsed = time.monotonic() - started
    assert cancel3.status_code == 200, cancel3.text
    assert cancel3.json()["data"]["status"] == "CANCELLED"
    assert elapsed < 2.0
    assert client.get("/api/v1/runs/%s" % run3["id"]).json()["data"]["status"] == "CANCELLED"

    # 前两个任务仍按顺序在完成（最多并发 2）
    wait_for_run(client, run1["id"], "AUTO_PASSED", timeout=15)
    wait_for_run(client, run2["id"], "AUTO_PASSED", timeout=15)


def test_default_auto_merge_setting_and_explicit_override(client, make_git_repo):
    repo_default = make_git_repo("default-auto-repo")
    register_repo(client, repo_id="default-auto-repo", local_path=repo_default)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})

    updated_settings = client.put(
        "/api/v1/settings", json={"gate": {"default_auto_merge": True}}
    )
    assert updated_settings.status_code == 200, updated_settings.text
    assert updated_settings.json()["data"]["gate"]["default_auto_merge"] is True

    # 省略 auto_merge 时继承全局 default_auto_merge=True 并自动合并
    omitted = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "继承默认自动合并",
            "description": "修改 feature 文件",
            "repo_id": "default-auto-repo",
            "stage_agents": all_stages(),
            "execution_mode": "auto",
        },
    )
    assert omitted.status_code == 201, omitted.text
    detail = wait_for_run(client, omitted.json()["data"]["id"], "MERGED")
    assert detail["auto_merge"] is True
    assert detail["latest_gate"]["merge"]["commit_hash"]
    assert "impl-iter-1" in (repo_default / "src" / "feature.py").read_text(encoding="utf-8")

    # 显式 auto_merge=false 覆盖全局默认值
    repo_override = make_git_repo("override-auto-repo")
    register_repo(client, repo_id="override-auto-repo", local_path=repo_override)
    explicit = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "显式关闭自动合并",
            "description": "修改 feature 文件",
            "repo_id": "override-auto-repo",
            "stage_agents": all_stages(),
            "auto_merge": False,
            "execution_mode": "auto",
        },
    )
    assert explicit.status_code == 201, explicit.text
    detail_override = wait_for_run(client, explicit.json()["data"]["id"], "AUTO_PASSED")
    assert detail_override["auto_merge"] is False
    assert detail_override["status"] == "AUTO_PASSED"
    assert (repo_override / "src" / "feature.py").read_text(encoding="utf-8").startswith(
        'VALUE = "base"'
    )


def test_action_validation_errors(client, make_git_repo):
    repo = make_git_repo("action-repo")
    register_repo(client, repo_id="action-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, "action-repo", all_stages(), pause_after_decompose=True)
    wait_for_run(client, run["id"], "WAITING_DECOMPOSE_CONFIRM")

    # 状态不支持的动作
    wrong_state = client.post(
        "/api/v1/runs/%s/actions" % run["id"], json={"action": "approve_merge"}
    )
    assert wrong_state.status_code == 409
    assert wrong_state.json()["code"] == "CONFLICT"

    # 非法 action
    bad_action = client.post(
        "/api/v1/runs/%s/actions" % run["id"], json={"action": "ship_it"}
    )
    assert bad_action.status_code == 400
    assert bad_action.json()["code"] == "VALIDATION_ERROR"

    # 不存在的 Run
    missing = client.post(
        "/api/v1/runs/run_20990101_999/actions",
        json={"action": "reject", "comment": "x"},
    )
    assert missing.status_code == 404

    # 批准拆解后 request_changes 缺少 comment
    assert (
        client.post(
            "/api/v1/runs/%s/actions" % run["id"], json={"action": "approve_decompose"}
        ).status_code
        == 200
    )
    wait_for_run(client, run["id"], "AUTO_PASSED")
    no_comment = client.post(
        "/api/v1/runs/%s/actions" % run["id"], json={"action": "request_changes"}
    )
    assert no_comment.status_code == 400
    assert no_comment.json()["details"]["field"] == "comment"

    bad_override = client.post(
        "/api/v1/runs/%s/actions" % run["id"],
        json={
            "action": "request_changes",
            "comment": "fix",
            "override_implement_agent": "mock-cli",
            "merge_strategy": "weird",
        },
    )
    # merge_strategy 仅在 approve_merge 时校验，request_changes 正常受理
    assert bad_override.status_code == 200
    wait_for_run(client, run["id"], "AUTO_PASSED")
    bad_strategy = client.post(
        "/api/v1/runs/%s/actions" % run["id"],
        json={"action": "approve_merge", "merge_strategy": "rebase"},
    )
    assert bad_strategy.status_code == 400
    assert bad_strategy.json()["details"]["field"] == "merge_strategy"

    reject = client.post(
        "/api/v1/runs/%s/actions" % run["id"],
        json={"action": "reject", "comment": "关闭需求"},
    )
    assert reject.status_code == 200
    assert reject.json()["data"]["status"] == "REJECTED"


def test_retry_step_on_terminal_merged_run_returns_409(client, make_git_repo):
    repo = make_git_repo("terminal-retry-repo")
    register_repo(client, repo_id="terminal-retry-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, "terminal-retry-repo", all_stages(), auto_merge=True)
    detail = wait_for_run(client, run["id"], "MERGED")
    step = find_step(detail, "decompose", status="SUCCEEDED")
    retry = client.post(
        "/api/v1/runs/%s/steps/%s/retry" % (run["id"], step["id"]), json={}
    )
    assert retry.status_code == 409
    assert retry.json()["code"] == "CONFLICT"
    after = client.get("/api/v1/runs/%s" % run["id"]).json()["data"]
    assert after["status"] == "MERGED"


@pytest.mark.parametrize(
    "env_flag", ["MOCK_REVIEW_MODIFY_FILE", "MOCK_REVIEW_COMMIT"]
)
def test_review_stage_tampering_fails(client, make_git_repo, env_flag):
    repo_id = "tamper-" + env_flag.lower().replace("_", "-")
    repo = make_git_repo(repo_id)
    register_repo(client, repo_id=repo_id, local_path=repo)
    setup_mock_profile(
        client,
        "mock-cli",
        env={"MOCK_ALWAYS_PASS": "1", env_flag: "1"},
    )
    run = create_run(client, repo_id, all_stages(), auto_merge=False)
    detail = wait_for_run(client, run["id"], "FAILED")
    assert "审查阶段修改了仓库代码或提交记录" in detail["error_message"]
    review_step = find_step(detail, "review", status="FAILED")
    assert "审查阶段修改了仓库代码或提交记录" in review_step["error_message"]


def test_merge_locks_verified_commit_and_ignores_unreviewed_commit(
    client, make_git_repo
):
    repo = make_git_repo("locked-sha-repo")
    register_repo(client, repo_id="locked-sha-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, "locked-sha-repo", all_stages(), auto_merge=False)
    detail = wait_for_run(client, run["id"], "AUTO_PASSED")
    verify_content = client.get(
        "/api/v1/runs/%s/artifacts/verify" % run["id"]
    ).json()["data"]["content"]
    verified_sha = verify_content["head_commit"]
    assert verified_sha

    worktree = Path(detail["worktree_path"])
    (worktree / "unverified_extra.txt").write_text(
        "not reviewed\n", encoding="utf-8"
    )
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-m", "unverified extra commit")
    assert _git(worktree, "rev-parse", "HEAD") != verified_sha

    merge = client.post(
        "/api/v1/runs/%s/actions" % run["id"],
        json={"action": "approve_merge", "merge_strategy": "no_ff"},
    )
    assert merge.status_code == 200, merge.text
    merge_data = merge.json()["data"]["merge"]
    assert merge_data["merged_source_commit"] == verified_sha
    assert "impl-iter-1" in (repo / "src" / "feature.py").read_text(encoding="utf-8")
    assert not (repo / "unverified_extra.txt").exists()
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert verified_sha in parents


def test_approve_merge_refuses_without_verified_head_commit(
    client, make_git_repo, data_dir
):
    import sqlite3

    repo = make_git_repo("missing-head-repo")
    register_repo(client, repo_id="missing-head-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, "missing-head-repo", all_stages(), auto_merge=False)
    wait_for_run(client, run["id"], "AUTO_PASSED")

    conn = sqlite3.connect(str(data_dir / "app.db"))
    try:
        row = conn.execute(
            "SELECT id, output_json FROM run_steps WHERE run_id = ? AND stage = 'verify_diff' ORDER BY rowid DESC LIMIT 1",
            (run["id"],),
        ).fetchone()
        assert row is not None
        output = json.loads(row[1])
        output.pop("head_commit", None)
        if isinstance(output.get("diff"), dict):
            output["diff"].pop("head_commit", None)
        conn.execute(
            "UPDATE run_steps SET output_json = ? WHERE id = ?",
            (json.dumps(output), row[0]),
        )
        conn.commit()
    finally:
        conn.close()

    merge = client.post(
        "/api/v1/runs/%s/actions" % run["id"],
        json={"action": "approve_merge", "merge_strategy": "no_ff"},
    )
    assert merge.status_code == 409
    assert merge.json()["code"] == "CONFLICT"
    assert 'VALUE = "base"' in (repo / "src" / "feature.py").read_text(encoding="utf-8")


def test_verify_skipped_blocks_auto_merge_and_requires_human(
    client, make_git_repo
):
    repo = make_git_repo("verify-skipped-repo")
    register_repo(
        client,
        repo_id="verify-skipped-repo",
        local_path=repo,
        verify_commands=[],
    )
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, "verify-skipped-repo", all_stages(), auto_merge=True)
    detail = wait_for_run(client, run["id"], "WAITING_HUMAN")
    gate = detail["latest_gate"]
    assert gate["passed"] is False
    assert gate["decision"] == "WAITING_HUMAN"
    hit = next(h for h in gate["hits"] if h["key"] == "verify_skipped")
    assert "未配置验证命令" in hit["message"]
    verify_content = client.get(
        "/api/v1/runs/%s/artifacts/verify" % run["id"]
    ).json()["data"]["content"]
    assert verify_content["skipped"] is True
    assert 'VALUE = "base"' in (repo / "src" / "feature.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("stage", ["verify_diff", "review"])
def test_approve_merge_refuses_when_latest_step_not_succeeded(
    client, make_git_repo, data_dir, stage
):
    import sqlite3

    repo_id = "failed-step-" + stage.replace("_", "-")
    repo = make_git_repo(repo_id)
    register_repo(client, repo_id=repo_id, local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, repo_id, all_stages(), auto_merge=False)
    wait_for_run(client, run["id"], "AUTO_PASSED")

    conn = sqlite3.connect(str(data_dir / "app.db"))
    try:
        cursor = conn.execute(
            "UPDATE run_steps SET status = 'FAILED' WHERE id = ("
            "SELECT id FROM run_steps WHERE run_id = ? AND stage = ? "
            "ORDER BY rowid DESC LIMIT 1)",
            (run["id"], stage),
        )
        assert cursor.rowcount == 1
        conn.commit()
    finally:
        conn.close()

    merge = client.post(
        "/api/v1/runs/%s/actions" % run["id"],
        json={"action": "approve_merge", "merge_strategy": "no_ff"},
    )
    assert merge.status_code == 409
    assert merge.json()["code"] == "CONFLICT"
    assert 'VALUE = "base"' in (repo / "src" / "feature.py").read_text(encoding="utf-8")
