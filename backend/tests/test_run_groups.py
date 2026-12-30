import sqlite3

from fastapi.testclient import TestClient

from app.main import create_app
from helpers import (
    all_stages,
    register_repo,
    setup_mock_profile,
    wait_for_run,
)


def test_run_group_create_validation_atomic_and_progress(client, make_git_repo):
    repo1 = make_git_repo("group-repo-1")
    repo2 = make_git_repo("group-repo-2")
    register_repo(client, repo_id="group-repo-1", local_path=repo1)
    register_repo(client, repo_id="group-repo-2", local_path=repo2)
    setup_mock_profile(
        client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"}
    )

    base_payload = {
        "source_type": "manual",
        "title": "跨仓联动需求",
        "description": "同时修改两个仓库",
        "execution_mode": "auto",
        "auto_merge": False,
        "repos": [
            {"repo_id": "group-repo-1", "stage_agents": all_stages("mock-cli")},
            {"repo_id": "group-repo-2", "stage_agents": all_stages("mock-cli")},
        ],
    }

    # 校验失败发生在任何落库之前：不产生脏任务组或 Run
    missing_repo = client.post(
        "/api/v1/run-groups",
        json={
            **base_payload,
            "repos": [
                {"repo_id": "group-repo-1", "stage_agents": all_stages("mock-cli")},
                {"repo_id": "ghost-repo", "stage_agents": all_stages("mock-cli")},
            ],
        },
    )
    assert missing_repo.status_code == 404
    assert client.get("/api/v1/run-groups").json()["data"]["total"] == 0
    assert client.get("/api/v1/runs").json()["data"]["total"] == 0

    duplicate = client.post(
        "/api/v1/run-groups",
        json={
            **base_payload,
            "repos": [
                {"repo_id": "group-repo-1", "stage_agents": all_stages("mock-cli")},
                {"repo_id": "group-repo-1", "stage_agents": all_stages("mock-cli")},
            ],
        },
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["details"]["field"] == "repos[1].repo_id"

    bad_branch = client.post(
        "/api/v1/run-groups",
        json={
            **base_payload,
            "repos": [
                {
                    "repo_id": "group-repo-1",
                    "base_branch": "no-such-branch",
                    "stage_agents": all_stages("mock-cli"),
                }
            ],
        },
    )
    assert bad_branch.status_code == 412
    assert bad_branch.json()["details"]["field"] == "repos[0].base_branch"

    setup_mock_profile(client, "decompose-only", supported_stages=["decompose"])
    bad_profile = client.post(
        "/api/v1/run-groups",
        json={
            **base_payload,
            "repos": [
                {"repo_id": "group-repo-1", "stage_agents": all_stages("mock-cli")},
                {
                    "repo_id": "group-repo-2",
                    "stage_agents": {
                        "decompose": "mock-cli",
                        "implement": "decompose-only",
                        "review": "mock-cli",
                    },
                },
            ],
        },
    )
    assert bad_profile.status_code == 400
    assert client.get("/api/v1/run-groups").json()["data"]["total"] == 0
    assert client.get("/api/v1/runs").json()["data"]["total"] == 0

    missing_title = client.post(
        "/api/v1/run-groups",
        json={**base_payload, "title": "   "},
    )
    assert missing_title.status_code == 400

    created = client.post("/api/v1/run-groups", json=base_payload)
    assert created.status_code == 201, created.text
    group = created.json()["data"]
    group_id = group["id"]
    assert group_id.startswith("grp_")
    assert group["title"] == "跨仓联动需求"
    assert group["source_type"] == "manual"
    assert group["summary"]["total"] == 2
    assert group["summary"]["running"] == 2
    assert group["summary"]["merged"] == 0
    assert group["summary"]["failed"] == 0
    assert len(group["runs"]) == 2
    run_ids = [item["id"] for item in group["runs"]]
    assert {item["repo_id"] for item in group["runs"]} == {
        "group-repo-1",
        "group-repo-2",
    }
    assert all(item["group_id"] == group_id for item in group["runs"])
    assert all(item["execution_mode"] == "auto" for item in group["runs"])

    # 列表与详情
    listed = client.get("/api/v1/run-groups").json()["data"]
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == group_id
    assert listed["page"] == 1
    assert listed["page_size"] == 20

    detail = client.get("/api/v1/run-groups/%s" % group_id).json()["data"]
    assert detail["id"] == group_id
    assert len(detail["runs"]) == 2
    assert client.get("/api/v1/run-groups/grp_missing").status_code == 404
    assert client.get("/api/v1/run-groups", params={"page": 0}).status_code == 400
    assert (
        client.get("/api/v1/run-groups", params={"page_size": 101}).status_code
        == 400
    )

    # GET /runs 支持 group_id 过滤
    grouped_runs = client.get(
        "/api/v1/runs", params={"group_id": group_id}
    ).json()["data"]
    assert grouped_runs["total"] == 2
    assert {item["id"] for item in grouped_runs["items"]} == set(run_ids)
    assert client.get(
        "/api/v1/runs", params={"group_id": "grp_missing"}
    ).json()["data"]["total"] == 0

    # 详情页兄弟任务对象
    child = client.get("/api/v1/runs/%s" % run_ids[0]).json()["data"]
    assert child["group_id"] == group_id
    assert child["group"]["id"] == group_id
    assert child["group"]["title"] == "跨仓联动需求"
    assert len(child["group"]["runs"]) == 2
    assert {item["id"] for item in child["group"]["runs"]} == set(run_ids)
    assert {item["repo_id"] for item in child["group"]["runs"]} == {
        "group-repo-1",
        "group-repo-2",
    }

    # 等待两个子任务完成并检查聚合进度
    for run_id in run_ids:
        wait_for_run(client, run_id, "AUTO_PASSED")
    final_group = client.get("/api/v1/run-groups/%s" % group_id).json()["data"]
    final_summary = final_group["summary"]
    assert final_summary["total"] == 2
    assert final_summary["completed"] == 2
    assert final_summary["merged"] == 0
    assert final_summary["failed"] == 0
    assert final_summary["overall_status"] == "COMPLETED"

    # 全部子任务人工批准合并后，任务组整体状态应切换为 MERGED
    for run_id in run_ids:
        merge = client.post(
            "/api/v1/runs/%s/actions" % run_id,
            json={"action": "approve_merge", "merge_strategy": "no_ff"},
        )
        assert merge.status_code == 200, merge.text
    merged_group = client.get(
        "/api/v1/run-groups/%s" % group_id
    ).json()["data"]
    merged_summary = merged_group["summary"]
    assert merged_summary["merged"] == 2
    assert merged_summary["completed"] == 2
    assert merged_summary["overall_status"] == "MERGED"


def test_legacy_sqlite_migration_phase2_columns_and_tables(data_dir):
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
                risk_threshold INTEGER,
                auto_merge INTEGER NOT NULL DEFAULT 0,
                pause_after_decompose INTEGER NOT NULL DEFAULT 0,
                execution_mode TEXT NOT NULL DEFAULT 'auto',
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
            CREATE TABLE repos (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                local_path TEXT NOT NULL,
                default_base_branch TEXT NOT NULL,
                verify_commands_json TEXT NOT NULL,
                sensitive_paths_json TEXT NOT NULL,
                env_json TEXT NOT NULL,
                timeout_sec INTEGER NOT NULL DEFAULT 600,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO runs
                (id, source_type, source_key, title, repo_id, base_branch, status,
                 current_stage, iteration, auto_merge, pause_after_decompose,
                 execution_mode, stage_agents_json, created_at, updated_at)
            VALUES ('run_legacy_phase2', 'manual', NULL, 'legacy', 'legacy-repo',
                    'main', 'WAITING_HUMAN', 'gate_eval', 1, 0, 0, 'auto', '{}',
                    '2026-12-29T00:00:00.000+08:00', '2026-12-29T00:00:00.000+08:00')
            """
        )
        conn.execute(
            """
            INSERT INTO repos
                (id, name, local_path, default_base_branch, verify_commands_json,
                 sensitive_paths_json, env_json, timeout_sec, updated_at)
            VALUES ('legacy-repo', 'Legacy', '/tmp/legacy-repo', 'main', '[]', '[]',
                    '{}', 600, '2026-12-29T00:00:00.000+08:00')
            """
        )
        conn.commit()
    finally:
        conn.close()

    app = create_app(data_dir)
    assert app is not None
    conn = sqlite3.connect(str(db_path))
    try:
        repo_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(repos)").fetchall()
        }
        assert {"repo_guidelines", "review_checklist_json"} <= repo_columns
        run_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        assert "group_id" in run_columns
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "run_groups" in tables
        repo_row = conn.execute(
            "SELECT repo_guidelines, review_checklist_json FROM repos WHERE id = 'legacy-repo'"
        ).fetchone()
        assert repo_row == ("", "[]")
        run_row = conn.execute(
            "SELECT group_id FROM runs WHERE id = 'run_legacy_phase2'"
        ).fetchone()
        assert run_row == (None,)
    finally:
        conn.close()

    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.headers.update({"X-API-Token": app.state.api_token})
        repos = client.get("/api/v1/repos").json()["data"]["items"]
        legacy_repo = next(item for item in repos if item["id"] == "legacy-repo")
        assert legacy_repo["repo_guidelines"] == ""
        assert legacy_repo["review_checklist"] == []

        run = client.get("/api/v1/runs/run_legacy_phase2").json()["data"]
        assert run["group_id"] is None
        assert run["group"] is None

        settings = client.get("/api/v1/settings").json()["data"]
        assert settings["prompt_templates"] == {
            "global_guidelines": "",
            "global_review_checklist": [],
        }
        assert client.get("/api/v1/run-groups").json()["data"]["total"] == 0
        assert client.get("/api/v1/analytics/quality").status_code == 200
