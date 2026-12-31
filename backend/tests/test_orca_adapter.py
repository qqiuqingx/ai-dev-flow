import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from app.adapters.agents import OrcaAdapter, build_adapter, parse_structured_output
from app.adapters.agents.orca import (
    OrcaAdapterError,
    has_orca_caller_identity,
    locate_orca_bin,
    orca_cli_env,
    resolve_orca_caller_handle,
)
from app.db.models import ImplementSummary
from app.engine.log_store import LogStore

SHIM_STRIPPED_KEYS = [
    "ORCA_AGENT_SESSION_ID",
    "ORCA_TERMINAL_HANDLE",
    "ORCA_STRUCTURED_SESSION",
    "ORCA_AGENT_SESSION_SPAWN_TOKEN",
]


@pytest.fixture(autouse=True)
def _isolate_orca_identity(monkeypatch):
    for key in SHIM_STRIPPED_KEYS:
        monkeypatch.delenv(key, raising=False)


class RecordingSink:
    def __init__(self):
        self.records = []

    def write(self, stream, text, level="info"):
        self.records.append((stream, level, text))

    @property
    def texts(self):
        return [item[2] for item in self.records]


SHIM_TEMPLATE = """#!{python}
import json
import os
import sys
from pathlib import Path

BEHAVIOR = Path({behavior!r})
STATE = Path({state!r})
CALLS = Path({calls!r})
STRIPPED = {stripped!r}


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def flag_value(args, name):
    if name in args:
        index = args.index(name)
        if index + 1 < len(args):
            return args[index + 1]
    return None


def emit(entry, default):
    if entry is None:
        entry = default
    if isinstance(entry, dict) and "__exit__" in entry:
        code = int(entry.get("__exit__", 0))
        stderr = entry.get("__stderr__") or ""
        payload = entry.get("payload")
        if stderr:
            print(stderr, file=sys.stderr)
        if payload is not None:
            print(json.dumps(payload, ensure_ascii=False))
        return code
    print(json.dumps(entry, ensure_ascii=False))
    return 0


def main():
    args = sys.argv[1:]
    behavior = load_json(BEHAVIOR, {{}})
    state = load_json(STATE, {{}})
    record = {{
        "argv": args,
        "env": {{key: os.environ.get(key) for key in STRIPPED}},
    }}
    spec_file = flag_value(args, "--spec-file")
    if spec_file:
        try:
            record["spec_content"] = Path(spec_file).read_text(encoding="utf-8")
        except OSError:
            record["spec_content"] = ""
    with CALLS.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\\n")

    if args and args[0] == "status":
        code = emit(
            behavior.get("status"),
            {{"ok": True, "result": {{"app": {{"running": True}}, "runtime": {{"state": "ready"}}}}}},
        )
        STATE.write_text(json.dumps(state), encoding="utf-8")
        return code

    if args[:2] == ["worktree", "ps"]:
        code = emit(
            behavior.get("worktree_ps"),
            {{"ok": True, "result": {{"worktrees": []}}}},
        )
        STATE.write_text(json.dumps(state), encoding="utf-8")
        return code

    if args[:2] == ["worktree", "activate"]:
        return emit(behavior.get("worktree_activate"), {{"ok": True, "result": {{"activated": True}}}})
    if args[:2] == ["repo", "add"]:
        return emit(
            behavior.get("repo_add"),
            {{"ok": True, "result": {{"repo": {{"path": flag_value(args, "--path")}}}}}},
        )
    if args[:2] == ["file", "open-changed"]:
        return emit(behavior.get("file_open_changed"), {{"ok": True, "result": {{"opened": True}}}})
    if args[:2] == ["file", "diff"]:
        return emit(behavior.get("file_diff"), {{"ok": True, "result": {{"opened": True}}}})
    if args[:2] == ["file", "open"]:
        return emit(behavior.get("file_open"), {{"ok": True, "result": {{"opened": True}}}})
    if args[:2] == ["terminal", "switch"]:
        return emit(behavior.get("terminal_switch"), {{"ok": True, "result": {{"focus": {{"navigated": True}}}}}})

    if args and args[0] == "orchestration":
        command = args[1] if len(args) > 1 else ""
        if command == "worker-start":
            if behavior.get("output_json") is not None and spec_file:
                workspace = Path(spec_file).resolve().parent.parent
                flow_dir = workspace / ".ai-dev-flow"
                flow_dir.mkdir(parents=True, exist_ok=True)
                (flow_dir / "step_output.json").write_text(
                    json.dumps(behavior["output_json"], ensure_ascii=False),
                    encoding="utf-8",
                )
            code = emit(
                behavior.get("worker_start"),
                {{
                    "ok": True,
                    "result": {{
                        "dispatchId": "disp-default",
                        "taskId": "task-default",
                        "runId": "run-default",
                        "workspace": "ws-default",
                        "state": "ready",
                    }},
                }},
            )
            STATE.write_text(json.dumps(state), encoding="utf-8")
            return code
        if command == "worker-read":
            sequence = behavior.get("worker_read_sequence") or [
                {{"ok": True, "result": {{"source": "transcript", "cursor": None, "transcript": {{"messages": []}}, "terminal": {{"tail": []}}}}}}
            ]
            index = int(state.get("read_index", 0))
            entry = sequence[min(index, len(sequence) - 1)]
            state["read_index"] = index + 1
            STATE.write_text(json.dumps(state), encoding="utf-8")
            return emit(entry, {{}})
        if command == "worker-show":
            sequence = behavior.get("worker_show_sequence") or [
                {{"ok": True, "result": {{"state": "succeeded", "stage": "settled"}}}}
            ]
            index = int(state.get("show_index", 0))
            entry = sequence[min(index, len(sequence) - 1)]
            state["show_index"] = index + 1
            STATE.write_text(json.dumps(state), encoding="utf-8")
            return emit(entry, {{}})
        if command == "worker-stop":
            code = emit(
                behavior.get("worker_stop"),
                {{"ok": True, "result": {{"dispatchId": flag_value(args, "--dispatch")}}}},
            )
            STATE.write_text(json.dumps(state), encoding="utf-8")
            return code
        if command == "send":
            return emit(
                behavior.get("worker_send"),
                {{"ok": True, "result": {{"messages": [{{"id": "msg-default"}}]}}}},
            )
        if command == "reply":
            return emit(
                behavior.get("worker_reply"),
                {{"ok": True, "result": {{"message": {{"id": flag_value(args, "--id")}}}}}},
            )

    print(f"unsupported fake orca args: {{args}}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
"""


def _make_orca_shim(tmp_path: Path, behavior: dict) -> Path:
    behavior_path = tmp_path / "orca_behavior.json"
    state_path = tmp_path / "orca_state.json"
    calls_path = tmp_path / "orca_calls.jsonl"
    behavior_path.write_text(json.dumps(behavior, ensure_ascii=False), encoding="utf-8")
    state_path.write_text("{}\n", encoding="utf-8")
    calls_path.write_text("", encoding="utf-8")
    script_path = tmp_path / "fake_orca.py"
    script_path.write_text(
        SHIM_TEMPLATE.format(
            python=sys.executable,
            behavior=str(behavior_path),
            state=str(state_path),
            calls=str(calls_path),
            stripped=SHIM_STRIPPED_KEYS,
        ),
        encoding="utf-8",
    )
    script_path.chmod(0o755)
    return script_path


def _update_behavior(tmp_path: Path, behavior: dict) -> None:
    (tmp_path / "orca_behavior.json").write_text(
        json.dumps(behavior, ensure_ascii=False), encoding="utf-8"
    )


def _read_calls(tmp_path: Path):
    calls_path = tmp_path / "orca_calls.jsonl"
    if not calls_path.exists():
        return []
    return [
        json.loads(line)
        for line in calls_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _reset_state(tmp_path: Path) -> None:
    (tmp_path / "orca_state.json").write_text("{}\n", encoding="utf-8")


def test_auto_worktree_ancestor_matching_prefers_deepest_and_address(tmp_path):
    root = tmp_path / "repo"
    packages = root / "packages"
    workspace = packages / "app"
    workspace.mkdir(parents=True)
    other_workspace = root / "other"
    other_workspace.mkdir(parents=True)

    shim = _make_orca_shim(
        tmp_path,
        {
            "worktree_ps": {
                "ok": True,
                "result": {
                    "worktrees": [
                        {
                            "path": str(tmp_path / "unrelated"),
                            "address": {"worktree": "id:unrelated"},
                        },
                        {
                            "path": str(root),
                            "address": {"worktree": "id:root::" + str(root)},
                        },
                        {
                            "path": str(packages),
                        },
                    ]
                },
            }
        },
    )
    adapter = OrcaAdapter({"orca_bin": str(shim), "agent": "claude"})
    env = orca_cli_env()

    selector = asyncio.run(
        adapter._resolve_worktree_selector(str(shim), "local", workspace, env)
    )
    assert selector == f"path:{packages}"

    selector_from_address = asyncio.run(
        adapter._resolve_worktree_selector(str(shim), "local", other_workspace, env)
    )
    assert selector_from_address == f"id:root::{root}"

    missing = tmp_path / "outside" / "dir"
    missing.mkdir(parents=True)
    with pytest.raises(OrcaAdapterError) as exc_info:
        asyncio.run(adapter._resolve_worktree_selector(str(shim), "local", missing, env))
    assert "未找到包含工作目录" in str(exc_info.value)


def test_orca_adapter_full_lifecycle_streams_logs_and_extracts_structured_output(
    tmp_path, monkeypatch
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    shim = _make_orca_shim(
        tmp_path,
        {
            "worktree_ps": {
                "ok": True,
                "result": {
                    "worktrees": [
                        {
                            "path": str(workspace),
                            "address": {"worktree": "id:wt1"},
                        }
                    ]
                },
            },
            "worker_start": {
                "ok": True,
                "result": {
                    "dispatchId": "disp-123",
                    "taskId": "task-123",
                    "runId": "run-123",
                    "workspace": "ws-123",
                    "state": "ready",
                },
            },
            "worker_read_sequence": [
                {
                    "ok": True,
                    "result": {
                        "source": "transcript",
                        "cursor": "cursor-1",
                        "transcript": {
                            "messages": [
                                {
                                    "id": "m1",
                                    "role": "assistant",
                                    "blocks": [{"type": "text", "text": "Hello "}],
                                },
                                {
                                    "id": "m2",
                                    "role": "reasoning",
                                    "blocks": [
                                        {"type": "text", "text": "thinking hard"}
                                    ],
                                },
                            ]
                        },
                        "terminal": {"tail": []},
                    },
                },
                {
                    "ok": True,
                    "result": {
                        "source": "transcript",
                        "cursor": "cursor-2",
                        "transcript": {
                            "messages": [
                                {
                                    "id": "m1",
                                    "role": "assistant",
                                    "blocks": [{"type": "text", "text": "Hello "}],
                                },
                                {
                                    "id": "m3",
                                    "role": "assistant",
                                    "blocks": [{"type": "text", "text": "world"}],
                                },
                                {
                                    "id": "m4",
                                    "role": "assistant",
                                    "blocks": [
                                        {
                                            "type": "tool-call",
                                            "name": "Read",
                                            "input": {"file_path": "src/feature.py"},
                                        }
                                    ],
                                },
                                {
                                    "id": "m5",
                                    "role": "tool",
                                    "blocks": [
                                        {
                                            "type": "tool-result",
                                            "output": "boom",
                                            "isError": True,
                                        }
                                    ],
                                },
                            ]
                        },
                        "terminal": {"tail": []},
                    },
                },
                {
                    "ok": True,
                    "result": {
                        "source": "transcript",
                        "cursor": "cursor-2",
                        "transcript": {
                            "messages": [
                                {
                                    "id": "m3",
                                    "role": "assistant",
                                    "blocks": [{"type": "text", "text": "world"}],
                                }
                            ]
                        },
                        "terminal": {"tail": []},
                    },
                },
            ],
            "worker_show_sequence": [
                {
                    "ok": True,
                    "result": {
                        "dispatchId": "disp-123",
                        "state": "running",
                        "stage": "running",
                    },
                },
                {
                    "ok": True,
                    "result": {
                        "dispatchId": "disp-123",
                        "state": "succeeded",
                        "stage": "settled",
                    },
                },
            ],
            "output_json": {
                "summary": "done",
                "notes": ["ok"],
                "files_changed": ["src/feature.py"],
            },
        },
    )

    for key in SHIM_STRIPPED_KEYS:
        monkeypatch.setenv(key, "kept-for-orca-cli")

    log_store = LogStore(tmp_path / "logs")
    writer = log_store.get_writer("run_1", "step_0001")
    adapter = OrcaAdapter(
        {
            "orca_bin": str(shim),
            "agent": "claude",
            "model": "claude-sonnet-5-6",
            "effort": "high",
            "environment": "local",
            "on": "remote-paired",
            "worktree": "",
            "keep_open": True,
            "poll_interval_sec": 0.05,
            "timeout_sec": 10,
            "caller_handle": "ai-dev-flow",
        }
    )

    async def _run():
        return await adapter.run(
            prompt="实现 src/feature.py\n详情略",
            workspace_dir=workspace,
            output_schema={"type": "object"},
            log_sink=writer,
            timeout_sec=10,
            cancel_event=asyncio.Event(),
        )

    result = asyncio.run(_run())
    assert result.ok is True
    assert result.exit_code == 0
    assert result.output_text == "Hello world"
    assert result.metadata["dispatch_id"] == "disp-123"

    parsed, error = parse_structured_output(workspace, result.output_text, ImplementSummary)
    assert error is None
    assert parsed is not None and parsed.summary == "done"

    log_records = log_store.read_lines("run_1", "step_0001", limit=200)["lines"]
    stdout_text = " ".join(
        item["text"] for item in log_records if item["stream"] == "stdout"
    )
    stderr_text = " ".join(
        item["text"] for item in log_records if item["stream"] == "stderr"
    )
    system_text = " ".join(
        item["text"] for item in log_records if item["stream"] == "system"
    )
    assert "Hello" in stdout_text and "world" in stdout_text
    assert stdout_text.count("Hello") == 1  # 同一 message id 不重复输出
    assert "[thinking] thinking hard" in stderr_text
    assert "[tool error] boom" in stderr_text
    assert any(
        item["stream"] == "stderr" and item["level"] == "error"
        for item in log_records
    )
    assert "[tool] Read" in system_text
    assert "dispatchId=disp-123" in system_text
    assert "taskId=task-123" in system_text
    assert "runId=run-123" in system_text
    assert "workspace=ws-123" in system_text

    calls = _read_calls(tmp_path)
    start_call = next(
        call
        for call in calls
        if call["argv"][:2] == ["orchestration", "worker-start"]
    )
    argv = start_call["argv"]
    assert "--environment" in argv and argv[argv.index("--environment") + 1] == "local"
    # 旧占位 caller_handle 视为未配置：不传 --from，由 orca CLI 从注入环境识别调用者
    assert "--from" not in argv
    assert "--worktree" in argv and argv[argv.index("--worktree") + 1] == "id:wt1"
    assert "--agent" in argv and argv[argv.index("--agent") + 1] == "claude"
    assert "--model" in argv and argv[argv.index("--model") + 1] == "claude-sonnet-5-6"
    assert "--effort" in argv and argv[argv.index("--effort") + 1] == "high"
    assert "--on" in argv and argv[argv.index("--on") + 1] == "remote-paired"
    assert "--keep-open" in argv
    assert "--json" in argv
    # 调用者身份变量必须原样传给 orca CLI，供其识别当前 Orca 终端/会话
    assert all(
        value == "kept-for-orca-cli" for value in start_call["env"].values()
    )

    spec_content = start_call["spec_content"]
    assert str(workspace) in spec_content
    assert str(workspace / ".ai-dev-flow" / "step_output.json") in spec_content
    assert "实现 src/feature.py" in spec_content

    read_calls = [call for call in calls if call["argv"][:2] == ["orchestration", "worker-read"]]
    assert read_calls[0]["argv"].count("--cursor") == 0
    assert "--cursor" in read_calls[1]["argv"]
    assert read_calls[1]["argv"][read_calls[1]["argv"].index("--cursor") + 1] == "cursor-1"
    assert "--limit" in read_calls[0]["argv"]


def test_orca_adapter_failed_worker_state_returns_not_ok(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    shim = _make_orca_shim(
        tmp_path,
        {
            "worktree_ps": {
                "ok": True,
                "result": {
                    "worktrees": [{"path": str(workspace), "address": {"worktree": "id:wt-f"}}]
                },
            },
            "worker_start": {
                "ok": True,
                "result": {
                    "dispatchId": "disp-fail",
                    "taskId": "task-fail",
                    "runId": "run-fail",
                    "workspace": "ws-fail",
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
                        "dispatchId": "disp-fail",
                        "state": "failed",
                        "stage": "settled",
                        "lastError": "worker blew up",
                    },
                }
            ],
        },
    )
    adapter = OrcaAdapter(
        {
            "orca_bin": str(shim),
            "agent": "codex",
            "worktree": "id:wt-f",
            "poll_interval_sec": 0.05,
            "timeout_sec": 5,
            "caller_handle": "custom-caller",
        }
    )
    sink = RecordingSink()

    async def _run():
        return await adapter.run(
            prompt="do something",
            workspace_dir=workspace,
            output_schema=None,
            log_sink=sink,
            timeout_sec=5,
            cancel_event=asyncio.Event(),
        )

    result = asyncio.run(_run())
    assert result.ok is False
    assert result.exit_code == 1
    assert "worker blew up" in result.message
    assert any("worker blew up" in text for text in sink.texts)


def test_orca_adapter_cancellation_calls_worker_stop(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    shim = _make_orca_shim(
        tmp_path,
        {
            "worker_start": {
                "ok": True,
                "result": {
                    "dispatchId": "disp-cancel",
                    "taskId": "task-cancel",
                    "runId": "run-cancel",
                    "workspace": "ws-cancel",
                },
            },
            "worker_read_sequence": [
                {
                    "ok": True,
                    "result": {
                        "source": "transcript",
                        "cursor": "c1",
                        "transcript": {
                            "messages": [
                                {
                                    "id": "m1",
                                    "role": "assistant",
                                    "blocks": [{"type": "text", "text": "partial output"}],
                                }
                            ]
                        },
                        "terminal": {"tail": []},
                    },
                }
            ],
            "worker_show_sequence": [
                {
                    "ok": True,
                    "result": {
                        "dispatchId": "disp-cancel",
                        "state": "running",
                        "stage": "running",
                    },
                }
            ],
        },
    )
    adapter = OrcaAdapter(
        {
            "orca_bin": str(shim),
            "agent": "claude",
            "worktree": "id:wt-cancel",
            "poll_interval_sec": 0.2,
            "timeout_sec": 30,
            "caller_handle": "custom-caller",
        }
    )
    sink = RecordingSink()

    async def _flow():
        cancel_event = asyncio.Event()
        task = asyncio.ensure_future(
            adapter.run(
                prompt="cancel me",
                workspace_dir=workspace,
                output_schema=None,
                log_sink=sink,
                timeout_sec=30,
                cancel_event=cancel_event,
            )
        )
        for _ in range(100):
            if "partial output" in sink.texts:
                break
            await asyncio.sleep(0.02)
        cancel_event.set()
        return await task

    result = asyncio.run(_flow())
    assert result.ok is False
    assert result.cancelled is True
    assert result.exit_code == -1
    assert result.output_text == "partial output"
    calls = _read_calls(tmp_path)
    stop_calls = [
        call for call in calls if call["argv"][:2] == ["orchestration", "worker-stop"]
    ]
    assert len(stop_calls) == 1
    stop_argv = stop_calls[0]["argv"]
    assert "--dispatch" in stop_argv
    assert stop_argv[stop_argv.index("--dispatch") + 1] == "disp-cancel"
    assert "--environment" in stop_argv


def test_orca_adapter_registry_and_binary_lookup(tmp_path, monkeypatch):
    shim = _make_orca_shim(tmp_path, {})
    adapter = build_adapter("orca", {"orca_bin": str(shim), "agent": "claude"})
    assert isinstance(adapter, OrcaAdapter)

    assert locate_orca_bin({"orca_bin": str(shim)}) == str(shim)
    monkeypatch.setenv("ORCA_CLI_COMMAND", str(shim))
    assert locate_orca_bin({}) == str(shim)

    monkeypatch.setenv("ORCA_AGENT_SESSION_ID", "s1")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "h1")
    monkeypatch.setenv("ORCA_STRUCTURED_SESSION", "ss")
    monkeypatch.setenv("ORCA_AGENT_SESSION_SPAWN_TOKEN", "tok")
    env = orca_cli_env()
    for key in SHIM_STRIPPED_KEYS:
        assert env.get(key) is not None


def test_orca_caller_identity_resolution(monkeypatch):
    assert resolve_orca_caller_handle({"caller_handle": "custom-caller"}) == "custom-caller"
    # 旧占位值视为未配置，交给 CLI 从环境自动识别
    assert resolve_orca_caller_handle({"caller_handle": "ai-dev-flow"}) == ""
    assert resolve_orca_caller_handle({}) == ""
    assert has_orca_caller_identity({}) is False
    assert has_orca_caller_identity({"ORCA_TERMINAL_HANDLE": "term_x"}) is True
    assert has_orca_caller_identity({"ORCA_AGENT_SESSION_ID": "sess_x"}) is True
    monkeypatch.delenv("ORCA_AGENT_SESSION_ID", raising=False)
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    assert has_orca_caller_identity() is False


def test_orca_adapter_requires_caller_identity(tmp_path):
    shim = _make_orca_shim(tmp_path, {})
    adapter = OrcaAdapter(
        {
            "orca_bin": str(shim),
            "agent": "claude",
            "worktree": "id:wt1",
            "poll_interval_sec": 0.05,
            "timeout_sec": 5,
        }
    )
    sink = RecordingSink()

    async def _run():
        return await adapter.run(
            prompt="do something",
            workspace_dir=tmp_path,
            output_schema=None,
            log_sink=sink,
            timeout_sec=5,
            cancel_event=asyncio.Event(),
        )

    result = asyncio.run(_run())
    assert result.ok is False
    assert result.exit_code == -2
    assert "Orca 调用者身份" in result.message
    assert any("Orca 调用者身份" in text for text in sink.texts)
    assert _read_calls(tmp_path) == []


def test_orca_adapter_passes_explicit_caller_handle(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    shim = _make_orca_shim(tmp_path, {})
    adapter = OrcaAdapter(
        {
            "orca_bin": str(shim),
            "agent": "claude",
            "worktree": "id:wt1",
            "poll_interval_sec": 0.05,
            "timeout_sec": 5,
            "caller_handle": "custom-caller",
        }
    )
    sink = RecordingSink()

    async def _run():
        return await adapter.run(
            prompt="do something",
            workspace_dir=workspace,
            output_schema=None,
            log_sink=sink,
            timeout_sec=5,
            cancel_event=asyncio.Event(),
        )

    result = asyncio.run(_run())
    assert result.ok is True
    calls = _read_calls(tmp_path)
    start_call = next(
        call for call in calls if call["argv"][:2] == ["orchestration", "worker-start"]
    )
    argv = start_call["argv"]
    assert "--from" in argv
    assert argv[argv.index("--from") + 1] == "custom-caller"


def test_orca_profiles_crud_validation_and_test_endpoint(client, tmp_path):
    # 默认种子：CLI 权限参数与 Orca 默认 Profile
    profiles = client.get("/api/v1/agent-profiles").json()["data"]["items"]
    by_id = {item["id"]: item for item in profiles}
    assert by_id["codex-cli"]["config"]["command"] == [
        "codex",
        "exec",
        "--full-auto",
        "--json",
    ]
    assert by_id["claude-cli"]["config"]["command"] == [
        "claude",
        "-p",
        "--dangerously-skip-permissions",
        "--output-format",
        "stream-json",
        "--verbose",
    ]
    assert by_id["agy-cli"]["config"]["command"] == [
        "agy",
        "--dangerously-skip-permissions",
        "--output-format",
        "stream-json",
        "-p",
        "{prompt}",
    ]
    assert by_id["agy-cli"]["config"]["stdin_mode"] == "none"
    assert by_id["orca-claude"]["adapter_type"] == "orca"
    assert by_id["orca-codex"]["adapter_type"] == "orca"

    valid_payload = {
        "id": "orca-custom",
        "name": "Orca Custom",
        "adapter_type": "orca",
        "supported_stages": ["decompose", "implement", "review"],
        "config": {
            "agent": "opencode2",
            "model": "anthropic/claude-sonnet-5-6",
            "effort": "medium",
            "environment": "staging",
            "on": "remote-1",
            "worktree": "path:/tmp/work",
            "keep_open": True,
            "poll_interval_sec": 0.5,
            "timeout_sec": 600,
            "caller_handle": "custom-caller",
        },
        "enabled": True,
    }
    created = client.post("/api/v1/agent-profiles", json=valid_payload)
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    assert data["adapter_type"] == "orca"
    assert data["config"]["agent"] == "opencode2"
    assert data["config"]["keep_open"] is True
    assert data["config"]["poll_interval_sec"] == 0.5

    defaults_created = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "orca-defaults",
            "name": "Orca Defaults",
            "adapter_type": "orca",
            "supported_stages": ["implement"],
            "config": {"agent": "claude"},
        },
    )
    assert defaults_created.status_code == 201, defaults_created.text
    defaults_config = defaults_created.json()["data"]["config"]
    assert defaults_config["environment"] == "local"
    assert defaults_config["keep_open"] is False
    assert defaults_config["poll_interval_sec"] == 2.0
    assert defaults_config["timeout_sec"] == 1800
    assert defaults_config["caller_handle"] == ""
    assert defaults_config["model"] == ""
    assert defaults_config["effort"] == ""

    missing_agent = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "orca-bad-agent",
            "name": "Bad",
            "adapter_type": "orca",
            "supported_stages": ["implement"],
            "config": {"agent": "   "},
        },
    )
    assert missing_agent.status_code == 400
    assert missing_agent.json()["details"]["field"] == "config.agent"

    bad_effort = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "orca-bad-effort",
            "name": "Bad Effort",
            "adapter_type": "orca",
            "supported_stages": ["implement"],
            "config": {"agent": "claude", "effort": "extreme"},
        },
    )
    assert bad_effort.status_code == 400
    assert bad_effort.json()["details"]["field"] == "config.effort"

    low_poll = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "orca-bad-poll",
            "name": "Bad Poll",
            "adapter_type": "orca",
            "supported_stages": ["implement"],
            "config": {"agent": "claude", "poll_interval_sec": 0.1},
        },
    )
    assert low_poll.status_code == 400
    assert low_poll.json()["details"]["field"] == "config.poll_interval_sec"

    zero_timeout = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "orca-bad-timeout",
            "name": "Bad Timeout",
            "adapter_type": "orca",
            "supported_stages": ["implement"],
            "config": {"agent": "claude", "timeout_sec": 0},
        },
    )
    assert zero_timeout.status_code == 400
    assert zero_timeout.json()["details"]["field"] == "config.timeout_sec"

    updated = client.put(
        "/api/v1/agent-profiles/orca-custom",
        json={
            "config": {
                "agent": "codex",
                "model": "gpt-5",
                "effort": "medium",
                "environment": "staging",
                "worktree": "",
            }
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["config"]["agent"] == "codex"
    assert updated.json()["data"]["config"]["effort"] == "medium"
    assert updated.json()["data"]["config"]["worktree"] == ""
    assert updated.json()["data"]["config"]["environment"] == "staging"

    # test 接口：通过 fake orca 验证 status --environment <env> --json
    shim = _make_orca_shim(
        tmp_path,
        {
            "status": {
                "ok": True,
                "result": {"app": {"running": True}, "runtime": {"state": "ready"}},
            }
        },
    )
    tested = client.post(
        "/api/v1/agent-profiles",
        json={
            "id": "orca-test",
            "name": "Orca Test",
            "adapter_type": "orca",
            "supported_stages": ["decompose"],
            "config": {"agent": "claude", "orca_bin": str(shim), "environment": "local"},
        },
    )
    assert tested.status_code == 201, tested.text
    test_resp = client.post("/api/v1/agent-profiles/orca-test/test", json={})
    assert test_resp.status_code == 200, test_resp.text
    test_data = test_resp.json()["data"]
    assert test_data["ok"] is True
    assert test_data["adapter_type"] == "orca"
    assert "Orca" in test_data["message"]
    calls = _read_calls(tmp_path)
    status_call = next(call for call in calls if call["argv"][:1] == ["status"])
    assert status_call["argv"] == ["status", "--environment", "local", "--json"]

    shim_fail_dir = tmp_path / "fail"
    shim_fail_dir.mkdir()
    shim_fail = _make_orca_shim(
        shim_fail_dir,
        {
            "status": {
                "ok": True,
                "result": {"app": {"running": False}, "runtime": {"state": "stopped"}},
            }
        },
    )
    client.put(
        "/api/v1/agent-profiles/orca-test",
        json={"config": {"agent": "claude", "orca_bin": str(shim_fail)}},
    )
    test_fail = client.post("/api/v1/agent-profiles/orca-test/test", json={})
    assert test_fail.status_code == 200
    assert test_fail.json()["data"]["ok"] is False
    assert "未运行" in test_fail.json()["data"]["message"]
