import json
import sqlite3

from helpers import all_stages, create_run, register_repo, setup_mock_profile


def test_seed_defaults_and_settings_roundtrip(client):
    settings = client.get("/api/v1/settings")
    assert settings.status_code == 200
    body = settings.json()
    assert body["code"] == "OK"
    data = body["data"]
    assert data["default_stage_agents"] == {
        "decompose": "deepseek-api",
        "implement": "codex-cli",
        "review": "claude-cli",
    }
    assert data["gate"]["risk_score_threshold"] == 25
    assert data["gate"]["max_changed_files"] == 15
    assert data["gate"]["max_changed_lines"] == 500
    assert data["gate"]["max_questions"] == 3
    assert data["gate"]["block_severities"] == ["blocker", "high"]
    assert data["gate"]["default_auto_merge"] is False
    assert data["notifications"]["smtp"]["password_env"] == "SMTP_PASSWORD"
    assert data["jira"]["no_proxy_hosts"] == ["jira.example.com"]

    profiles = client.get("/api/v1/agent-profiles")
    assert profiles.status_code == 200
    ids = [item["id"] for item in profiles.json()["data"]["items"]]
    assert set(["codex-cli", "claude-cli", "agy-cli", "deepseek-api"]).issubset(set(ids))
    deepseek = next(
        item for item in profiles.json()["data"]["items"] if item["id"] == "deepseek-api"
    )
    assert deepseek["config"]["api_key_env"] == "DEEPSEEK_API_KEY"
    assert "api_key" not in deepseek["config"]

    # 局部更新设置
    updated = client.put(
        "/api/v1/settings", json={"gate": {"risk_score_threshold": 40}}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["gate"]["risk_score_threshold"] == 40
    assert updated.json()["data"]["gate"]["max_changed_files"] == 15
    assert client.get("/api/v1/settings").json()["data"]["gate"]["risk_score_threshold"] == 40


def test_settings_validation_errors(client):
    bad_threshold = client.put(
        "/api/v1/settings", json={"gate": {"risk_score_threshold": 101}}
    )
    assert bad_threshold.status_code == 400
    assert bad_threshold.json()["code"] == "VALIDATION_ERROR"

    bad_severity = client.put(
        "/api/v1/settings", json={"gate": {"block_severities": ["critical"]}}
    )
    assert bad_severity.status_code == 400

    missing_profile = client.put(
        "/api/v1/settings",
        json={
            "default_stage_agents": {
                "decompose": "ghost-profile",
                "implement": "codex-cli",
                "review": "claude-cli",
            }
        },
    )
    assert missing_profile.status_code == 404
    assert missing_profile.json()["code"] == "NOT_FOUND"

    plaintext_secret = client.put(
        "/api/v1/settings",
        json={"notifications": {"smtp": {"enabled": True, "password": "secret123"}}},
    )
    assert plaintext_secret.status_code == 200
    assert plaintext_secret.json()["data"]["notifications"]["smtp"]["password"] == "***"
    masked_settings = client.get("/api/v1/settings").json()["data"]
    assert masked_settings["notifications"]["smtp"]["password"] == "***"


def test_agent_profile_crud_and_validation(client):
    create = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "custom-cli",
            "name": "Custom CLI",
            "adapter_type": "cli",
            "supported_stages": ["decompose", "implement"],
            "config": {"command": ["echo", "hello"], "timeout_sec": 30, "env": {}},
            "enabled": True,
        },
    )
    assert create.status_code == 201
    data = create.json()["data"]
    assert data["id"] == "custom-cli"
    assert data["config"]["command"] == ["echo", "hello"]

    duplicate = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "custom-cli",
            "name": "Dup",
            "adapter_type": "cli",
            "supported_stages": ["implement"],
            "config": {"command": ["echo"]},
        },
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "CONFLICT"

    bad_id = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "Bad ID!",
            "name": "Bad",
            "adapter_type": "cli",
            "supported_stages": ["implement"],
            "config": {"command": ["echo"]},
        },
    )
    assert bad_id.status_code == 400
    assert bad_id.json()["details"]["field"] == "id"

    bad_stage = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "bad-stage",
            "name": "Bad Stage",
            "adapter_type": "cli",
            "supported_stages": ["deploy"],
            "config": {"command": ["echo"]},
        },
    )
    assert bad_stage.status_code == 400

    plaintext_key = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "secret-api",
            "name": "Secret",
            "adapter_type": "openai_api",
            "supported_stages": ["decompose"],
            "config": {
                "base_url": "https://api.example.com/v1",
                "model": "demo",
                "api_key": "sk-live-secret",
            },
        },
    )
    assert plaintext_key.status_code == 201
    assert plaintext_key.json()["data"]["config"]["api_key"] == "***"

    update = client.put(
        "/api/v1/agent-profiles/custom-cli",
        json={"name": "Custom CLI v2", "config": {"command": "echo hi"}},
    )
    assert update.status_code == 200, update.text
    assert update.json()["data"]["name"] == "Custom CLI v2"
    assert update.json()["data"]["config"]["command"] == ["echo", "hi"]

    test_result = client.post("/api/v1/agent-profiles/custom-cli/test", json={})
    assert test_result.status_code == 200
    # echo 不存在于 PATH 时 ok=false，但响应仍为 OK 包裹
    assert "ok" in test_result.json()["data"]

    delete = client.delete("/api/v1/agent-profiles/custom-cli")
    assert delete.status_code == 200
    assert client.put(
        "/api/v1/agent-profiles/custom-cli", json={"name": "missing"}
    ).status_code == 404
    assert client.post("/api/v1/agent-profiles/custom-cli/test", json={}).status_code == 404


def test_secret_masking_on_read(client, data_dir):
    client.get("/api/v1/agent-profiles")
    conn = sqlite3.connect(str(data_dir / "app.db"))
    try:
        conn.execute(
            """
            INSERT INTO agent_profiles
                (id, name, adapter_type, supported_stages_json, config_json, enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-secret",
                "Legacy",
                "openai_api",
                json.dumps(["decompose"]),
                json.dumps(
                    {
                        "base_url": "https://api.example.com/v1",
                        "model": "m",
                        "api_key_env": "MY_API_KEY",
                        "api_key": "sk-plaintext-123",
                        "headers": {"Authorization": "Bearer abcdef"},
                    }
                ),
                1,
                "2026-12-29T00:00:00.000+08:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    items = client.get("/api/v1/agent-profiles").json()["data"]["items"]
    legacy = next(item for item in items if item["id"] == "legacy-secret")
    assert legacy["config"]["api_key"] == "***"
    assert legacy["config"]["api_key_env"] == "MY_API_KEY"
    assert legacy["config"]["headers"]["Authorization"] == "***"


def test_repo_crud_and_validation(client, make_git_repo, tmp_path):
    repo = make_git_repo("channel")
    created = register_repo(client, repo_id="channel", local_path=repo)
    assert created["id"] == "channel"
    assert created["default_base_branch"] == "main"

    duplicate = client.post(
        "/api/v1/repos",
        json={
            "id": "channel",
            "name": "dup",
            "local_path": str(repo),
            "default_base_branch": "main",
        },
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "CONFLICT"

    invalid_path = client.post(
        "/api/v1/repos",
        json={
            "id": "bad-repo",
            "name": "bad",
            "local_path": str(tmp_path / "not-a-repo"),
            "default_base_branch": "main",
        },
    )
    assert invalid_path.status_code == 412
    assert invalid_path.json()["code"] == "PRECONDITION_FAILED"
    assert invalid_path.json()["details"]["field"] == "local_path"

    non_git_dir = tmp_path / "plain-dir"
    non_git_dir.mkdir()
    not_git = client.post(
        "/api/v1/repos",
        json={
            "id": "not-git",
            "name": "notgit",
            "local_path": str(non_git_dir),
            "default_base_branch": "main",
        },
    )
    assert not_git.status_code == 412

    bad_regex = client.post(
        "/api/v1/repos",
        json={
            "id": "bad-regex",
            "name": "bad",
            "local_path": str(repo),
            "default_base_branch": "main",
            "sensitive_paths": ["(unclosed"],
        },
    )
    assert bad_regex.status_code == 400
    assert bad_regex.json()["code"] == "VALIDATION_ERROR"

    listed = client.get("/api/v1/repos").json()["data"]
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == "channel"

    updated = client.put(
        "/api/v1/repos/channel",
        json={"name": "Channel v2", "verify_commands": ["echo ok"]},
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["name"] == "Channel v2"
    assert updated.json()["data"]["verify_commands"] == ["echo ok"]

    deleted = client.delete("/api/v1/repos/channel")
    assert deleted.status_code == 200
    assert client.delete("/api/v1/repos/channel").status_code == 404


def test_jira_invalid_issue_key_returns_400(client):
    response = client.get("/api/v1/inputs/jira/not-a-key")
    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert response.json()["details"]["field"] == "issue_key"

    lower = client.get("/api/v1/inputs/jira/proj-1234")
    assert lower.status_code == 400


def test_create_run_validation_error_codes(client, make_git_repo):
    repo = make_git_repo("run-repo")
    register_repo(client, repo_id="run-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli")

    missing_title = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "repo_id": "run-repo",
            "description": "desc",
            "stage_agents": all_stages(),
        },
    )
    assert missing_title.status_code == 400
    assert missing_title.json()["code"] == "VALIDATION_ERROR"
    assert missing_title.json()["details"]["field"] == "title"

    missing_key = client.post(
        "/api/v1/runs",
        json={"source_type": "jira", "repo_id": "run-repo", "stage_agents": all_stages()},
    )
    assert missing_key.status_code == 400
    assert missing_key.json()["details"]["field"] == "source_key"

    bad_key = client.post(
        "/api/v1/runs",
        json={
            "source_type": "jira",
            "source_key": "bad",
            "repo_id": "run-repo",
            "stage_agents": all_stages(),
        },
    )
    assert bad_key.status_code == 400

    unknown_repo = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "t",
            "description": "d",
            "repo_id": "missing-repo",
            "stage_agents": all_stages(),
        },
    )
    assert unknown_repo.status_code == 404
    assert unknown_repo.json()["code"] == "NOT_FOUND"

    unknown_profile = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "t",
            "description": "d",
            "repo_id": "run-repo",
            "stage_agents": {
                "decompose": "ghost",
                "implement": "mock-cli",
                "review": "mock-cli",
            },
        },
    )
    assert unknown_profile.status_code == 404

    setup_mock_profile(client, "decompose-only", supported_stages=["decompose"])
    unsupported_stage = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "t",
            "description": "d",
            "repo_id": "run-repo",
            "stage_agents": {
                "decompose": "mock-cli",
                "implement": "decompose-only",
                "review": "mock-cli",
            },
        },
    )
    assert unsupported_stage.status_code == 400
    assert unsupported_stage.json()["code"] == "VALIDATION_ERROR"

    missing_branch = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "t",
            "description": "d",
            "repo_id": "run-repo",
            "base_branch": "no-such-branch",
            "stage_agents": all_stages(),
        },
    )
    assert missing_branch.status_code == 412
    assert missing_branch.json()["code"] == "PRECONDITION_FAILED"

    risk_out_of_range = client.post(
        "/api/v1/runs",
        json={
            "source_type": "manual",
            "title": "t",
            "description": "d",
            "repo_id": "run-repo",
            "risk_threshold": 120,
            "stage_agents": all_stages(),
        },
    )
    assert risk_out_of_range.status_code == 400
    assert risk_out_of_range.json()["code"] == "VALIDATION_ERROR"


def test_runs_list_pagination_and_filters(client, make_git_repo):
    repo = make_git_repo("list-repo")
    register_repo(client, repo_id="list-repo", local_path=repo)
    setup_mock_profile(client, "mock-cli", env={"MOCK_ALWAYS_PASS": "1"})
    run = create_run(client, "list-repo", all_stages(), title="列表测试需求", source_key=None)

    listed = client.get("/api/v1/runs").json()["data"]
    assert listed["total"] == 1
    assert listed["page"] == 1
    assert listed["page_size"] == 20
    assert listed["items"][0]["id"] == run["id"]

    keyword = client.get("/api/v1/runs", params={"keyword": "列表测试"}).json()["data"]
    assert keyword["total"] == 1
    no_match = client.get("/api/v1/runs", params={"keyword": "不存在的关键字"}).json()["data"]
    assert no_match["total"] == 0

    statuses = client.get("/api/v1/runs", params={"status": "QUEUED,RUNNING"}).json()["data"]
    assert isinstance(statuses["items"], list)

    assert client.get("/api/v1/runs", params={"page": 0}).status_code == 400
    assert client.get("/api/v1/runs", params={"page_size": 101}).status_code == 400
    bad_status = client.get("/api/v1/runs", params={"status": "BAD_STATE"})
    assert bad_status.status_code == 400
    assert bad_status.json()["code"] == "VALIDATION_ERROR"
