"""Phase 2.3：Orca 深度联动（一键打开、实时会话元数据、会话中继与聚焦）测试。"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from app.adapters.agents import AgentRunResult, OrcaAdapter
from app.adapters.agents.orca import extract_wait_info
from app.adapters.orca_ops import focus_or_open_step, open_in_orca, send_orca_message
from app.config import AppConfig
from app.db.database import Database
from app.engine.log_store import LogStore
from app.engine.orchestrator import Orchestrator
from test_orca_adapter import (
    SHIM_STRIPPED_KEYS,
    _make_orca_shim,
    _read_calls,
    _update_behavior,
)


@pytest.fixture(autouse=True)
def _isolate_orca_env(monkeypatch):
    for key in [*SHIM_STRIPPED_KEYS, "ORCA_CLI_COMMAND"]:
        monkeypatch.delenv(key, raising=False)


class _RecordingSink:
    def __init__(self):
        self.records = []

    def write(self, stream, text, level="info"):
        self.records.append((stream, level, text))

    @property
    def texts(self):
        return [item[2] for item in self.records]


def _create_orca_profile(
    client,
    tmp_path: Path,
    behavior: dict,
    profile_id: str = "zz-orca-test",
    config_extra: dict | None = None,
) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    shim = _make_orca_shim(tmp_path, behavior)
    config = {
        "agent": "claude",
        "environment": "local",
        "orca_bin": str(shim),
        "caller_handle": "test-caller",
    }
    if config_extra:
        config.update(config_extra)
    response = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": profile_id,
            "name": profile_id,
            "adapter_type": "orca",
            "supported_stages": ["decompose", "implement", "review"],
            "config": config,
            "enabled": True,
        },
    )
    assert response.status_code == 201, response.text
    return shim


def _create_run_with_worktree(client, worktree: Path, run_id: str = "run_orca_1"):
    worktree.mkdir(parents=True, exist_ok=True)
    db = client.app.state.db
    return db.create_run(
        {
            "id": run_id,
            "source_type": "manual",
            "title": "Orca 联动测试",
            "repo_id": "demo-repo",
            "base_branch": "main",
            "worktree_path": str(worktree),
            "status": "WAITING_HUMAN",
            "current_stage": "gate_eval",
            "iteration": 1,
            "stage_agents": {
                "decompose": "zz-orca-test",
                "implement": "zz-orca-test",
                "review": "zz-orca-test",
            },
            "input_spec": {
                "source_type": "manual",
                "title": "Orca 联动测试",
                "description": "desc",
            },
        }
    )


def _create_step(
    client,
    run_id: str,
    step_id: str,
    *,
    stage: str = "implement",
    status: str = "RUNNING",
    metrics: dict | None = None,
    agent_profile_id: str = "zz-orca-test",
):
    return client.app.state.db.create_step(
        {
            "id": step_id,
            "run_id": run_id,
            "stage": stage,
            "iteration": 1,
            "attempt": 1,
            "agent_profile_id": agent_profile_id,
            "status": status,
            "log_path": f"{run_id}/{step_id}.log",
            "metrics": metrics or {},
        }
    )


# ---------------------------------------------------------------------------
# OrcaAdapter 实时元数据回调
# ---------------------------------------------------------------------------


def test_orca_adapter_emits_live_metadata_on_start_and_wait_changes(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    shim = _make_orca_shim(
        tmp_path,
        {
            "worker_start": {
                "ok": True,
                "result": {
                    "dispatchId": "disp-live",
                    "taskId": "task-live",
                    "runId": "run-live",
                    "workspace": "ws-live",
                    "state": "ready",
                },
            },
            "worker_read_sequence": [
                {
                    "ok": True,
                    "result": {
                        "source": "transcript",
                        "cursor": "c1",
                        "transcript": {"messages": []},
                        "terminal": {"tail": []},
                    },
                }
            ],
            "worker_show_sequence": [
                {
                    "ok": True,
                    "result": {
                        "dispatchId": "disp-live",
                        "state": "running",
                        "stage": "running",
                        "terminal": "term_live_1",
                        "waitingOnHuman": "interactive prompt (via hook)",
                        "observation": {
                            "agentWait": {
                                "reason": "interactive prompt",
                                "source": "hook",
                                "question": "是否允许执行该命令？",
                                "messageId": "msg-wait-42",
                            }
                        },
                    },
                },
                {
                    "ok": True,
                    "result": {
                        "dispatchId": "disp-live",
                        "state": "succeeded",
                        "stage": "settled",
                        "terminal": "term_live_1",
                    },
                },
            ],
        },
    )
    for key in SHIM_STRIPPED_KEYS:
        monkeypatch.setenv(key, "kept")

    snapshots = []

    def on_update(snapshot):
        snapshots.append(json.loads(json.dumps(snapshot)))

    adapter = OrcaAdapter(
        {
            "orca_bin": str(shim),
            "agent": "claude",
            "environment": "local",
            "worktree": "id:wt-live",
            "poll_interval_sec": 0.03,
            "timeout_sec": 10,
            "caller_handle": "custom-caller",
        }
    )
    sink = _RecordingSink()

    async def _run():
        return await adapter.run(
            prompt="do live metadata",
            workspace_dir=workspace,
            output_schema=None,
            log_sink=sink,
            timeout_sec=10,
            cancel_event=asyncio.Event(),
            on_metadata_update=on_update,
        )

    result = asyncio.run(_run())
    assert result.ok is True
    assert snapshots, "callback should be invoked immediately after worker-start"
    first = snapshots[0]
    assert first["orca_dispatch_id"] == "disp-live"
    assert first["orca_task_id"] == "task-live"
    assert first["orca_run_id"] == "run-live"
    assert first["orca_workspace"] == "ws-live"
    assert first["orca_environment"] == "local"
    assert first["dispatch_id"] == "disp-live"
    assert first["orca_worker_state"] == "ready"
    assert first["orca_waiting_on_human"] is False

    # 状态变化才落库：无连续重复快照
    for previous, current in zip(snapshots, snapshots[1:]):
        assert previous != current

    waiting_snapshot = next(
        item for item in snapshots if item.get("orca_waiting_on_human") is True
    )
    assert waiting_snapshot["orca_worker_state"] == "running"
    assert waiting_snapshot["orca_worker_stage"] == "running"
    assert waiting_snapshot["orca_wait_reason"] == "interactive prompt"
    assert waiting_snapshot["orca_wait_question"] == "是否允许执行该命令？"
    assert waiting_snapshot["orca_wait_message_id"] == "msg-wait-42"
    assert waiting_snapshot["orca_terminal_handle"] == "term_live_1"

    settled_snapshot = snapshots[-1]
    assert settled_snapshot["orca_worker_state"] == "succeeded"
    assert settled_snapshot["orca_worker_stage"] == "settled"
    assert settled_snapshot["orca_waiting_on_human"] is False
    assert settled_snapshot["orca_wait_reason"] == ""

    # 终态返回完整元数据（兼容原有键）
    metadata = result.metadata
    assert metadata["dispatch_id"] == "disp-live"
    assert metadata["orca_dispatch_id"] == "disp-live"
    assert metadata["orca_task_id"] == "task-live"
    assert metadata["orca_run_id"] == "run-live"
    assert metadata["orca_workspace"] == "ws-live"
    assert metadata["orca_environment"] == "local"
    assert metadata["orca_worker_state"] == "succeeded"
    assert metadata["orca_worker_stage"] == "settled"
    assert metadata["orca_waiting_on_human"] is False
    assert metadata["orca_terminal_handle"] == "term_live_1"
    assert metadata["state"] == "succeeded"


def test_extract_wait_info_handles_boolean_and_unknown():
    assert extract_wait_info({"waitingOnHuman": "unknown"})["waiting"] is False
    assert extract_wait_info({"state": "running"})["waiting"] is False
    info = extract_wait_info(
        {
            "waitingOnHuman": True,
            "question": "请确认是否继续",
            "terminalHandle": "term_x",
        }
    )
    assert info["waiting"] is True
    assert info["reason"] == "interactive prompt"
    assert info["question"] == "请确认是否继续"
    assert info["terminal"] == "term_x"


# ---------------------------------------------------------------------------
# Orchestrator 实时持久化到 run_steps.metrics
# ---------------------------------------------------------------------------


def _build_orchestrator(tmp_path):
    config = AppConfig(tmp_path / "data")
    config.ensure_dirs()
    db = Database(config.db_path)
    log_store = LogStore(config.logs_dir)
    return db, log_store, Orchestrator(db, log_store, config)


def test_orchestrator_persists_orca_metadata_live_during_step(tmp_path, monkeypatch):
    db, log_store, orchestrator = _build_orchestrator(tmp_path)
    workspace = tmp_path / "wt-live"
    workspace.mkdir()
    db.create_profile(
        {
            "id": "fake-orca",
            "name": "fake-orca",
            "adapter_type": "cli",
            "supported_stages": ["decompose", "implement", "review"],
            "config": {},
            "enabled": True,
        }
    )
    run_id = db.next_run_id()
    db.create_run(
        {
            "id": run_id,
            "source_type": "manual",
            "title": "live metrics",
            "repo_id": "demo-repo",
            "base_branch": "main",
            "worktree_path": str(workspace),
            "status": "RUNNING",
            "current_stage": "decompose",
            "iteration": 1,
            "stage_agents": {"decompose": "fake-orca"},
            "input_spec": {
                "source_type": "manual",
                "title": "live metrics",
                "description": "desc",
            },
        }
    )

    observed_during_run = {}

    class FakeAdapter:
        def __init__(self, config):
            self.config = config

        async def run(
            self,
            *,
            prompt,
            workspace_dir,
            output_schema,
            log_sink,
            timeout_sec,
            cancel_event,
            on_metadata_update=None,
        ):
            assert on_metadata_update is not None
            on_metadata_update(
                {
                    "orca_dispatch_id": "disp-orch",
                    "dispatch_id": "disp-orch",
                    "orca_task_id": "task-orch",
                    "orca_worker_state": "running",
                    "orca_waiting_on_human": True,
                    "orca_wait_reason": "waiting human",
                }
            )
            step = db.list_steps(run_id)[-1]
            metrics = json.loads(step["metrics_json"])
            observed_during_run.update(metrics)
            output_file = workspace_dir / ".ai-dev-flow" / "step_output.json"
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text(
                json.dumps(
                    {
                        "summary": "done",
                        "subtasks": [],
                        "affected_files": [],
                        "acceptance_criteria": [],
                        "open_questions": [],
                        "question_items": [],
                        "risks": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return AgentRunResult(
                ok=True,
                exit_code=0,
                metadata={
                    "orca_dispatch_id": "disp-orch",
                    "dispatch_id": "disp-orch",
                    "orca_task_id": "task-orch",
                    "orca_worker_state": "succeeded",
                    "orca_worker_stage": "settled",
                    "orca_waiting_on_human": False,
                    "orca_wait_reason": "",
                },
            )

    monkeypatch.setattr(
        "app.engine.orchestrator.build_adapter",
        lambda adapter_type, config: FakeAdapter(config),
    )
    # 统一通过 orchestrator 模块内导入的 build_adapter 名称打补丁
    import app.engine.orchestrator as orchestrator_module

    monkeypatch.setattr(
        orchestrator_module, "build_adapter", lambda t, c: FakeAdapter(c)
    )

    async def _run_stage():
        return await orchestrator._execute_stage(
            run_id,
            {},
            {},
            "decompose",
            1,
            db.get_settings(),
            asyncio.Event(),
            agent_override="fake-orca",
        )

    result = asyncio.run(_run_stage())
    assert observed_during_run["orca_dispatch_id"] == "disp-orch"
    assert observed_during_run["orca_worker_state"] == "running"
    assert observed_during_run["orca_waiting_on_human"] is True
    assert result["metrics"]["orca_worker_state"] == "succeeded"
    assert result["metrics"]["orca_waiting_on_human"] is False
    assert isinstance(result["metrics"]["duration_ms"], int)

    step = db.list_steps(run_id)[-1]
    persisted = json.loads(step["metrics_json"])
    assert persisted["orca_dispatch_id"] == "disp-orch"
    assert persisted["orca_worker_state"] == "succeeded"
    assert persisted["orca_worker_stage"] == "settled"
    assert persisted["orca_waiting_on_human"] is False
    assert persisted["duration_ms"] == result["metrics"]["duration_ms"]


def test_orchestrator_keeps_live_metrics_when_agent_fails(tmp_path, monkeypatch):
    db, log_store, orchestrator = _build_orchestrator(tmp_path)
    workspace = tmp_path / "wt-fail"
    workspace.mkdir()
    db.create_profile(
        {
            "id": "fake-orca",
            "name": "fake-orca",
            "adapter_type": "cli",
            "supported_stages": ["decompose"],
            "config": {},
            "enabled": True,
        }
    )
    run_id = db.next_run_id()
    db.create_run(
        {
            "id": run_id,
            "source_type": "manual",
            "title": "live failure",
            "repo_id": "demo-repo",
            "base_branch": "main",
            "worktree_path": str(workspace),
            "status": "RUNNING",
            "current_stage": "decompose",
            "iteration": 1,
            "stage_agents": {"decompose": "fake-orca"},
            "input_spec": {
                "source_type": "manual",
                "title": "live failure",
                "description": "desc",
            },
        }
    )

    class FailingAdapter:
        def __init__(self, config):
            self.config = config

        async def run(
            self,
            *,
            prompt,
            workspace_dir,
            output_schema,
            log_sink,
            timeout_sec,
            cancel_event,
            on_metadata_update=None,
        ):
            on_metadata_update(
                {
                    "orca_dispatch_id": "disp-fail",
                    "orca_worker_state": "running",
                    "orca_waiting_on_human": True,
                    "orca_wait_reason": "needs approval",
                }
            )
            return AgentRunResult(
                ok=False,
                exit_code=1,
                message="worker failed",
                metadata={
                    "orca_dispatch_id": "disp-fail",
                    "orca_worker_state": "failed",
                    "orca_waiting_on_human": False,
                },
            )

    import app.engine.orchestrator as orchestrator_module

    monkeypatch.setattr(
        orchestrator_module, "build_adapter", lambda t, c: FailingAdapter(c)
    )

    async def _run_stage():
        return await orchestrator._execute_stage(
            run_id,
            {},
            {},
            "decompose",
            1,
            db.get_settings(),
            asyncio.Event(),
            agent_override="fake-orca",
        )

    with pytest.raises(Exception) as exc_info:
        asyncio.run(_run_stage())
    assert "worker failed" in str(exc_info.value)
    step = db.list_steps(run_id)[-1]
    assert step["status"] == "FAILED"
    persisted = json.loads(step["metrics_json"])
    assert persisted["orca_dispatch_id"] == "disp-fail"
    assert persisted["orca_worker_state"] == "failed"
    assert persisted["orca_waiting_on_human"] is False
    assert persisted["exit_code"] == 1
    assert "duration_ms" in persisted


# ---------------------------------------------------------------------------
# API: open-in-orca
# ---------------------------------------------------------------------------


def test_open_in_orca_validation_and_errors(client, tmp_path):
    missing = client.post("/api/v1/runs/run_missing/open-in-orca", json={})
    assert missing.status_code == 404

    run = _create_run_with_worktree(client, tmp_path / "wt")
    bad_mode = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca", json={"mode": "shell"}
    )
    assert bad_mode.status_code == 400
    assert bad_mode.json()["details"]["field"] == "mode"

    traversal = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"mode": "diff", "file": "../escape.txt"},
    )
    assert traversal.status_code == 400
    assert traversal.json()["details"]["field"] == "file"

    absolute = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"mode": "diff", "file": "/etc/passwd"},
    )
    assert absolute.status_code == 400

    bad_env = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"environment": "bad\nvalue"},
    )
    assert bad_env.status_code == 400
    assert bad_env.json()["details"]["field"] == "environment"

    missing_worktree_run = client.app.state.db.create_run(
        {
            "id": "run_no_wt",
            "source_type": "manual",
            "title": "no worktree",
            "repo_id": "demo-repo",
            "base_branch": "main",
            "status": "QUEUED",
            "worktree_path": str(tmp_path / "does-not-exist"),
        }
    )
    precond = client.post(
        f"/api/v1/runs/{missing_worktree_run['id']}/open-in-orca", json={}
    )
    assert precond.status_code == 412
    assert precond.json()["details"]["field"] == "worktree_path"

    # 未携带 Token 时仍受现有安全中间件保护
    raw = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={},
        headers={"X-API-Token": ""},
    )
    assert raw.status_code == 401


def test_open_in_orca_symlink_escape_rejected(client, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    worktree = tmp_path / "wt-symlink"
    worktree.mkdir()
    (worktree / "link.txt").symlink_to(outside)
    run = _create_run_with_worktree(client, worktree, run_id="run_symlink")
    _create_orca_profile(client, tmp_path / "shim-symlink", {})
    response = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"mode": "diff", "file": "link.txt"},
    )
    assert response.status_code == 400
    assert response.json()["details"]["field"] == "file"


def test_open_in_orca_worktree_and_diff_modes(client, tmp_path):
    worktree = tmp_path / "wt-open"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    run = _create_run_with_worktree(client, worktree, run_id="run_open")
    shim = _create_orca_profile(client, tmp_path / "shim-open", {})

    # 默认 mode=worktree（空 {} 合法）
    response = client.post(f"/api/v1/runs/{run['id']}/open-in-orca", json={})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["ok"] is True
    assert data["mode"] == "worktree"
    assert data["environment"] == "local"
    assert data["degraded"] is False
    assert data["worktree_path"] == str(worktree.resolve())
    calls = _read_calls(tmp_path / "shim-open")
    activate = next(call for call in calls if call["argv"][:2] == ["worktree", "activate"])
    argv = activate["argv"]
    assert argv[argv.index("--worktree") + 1] == f"path:{worktree.resolve()}"
    assert argv[argv.index("--environment") + 1] == "local"
    assert "--json" in argv

    # mode=diff 打开全部变更文件
    response = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"mode": "diff", "environment": "staging"},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["mode"] == "diff"
    assert data["environment"] == "staging"
    calls = _read_calls(tmp_path / "shim-open")
    open_changed = next(
        call for call in calls if call["argv"][:2] == ["file", "open-changed"]
    )
    argv = open_changed["argv"]
    assert argv[argv.index("--mode") + 1] == "diff"
    assert argv[argv.index("--worktree") + 1] == f"path:{worktree.resolve()}"
    assert "--focus" in argv
    assert argv[argv.index("--environment") + 1] == "staging"

    # mode=diff + file 打开指定变更文件
    response = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"mode": "diff", "file": "src/feature.py"},
    )
    assert response.status_code == 200, response.text
    calls = _read_calls(tmp_path / "shim-open")
    diff_call = next(call for call in calls if call["argv"][:2] == ["file", "diff"])
    argv = diff_call["argv"]
    assert "src/feature.py" in argv
    assert argv[argv.index("--worktree") + 1] == f"path:{worktree.resolve()}"

    # mode=worktree + file 以 Edit 模式打开指定文件
    response = client.post(
        f"/api/v1/runs/{run['id']}/open-in-orca",
        json={"mode": "worktree", "file": "src/feature.py"},
    )
    assert response.status_code == 200, response.text
    calls = _read_calls(tmp_path / "shim-open")
    open_call = next(call for call in calls if call["argv"][:2] == ["file", "open"])
    assert "src/feature.py" in open_call["argv"]
    assert "--focus" in open_call["argv"]


def test_open_in_orca_registers_unknown_worktree_and_falls_back(client, tmp_path):
    worktree = tmp_path / "wt-external"
    worktree.mkdir()
    run = _create_run_with_worktree(client, worktree, run_id="run_ext")
    shim_dir = tmp_path / "shim-fallback"
    _create_orca_profile(
        client,
        shim_dir,
        {
            "worktree_activate": {
                "__exit__": 1,
                "payload": {
                    "ok": False,
                    "error": {"code": "selector_not_found", "message": "not found"},
                },
            }
        },
    )
    response = client.post(f"/api/v1/runs/{run['id']}/open-in-orca", json={})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["degraded"] is True
    calls = _read_calls(shim_dir)
    repo_add = next(call for call in calls if call["argv"][:2] == ["repo", "add"])
    assert repo_add["argv"][repo_add["argv"].index("--path") + 1] == str(
        worktree.resolve()
    )
    activates = [
        call for call in calls if call["argv"][:2] == ["worktree", "activate"]
    ]
    assert len(activates) == 2

    # 全部失败返回 502 结构体，不泄漏未经验证的 shell 调用
    shim_dir2 = tmp_path / "shim-fail"
    _update_behavior(
        tmp_path / "shim-fallback",
        {
            "worktree_activate": {
                "__exit__": 1,
                "payload": {
                    "ok": False,
                    "error": {"code": "invalid_argument", "message": "boom"},
                },
            }
        },
    )
    response = client.post(f"/api/v1/runs/{run['id']}/open-in-orca", json={})
    assert response.status_code == 502
    body = response.json()
    assert body["code"] == "UPSTREAM_ERROR"
    assert "boom" in body["message"]
    assert body["details"]["attempts"][0]["argv"][0] == "orca"
    assert not shim_dir2.exists()


# ---------------------------------------------------------------------------
# API: orca-send
# ---------------------------------------------------------------------------


def test_orca_send_validation_and_send_reply_audit(client, tmp_path):
    worktree = tmp_path / "wt-send"
    run = _create_run_with_worktree(client, worktree, run_id="run_send")
    db = client.app.state.db
    step_no_dispatch = _create_step(
        client, run["id"], "step_nodisp", metrics={}
    )
    _create_orca_profile(client, tmp_path / "shim-send", {})

    # step 不属于该 run
    wrong_run = client.post(
        f"/api/v1/runs/{run['id']}/steps/step_missing/orca-send",
        json={"message": "hi"},
    )
    assert wrong_run.status_code == 404

    # 非空校验（纯空白）
    blank = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step_no_dispatch['id']}/orca-send",
        json={"message": "   "},
    )
    assert blank.status_code == 400
    assert blank.json()["details"]["field"] == "message"

    # 缺少 dispatch 时返回 412
    no_dispatch = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step_no_dispatch['id']}/orca-send",
        json={"message": "请继续"},
    )
    assert no_dispatch.status_code == 412
    assert no_dispatch.json()["details"]["field"] == "orca_dispatch_id"

    step = _create_step(
        client,
        run["id"],
        "step_orca",
        metrics={
            "orca_dispatch_id": "disp-send-1",
            "orca_task_id": "task-send-1",
            "orca_run_id": "orca-run-1",
            "orca_environment": "local",
            "orca_waiting_on_human": True,
            "orca_wait_reason": "interactive prompt",
            "orca_wait_question": "是否继续？",
        },
    )
    invalid_type = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-send",
        json={"message": "继续", "type": "bogus"},
    )
    assert invalid_type.status_code == 400
    assert invalid_type.json()["details"]["field"] == "type"

    sent = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-send",
        json={"message": "请按方案 A 继续", "interrupt": True},
    )
    assert sent.status_code == 200, sent.text
    data = sent.json()["data"]
    assert data["method"] == "send"
    assert data["dispatch_id"] == "disp-send-1"
    calls = _read_calls(tmp_path / "shim-send")
    send_call = next(call for call in calls if call["argv"][:2] == ["orchestration", "send"])
    argv = send_call["argv"]
    assert argv[argv.index("--to") + 1] == "dispatch:disp-send-1"
    assert argv[argv.index("--subject") + 1]
    assert argv[argv.index("--body") + 1] == "请按方案 A 继续"
    assert argv[argv.index("--type") + 1] == "question"
    assert argv[argv.index("--task-id") + 1] == "task-send-1"
    assert argv[argv.index("--dispatch-id") + 1] == "disp-send-1"
    assert argv[argv.index("--from") + 1] == "test-caller"
    assert "--interrupt" in argv
    assert "--on" not in argv
    assert "--environment" not in argv

    # 写入 step 日志与 human_actions 审计轨迹
    logs = client.get(f"/api/v1/runs/{run['id']}/steps/{step['id']}/logs").json()["data"]
    assert any("请按方案 A 继续" in line["text"] for line in logs["lines"])
    actions = client.get(f"/api/v1/runs/{run['id']}").json()["data"]["human_actions"]
    orca_actions = [item for item in actions if item["action"] == "orca_send"]
    assert len(orca_actions) == 1
    assert orca_actions[0]["comment"] == "请按方案 A 继续"
    assert orca_actions[0]["payload"]["ok"] is True
    assert orca_actions[0]["payload"]["method"] == "send"
    assert orca_actions[0]["payload"]["dispatch_id"] == "disp-send-1"

    # 存在 orca_wait_message_id 时优先走 reply
    reply_step = _create_step(
        client,
        run["id"],
        "step_wait",
        metrics={
            "orca_dispatch_id": "disp-reply-1",
            "orca_wait_message_id": "msg-wait-1",
            "orca_environment": "local",
        },
    )
    replied = client.post(
        f"/api/v1/runs/{run['id']}/steps/{reply_step['id']}/orca-send",
        json={"message": "允许继续"},
    )
    assert replied.status_code == 200, replied.text
    data = replied.json()["data"]
    assert data["method"] == "reply"
    assert data["reply_id"] == "msg-wait-1"
    calls = _read_calls(tmp_path / "shim-send")
    reply_call = next(call for call in calls if call["argv"][:2] == ["orchestration", "reply"])
    argv = reply_call["argv"]
    assert argv[argv.index("--id") + 1] == "msg-wait-1"
    assert argv[argv.index("--body") + 1] == "允许继续"
    assert argv[argv.index("--environment") + 1] == "local"


def test_orca_send_reply_failure_falls_back_to_send_and_upstream_error(client, tmp_path):
    worktree = tmp_path / "wt-send-fallback"
    run = _create_run_with_worktree(client, worktree, run_id="run_send_fb")
    _create_orca_profile(
        client,
        tmp_path / "shim-reply-fail",
        {
            "worker_reply": {
                "__exit__": 1,
                "payload": {
                    "ok": False,
                    "error": {"code": "message_not_found", "message": "gone"},
                },
            }
        },
    )
    step = _create_step(
        client,
        run["id"],
        "step_fb",
        metrics={
            "orca_dispatch_id": "disp-fb",
            "orca_wait_message_id": "msg-stale",
            "orca_environment": "staging",
        },
    )
    response = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-send",
        json={"message": "继续执行"},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["method"] == "send"
    assert data["reply_fallback"] is True
    assert data["degraded"] is True
    calls = _read_calls(tmp_path / "shim-reply-fail")
    send_call = next(call for call in calls if call["argv"][:2] == ["orchestration", "send"])
    argv = send_call["argv"]
    assert argv[argv.index("--on") + 1] == "staging"
    assert "--environment" not in argv

    # reply 与 send 都失败 → 502 且记录失败审计
    _update_behavior(
        tmp_path / "shim-reply-fail",
        {
            "worker_reply": {
                "__exit__": 1,
                "payload": {"ok": False, "error": {"code": "message_not_found", "message": "gone"}},
            },
            "worker_send": {
                "__exit__": 1,
                "payload": {"ok": False, "error": {"code": "dispatch_settled", "message": "settled"}},
            },
        },
    )
    failed = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-send",
        json={"message": "再次发送"},
    )
    assert failed.status_code == 502
    body = failed.json()
    assert body["code"] == "UPSTREAM_ERROR"
    assert "settled" in body["message"]
    assert len(body["details"]["attempts"]) == 2
    actions = client.get(f"/api/v1/runs/{run['id']}").json()["data"]["human_actions"]
    failed_actions = [
        item for item in actions if item["action"] == "orca_send" and not item["payload"]["ok"]
    ]
    assert len(failed_actions) == 1


# ---------------------------------------------------------------------------
# API: orca-open
# ---------------------------------------------------------------------------


def test_orca_open_focuses_terminal_then_degrades(client, tmp_path):
    worktree = tmp_path / "wt-step-open"
    worktree.mkdir()
    run = _create_run_with_worktree(client, worktree, run_id="run_open_step")
    _create_orca_profile(client, tmp_path / "shim-step-open", {})

    step = _create_step(
        client,
        run["id"],
        "step_session",
        metrics={
            "orca_dispatch_id": "disp-open-1",
            "orca_environment": "local",
            "orca_terminal_handle": "term_open_1",
        },
    )
    response = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-open", json={}
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["degraded"] is False
    assert data["focused_terminal"] is True
    assert data["terminal_handle"] == "term_open_1"
    calls = _read_calls(tmp_path / "shim-step-open")
    switch_call = next(call for call in calls if call["argv"][:2] == ["terminal", "switch"])
    argv = switch_call["argv"]
    assert argv[argv.index("--terminal") + 1] == "term_open_1"
    assert argv[argv.index("--environment") + 1] == "local"

    # 终端聚焦失败时降级打开 worktree
    _update_behavior(
        tmp_path / "shim-step-open",
        {
            "terminal_switch": {
                "__exit__": 1,
                "payload": {"ok": False, "error": {"code": "terminal_not_found", "message": "gone"}},
            }
        },
    )
    degraded = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-open", json={}
    )
    assert degraded.status_code == 200, degraded.text
    data = degraded.json()["data"]
    assert data["degraded"] is True
    assert data["focused_terminal"] is False
    assert any(item["argv"][1:3] == ["worktree", "activate"] for item in data["attempts"])

    # 无 terminal_handle 时先 worker-show 刷新，再聚焦
    shim_dir = tmp_path / "shim-step-refresh"
    _create_orca_profile(
        client,
        shim_dir,
        {
            "worker_show_sequence": [
                {
                    "ok": True,
                    "result": {
                        "dispatchId": "disp-refresh",
                        "state": "running",
                        "stage": "running",
                        "terminal": "term_refreshed",
                    },
                }
            ]
        },
        profile_id="zz-orca-refresh",
    )
    refresh_step = _create_step(
        client,
        run["id"],
        "step_refresh",
        metrics={
            "orca_dispatch_id": "disp-refresh",
            "orca_environment": "local",
        },
        agent_profile_id="zz-orca-refresh",
    )
    # 新 profile 带 orca_bin 优先；旧 profile 也有 orca_bin，按 id 排序 "zz-orca-refresh" < "zz-orca-test"
    refreshed = client.post(
        f"/api/v1/runs/{run['id']}/steps/{refresh_step['id']}/orca-open",
        json={"mode": "session"},
    )
    assert refreshed.status_code == 200, refreshed.text
    data = refreshed.json()["data"]
    assert data["terminal_handle"] == "term_refreshed"
    assert data["focused_terminal"] is True
    assert data["worker_show"]["ok"] is True
    calls = _read_calls(shim_dir)
    assert any(call["argv"][:2] == ["orchestration", "worker-show"] for call in calls)
    assert any(
        call["argv"][:2] == ["terminal", "switch"]
        and call["argv"][call["argv"].index("--terminal") + 1] == "term_refreshed"
        for call in calls
    )


def test_orca_open_mode_diff_and_errors(client, tmp_path):
    worktree = tmp_path / "wt-step-diff"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    run = _create_run_with_worktree(client, worktree, run_id="run_step_diff")
    _create_orca_profile(client, tmp_path / "shim-step-diff", {})
    step = _create_step(
        client,
        run["id"],
        "step_diff",
        metrics={"orca_dispatch_id": "disp-diff", "orca_environment": "local"},
    )
    response = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-open",
        json={"mode": "diff", "file": "src/a.py"},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["degraded"] is True
    assert data["mode"] == "diff"
    assert any(
        item["argv"][1:3] == ["file", "diff"] for item in data["attempts"]
    )
    calls = _read_calls(tmp_path / "shim-step-diff")
    diff_call = next(call for call in calls if call["argv"][:2] == ["file", "diff"])
    assert "src/a.py" in diff_call["argv"]

    bad_mode = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-open",
        json={"mode": "shell"},
    )
    assert bad_mode.status_code == 400
    assert bad_mode.json()["details"]["field"] == "mode"

    bad_file = client.post(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/orca-open",
        json={"mode": "diff", "file": "../../etc/passwd"},
    )
    assert bad_file.status_code == 400
    assert bad_file.json()["details"]["field"] == "file"

    missing_step = client.post(
        f"/api/v1/runs/{run['id']}/steps/step_missing/orca-open", json={}
    )
    assert missing_step.status_code == 404


# ---------------------------------------------------------------------------
# Serializer 规范化与 run 列表聚合
# ---------------------------------------------------------------------------


def test_serializers_normalize_orca_metrics_and_aggregate_run_fields(client, tmp_path):
    from app.db.serializers import normalize_step_metrics, serialize_step

    normalized = normalize_step_metrics(
        {
            "dispatch_id": "d1",
            "task_id": "t1",
            "run_id": "r1",
            "workspace": "w1",
            "orca_waiting_on_human": "true",
            "orca_wait_reason": "",
            "orca_wait_question": "   ",
            "orca_terminal_handle": "term_1",
        }
    )
    assert normalized["orca_dispatch_id"] == "d1"
    assert normalized["orca_task_id"] == "t1"
    assert normalized["orca_run_id"] == "r1"
    assert normalized["orca_workspace"] == "w1"
    assert normalized["orca_waiting_on_human"] is True
    assert normalized["orca_wait_reason"] is None
    assert normalized["orca_wait_question"] is None
    assert normalized["orca_terminal_handle"] == "term_1"
    # 原有字段保留
    assert normalized["dispatch_id"] == "d1"

    step_row = {
        "id": "step_x",
        "stage": "implement",
        "iteration": 1,
        "attempt": 1,
        "agent_profile_id": "p",
        "status": "SUCCEEDED",
        "metrics_json": json.dumps({"dispatch_id": "d1", "orca_waiting_on_human": True}),
    }
    serialized = serialize_step(step_row)
    assert serialized["metrics"]["orca_dispatch_id"] == "d1"

    worktree = tmp_path / "wt-list"
    run = _create_run_with_worktree(client, worktree, run_id="run_list_orca")
    step = _create_step(
        client,
        run["id"],
        "step_list",
        metrics={
            "disp": "ignored",
            "orca_dispatch_id": "disp-list",
            "orca_task_id": "task-list",
            "orca_run_id": "run-list",
            "orca_workspace": "ws-list",
            "orca_environment": "local",
            "orca_worker_state": "running",
            "orca_worker_stage": "running",
            "orca_waiting_on_human": True,
            "orca_wait_reason": "interactive prompt",
            "orca_wait_question": "请确认",
            "orca_terminal_handle": "term_list",
        },
    )
    listed = client.get("/api/v1/runs").json()["data"]["items"]
    item = next(entry for entry in listed if entry["id"] == run["id"])
    assert item["orca_waiting_on_human"] is True
    assert item["orca_session"]["dispatch_id"] == "disp-list"
    assert item["orca_session"]["run_id"] == "run-list"
    assert item["orca_session"]["worker_state"] == "running"
    assert item["orca_session"]["waiting_on_human"] is True
    assert item["orca_session"]["wait_question"] == "请确认"

    detail = client.get(f"/api/v1/runs/{run['id']}").json()["data"]
    assert detail["orca_waiting_on_human"] is True
    assert detail["orca_session"]["dispatch_id"] == "disp-list"
    detail_step = next(entry for entry in detail["steps"] if entry["id"] == step["id"])
    assert detail_step["metrics"]["orca_dispatch_id"] == "disp-list"
    assert detail_step["metrics"]["orca_wait_reason"] == "interactive prompt"


def test_step_logs_tail_returns_most_recent_lines(client, tmp_path):
    run = _create_run_with_worktree(client, tmp_path / "wt-logs", run_id="run_logs_tail")
    step = _create_step(client, run["id"], "step_logs_tail", status="SUCCEEDED")
    log_store = client.app.state.log_store
    for index in range(1, 6):
        log_store.append_line(run["id"], step["id"], f"line {index}")

    numbered = client.get(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/logs?from_seq=0&limit=2"
    ).json()["data"]
    assert [line["text"] for line in numbered["lines"]] == ["line 1", "line 2"]
    assert numbered["has_more"] is True

    tail = client.get(
        f"/api/v1/runs/{run['id']}/steps/{step['id']}/logs?tail=true&limit=2"
    ).json()["data"]
    assert [line["text"] for line in tail["lines"]] == ["line 4", "line 5"]
    assert tail["has_more"] is True
    assert tail["next_seq"] == 5


# ---------------------------------------------------------------------------
# orca_ops 模块级防御校验
# ---------------------------------------------------------------------------


def test_orca_ops_rejects_path_escape_and_unknown_binary(tmp_path):
    worktree = tmp_path / "wt-ops"
    worktree.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(Exception) as exc_info:
        asyncio.run(
            open_in_orca(
                "/nonexistent/orca",
                worktree_path=str(worktree),
                mode="diff",
                file="../outside.txt",
            )
        )
    assert getattr(exc_info.value, "http_status", None) == 400

    with pytest.raises(Exception):
        asyncio.run(
            send_orca_message(
                "/nonexistent/orca",
                dispatch_id="disp",
                message="   ",
            )
        )


def test_focus_or_open_step_with_missing_binary_returns_structured_error(tmp_path):
    worktree = tmp_path / "wt-focus"
    worktree.mkdir()

    with pytest.raises(Exception) as exc_info:
        asyncio.run(
            focus_or_open_step(
                str(tmp_path / "no-such-orca"),
                worktree_path=str(worktree),
                terminal_handle="term_none",
            )
        )
    exc = exc_info.value
    assert exc.http_status == 502
    assert exc.details["attempts"][0]["argv"][0] == "orca"
    assert exc.details["attempts"][0]["returncode"] == 127
