"""测试辅助函数：Mock Agent Profile、临时仓库注册、流水线创建与状态轮询。"""
import shlex
import sys
import time
from pathlib import Path

MOCK_AGENT_PATH = Path(__file__).resolve().parent / "mock_agent.py"


def setup_mock_profile(
    client,
    profile_id="mock-cli",
    env=None,
    supported_stages=None,
    adapter_type="cli",
    config_extra=None,
):
    config = {
        "command": [sys.executable, str(MOCK_AGENT_PATH), "{workspace}"],
        "stdin_mode": "prompt",
        "timeout_sec": 60,
        "env": env or {},
    }
    if adapter_type == "openai_api":
        config = {
            "base_url": "http://127.0.0.1:9/v1",
            "model": "mock-model",
            "api_key_env": "MOCK_API_KEY",
            "timeout_sec": 10,
        }
    if config_extra:
        config.update(config_extra)
    payload = {
        "id": profile_id,
        "name": profile_id,
        "adapter_type": adapter_type,
        "supported_stages": supported_stages or ["decompose", "implement", "review"],
        "config": config,
        "enabled": True,
    }
    response = client.post("/api/v1/agent-profiles", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def register_repo(
    client,
    repo_id="demo-repo",
    local_path="",
    base_branch="main",
    verify_commands=None,
    sensitive_paths=None,
    env=None,
):
    if verify_commands is None:
        script = (
            "import pathlib,sys; p=pathlib.Path('src/feature.py'); "
            "print('verify ok', p.exists()); sys.exit(0 if p.exists() else 1)"
        )
        verify_commands = ["%s -c \"%s\"" % (shlex.quote(sys.executable), script)]
    payload = {
        "id": repo_id,
        "name": repo_id,
        "local_path": str(local_path),
        "default_base_branch": base_branch,
        "verify_commands": verify_commands,
        "sensitive_paths": (
            sensitive_paths
            if sensitive_paths is not None
            else [r"(?i).*datasource.*", r"pom\.xml$"]
        ),
        "env": env or {},
    }
    response = client.post("/api/v1/repos", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def all_stages(profile_id="mock-cli"):
    return {"decompose": profile_id, "implement": profile_id, "review": profile_id}


def create_run(
    client,
    repo_id,
    stage_agents,
    *,
    source_type="manual",
    title="实现测试需求",
    description="修改 src/feature.py 内容",
    source_key=None,
    pause_after_decompose=False,
    auto_merge=False,
    risk_threshold=None,
    execution_mode="auto",
):
    payload = {
        "source_type": source_type,
        "repo_id": repo_id,
        "stage_agents": stage_agents,
        "pause_after_decompose": pause_after_decompose,
        "auto_merge": auto_merge,
    }
    if execution_mode is not None:
        payload["execution_mode"] = execution_mode
    if source_type == "jira":
        payload["source_key"] = source_key or "PROJ-1234"
        if title is not None:
            payload["title"] = title
        if description is not None:
            payload["description"] = description
    else:
        payload["title"] = title
        payload["description"] = description
        if source_key:
            payload["source_key"] = source_key
    if risk_threshold is not None:
        payload["risk_threshold"] = risk_threshold
    response = client.post("/api/v1/runs", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def wait_for_run(client, run_id, statuses, timeout=20.0):
    if isinstance(statuses, str):
        statuses = [statuses]
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get("/api/v1/runs/%s" % run_id)
        assert response.status_code == 200, response.text
        last = response.json()["data"]
        if last["status"] in statuses:
            return last
        time.sleep(0.05)
    raise AssertionError(
        "run %s did not reach %s, last status=%s stage=%s error=%s"
        % (
            run_id,
            statuses,
            last["status"] if last else None,
            last["current_stage"] if last else None,
            last.get("error_message") if last else None,
        )
    )


def wait_until(predicate, timeout=15.0, interval=0.05, message="condition not met"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError("%s (last=%r)" % (message, last))


def find_step(run_detail, stage, iteration=None, status=None, attempt=None):
    matches = []
    for step in run_detail.get("steps", []):
        if step["stage"] != stage:
            continue
        if iteration is not None and step["iteration"] != iteration:
            continue
        if status is not None and step["status"] != status:
            continue
        if attempt is not None and step["attempt"] != attempt:
            continue
        matches.append(step)
    assert matches, "no step matching stage=%s iteration=%s status=%s attempt=%s" % (
        stage,
        iteration,
        status,
        attempt,
    )
    return matches[-1]
