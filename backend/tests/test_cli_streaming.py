import asyncio
import json
import sys
from pathlib import Path

from app.adapters.agents import CLIAdapter


class RecordingSink:
    def __init__(self):
        self.records = []

    def write(self, stream, text, level="info"):
        self.records.append((stream, level, text))

    @property
    def texts(self):
        return [item[2] for item in self.records]

    def by_stream(self, stream):
        return [item[2] for item in self.records if item[0] == stream]


def _run_adapter(adapter, prompt, workspace, sink, timeout=30):
    async def _coro():
        return await adapter.run(
            prompt=prompt,
            workspace_dir=workspace,
            output_schema=None,
            log_sink=sink,
            timeout_sec=timeout,
            cancel_event=asyncio.Event(),
        )

    return asyncio.run(_coro())


def _write_script(tmp_path: Path, name: str, lines: list) -> Path:
    script = tmp_path / name
    payload = "\n".join(lines)
    script.write_text(payload, encoding="utf-8")
    return script


def _ndjson_script(tmp_path: Path, name: str, events: list) -> Path:
    body = [
        "# -*- coding: utf-8 -*-",
        "import json, sys",
        "events = " + repr(events),
        "for event in events:",
        "    print(json.dumps(event, ensure_ascii=False), flush=True)",
    ]
    return _write_script(tmp_path, name, body)


def test_agy_stream_json_realtime_normalization_and_tokens(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = [
        {
            "event": "init",
            "conversation_id": "conv-1",
            "init": {"cwd": str(workspace), "permission_mode": "bypass"},
        },
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "step_type": "tool",
                "state": "ACTIVE",
                "tool_name": "read_file",
                "tool_info": {
                    "name": "read_file",
                    "parameters": {"path": "src/feature.py"},
                },
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "step_type": "tool",
                "state": "DONE",
                "tool_name": "read_file",
                "duration_seconds": 0.5,
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_index": 2,
                "step_type": "tool",
                "state": "DONE",
                "tool_name": "run_shell",
                "duration_seconds": 1.2,
                "tool_info": {"name": "run_shell", "error": "command failed"},
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_type": "agent_response",
                "state": "ACTIVE",
                "text_delta": "你好，",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_type": "agent_response",
                "state": "ACTIVE",
                "text_delta": "世界\n第二",
                "thinking": "分析中",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_type": "agent_response",
                "state": "ACTIVE",
                "text_delta": "行",
            },
        },
        {
            "event": "result",
            "result": {
                "status": "success",
                "response": '{"summary": "stream-json result", "subtasks": []}',
                "duration_seconds": 5.1,
                "usage": {"total_tokens": 321},
            },
        },
    ]
    script = _ndjson_script(tmp_path, "agy_agent.py", events)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == '{"summary": "stream-json result", "subtasks": []}'
    assert result.tokens == 321

    assert any("[tool] read_file" in text and "src/feature.py" in text for text in sink.texts)
    assert "[tool done] read_file (0.5s)" in sink.texts
    assert "[tool done] run_shell (1.2s)" in sink.texts
    assert any(
        stream == "stderr" and level == "error" and "run_shell" in text
        for stream, level, text in sink.records
    )
    assert any(
        stream == "stderr" and "[thinking] 分析中" in text
        for stream, _level, text in sink.records
    )
    # 文本 delta 按换行聚合成行，且末尾残留缓冲在流结束时 flush
    assert sink.by_stream("stdout") == ["你好，世界", "第二行"]
    # NDJSON 外壳不能混入最终输出
    assert "step_update" not in result.output_text


def test_claude_stream_json_events_and_dedup(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = [
        {"type": "system", "subtype": "init", "model": "claude-x", "cwd": str(workspace)},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "先看代码"},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Read",
                        "input": {"file_path": "src/feature.py"},
                    },
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "is_error": True,
                        "content": "permission denied",
                    }
                ]
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Hello "},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "world\nNext"},
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "text", "text": "Hello world\nNext"}]
            },
        },
        {
            "type": "result",
            "subtype": "success",
            "result": "final answer",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    ]
    script = _ndjson_script(tmp_path, "claude_agent.py", events)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == "final answer"
    assert result.tokens == 15

    assert any(text.startswith("[init] model=claude-x") for text in sink.texts)
    assert any("[tool] Read" in text and "src/feature.py" in text for text in sink.texts)
    assert any(
        stream == "stderr" and "[thinking] 先看代码" in text
        for stream, _level, text in sink.records
    )
    assert any(
        stream == "stderr" and level == "error" and "[tool error] Read" in text and "permission denied" in text
        for stream, level, text in sink.records
    )
    stdout_lines = sink.by_stream("stdout")
    assert stdout_lines == ["Hello world", "Next"]
    # assistant 全量消息与 stream_event 增量不应重复输出
    assert stdout_lines.count("Hello world") == 1


def test_codex_jsonl_events_and_tokens(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = [
        {"type": "thread.started", "thread_id": "thread-1"},
        {"type": "turn.started"},
        {
            "type": "item.started",
            "item": {"type": "command_execution", "command": "npm test"},
        },
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "npm test",
                "exit_code": 1,
                "aggregated_output": "1 test failed",
            },
        },
        {
            "type": "item.completed",
            "item": {
                "type": "mcp_tool_call",
                "server": "jira",
                "tool": "search",
                "arguments": {"q": "PROJ-1"},
            },
        },
        {
            "type": "item.completed",
            "item": {
                "type": "file_change",
                "changes": [{"path": "src/feature.py"}],
            },
        },
        {
            "type": "item.completed",
            "item": {"type": "reasoning", "text": "deep thought"},
        },
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "codex final answer"},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 100, "output_tokens": 50},
        },
    ]
    script = _ndjson_script(tmp_path, "codex_agent.py", events)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == "codex final answer"
    assert result.tokens == 150

    assert "[thread] id=thread-1" in sink.texts
    assert any("[tool] shell" in text and "npm test" in text for text in sink.texts)
    assert "[tool done] shell (exit_code=1)" in sink.texts
    assert any(
        stream == "stderr" and level == "error" and "1 test failed" in text
        for stream, level, text in sink.records
    )
    assert any("jira.search" in text for text in sink.texts)
    assert "[tool done] file_change (src/feature.py)" in sink.texts
    assert any(
        stream == "stderr" and "[thinking] deep thought" in text
        for stream, _level, text in sink.records
    )
    assert sink.by_stream("stdout") == ["codex final answer"]


def test_auto_falls_back_to_raw_for_plain_text(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = _write_script(
        tmp_path,
        "raw_agent.py",
        [
            "print('plain line 1', flush=True)",
            "print('{\"event\":\"init\"}', flush=True)",
            "print('plain line 3', flush=True)",
        ],
    )
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "stream_format": "auto",
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == (
        "plain line 1\n"
        '{"event":"init"}\n'
        "plain line 3\n"
    )
    assert sink.by_stream("stdout") == [
        "plain line 1",
        '{"event":"init"}',
        "plain line 3",
    ]


def test_large_json_line_does_not_break_stream(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    huge_text = "x" * (1024 * 1024)
    events = [
        {
            "event": "result",
            "result": {
                "status": "success",
                "response": huge_text,
                "usage": {"total_tokens": 12},
            },
        }
    ]
    script = _ndjson_script(tmp_path, "large_agent.py", events)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert len(result.output_text) == len(huge_text)
    assert result.tokens == 12
    assert not any("超长行异常" in text for text in sink.texts)


def test_startup_log_redacts_long_prompt(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = _write_script(
        tmp_path,
        "echo_agent.py",
        ["import sys", "print('ok:', len(sys.argv[1]) > 0, flush=True)"],
    )
    prompt = "SECRET_PROMPT_BODY " + ("需求描述" * 300)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script), "{prompt}"],
            "stdin_mode": "none",
            "stream_format": "raw",
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, prompt, workspace, sink)
    assert result.ok is True
    startup_logs = [text for text in sink.texts if text.startswith("启动 CLI Agent")]
    assert startup_logs
    assert f"<prompt: {len(prompt)} chars>" in startup_logs[0]
    assert "SECRET_PROMPT_BODY" not in startup_logs[0]
    assert "需求描述" not in startup_logs[0]
    assert "ok: True" in result.output_text


def test_explicit_stream_format_claude_and_result_conflict(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = [
        {
            "type": "result",
            "subtype": "success",
            "result": "explicit result",
            "usage": {"total_tokens": 7},
        }
    ]
    script = _ndjson_script(tmp_path, "explicit_agent.py", events)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "stream_format": "claude-stream-json",
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == "explicit result"
    assert result.tokens == 7

def test_cross_chunk_multibyte_utf8_decoding(tmp_path, monkeypatch):
    import app.adapters.agents.cli as cli_module

    monkeypatch.setattr(cli_module, "STREAM_READ_CHUNK", 4096)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    response = "中文测试数据" * 6000
    line = (
        '{"event": "result", "result": {"status": "success", "response": "'
        + response
        + '", "usage": {"total_tokens": 9}}}\n'
    ).encode("utf-8")
    assert len(line) > 4096 * 3
    script = _write_script(
        tmp_path,
        "utf8_agent.py",
        [
            "# -*- coding: utf-8 -*-",
            "import sys",
            "data = " + repr(line),
            "sys.stdout.buffer.write(data)",
            "sys.stdout.buffer.flush()",
        ],
    )
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == response
    assert "\ufffd" not in result.output_text
    assert result.tokens == 9


def test_leading_blank_lines_do_not_trigger_raw_fallback(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = [
        {"event": "result", "result": {"status": "success", "response": "parsed ok"}},
    ]
    body = [
        "# -*- coding: utf-8 -*-",
        "import json, sys",
        "print('', flush=True)",
        "print('   ', flush=True)",
        "events = " + repr(events),
        "for event in events:",
        "    print(json.dumps(event, ensure_ascii=False), flush=True)",
    ]
    script = _write_script(tmp_path, "blank_prefix_agent.py", body)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == "parsed ok"
    assert sink.by_stream("stdout") == []


def test_leading_blank_lines_flushed_on_raw_fallback(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    body = [
        "# -*- coding: utf-8 -*-",
        "print('', flush=True)",
        "print('plain output', flush=True)",
    ]
    script = _write_script(tmp_path, "blank_raw_agent.py", body)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == "\nplain output\n"
    assert sink.by_stream("stdout") == ["", "plain output"]


def test_codex_agent_message_only_appends_on_completed(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = [
        {"type": "thread.started", "thread_id": "t1"},
        {
            "type": "item.started",
            "item": {"type": "agent_message", "text": "dup final"},
        },
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "dup final"},
        },
        {"type": "turn.completed", "usage": {"total_tokens": 3}},
    ]
    script = _ndjson_script(tmp_path, "codex_dup_agent.py", events)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, "ignored", workspace, sink)
    assert result.ok is True
    assert result.output_text == "dup final"
    assert sink.by_stream("stdout") == ["dup final"]
    assert result.tokens == 3



def test_cli_adapter_long_prompt_falls_back_to_workspace_file(tmp_path):
    from app.adapters.agents.cli import CLI_PROMPT_ARG_MAX_CHARS

    workspace = tmp_path / "ws-long-prompt"
    workspace.mkdir()
    script = tmp_path / "capture_argv.py"
    script.write_text(
        "import json, os, pathlib, sys\n"
        "out = pathlib.Path(os.environ['CAPTURE_FILE'])\n"
        "out.write_text(json.dumps({'argv': sys.argv[1:]}), encoding='utf-8')\n"
        "print('captured', flush=True)\n",
        encoding="utf-8",
    )
    capture_file = tmp_path / "argv.json"
    big_prompt = "P" * (CLI_PROMPT_ARG_MAX_CHARS + 5000)
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script), "{prompt}"],
            "stdin_mode": "none",
            "timeout_sec": 30,
            "env": {"CAPTURE_FILE": str(capture_file)},
        }
    )
    sink = RecordingSink()
    result = _run_adapter(adapter, big_prompt, workspace, sink)
    assert result.ok is True

    prompt_file = workspace / ".ai-dev-flow" / "step_prompt.md"
    assert prompt_file.exists()
    assert prompt_file.read_text(encoding="utf-8") == big_prompt

    argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert len(argv) == 1
    assert len(argv[0]) < 500
    assert ".ai-dev-flow/step_prompt.md" in argv[0]
    assert any("超过命令行安全阈值" in text for text in sink.texts)


def test_cli_adapter_cleans_stale_step_prompt_file_when_not_needed(tmp_path):
    workspace = tmp_path / "ws-clean-prompt"
    workspace.mkdir()
    script = tmp_path / "ok_agent.py"
    script.write_text("print('ok', flush=True)\n", encoding="utf-8")
    stale = workspace / ".ai-dev-flow" / "step_prompt.md"
    stale.parent.mkdir(parents=True, exist_ok=True)

    # 短 prompt + 含 {prompt} 占位符：不落盘，且清理残留文件
    stale.write_text("stale prompt from previous step", encoding="utf-8")
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script), "{prompt}"],
            "stdin_mode": "none",
            "timeout_sec": 30,
        }
    )
    result = _run_adapter(adapter, "short prompt", workspace, RecordingSink())
    assert result.ok is True
    assert not stale.exists()

    # 无 {prompt} 占位符 + 超长 prompt：同样不落盘并清理残留
    stale.write_text("stale prompt from previous step", encoding="utf-8")
    adapter2 = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 30,
        }
    )
    result2 = _run_adapter(adapter2, "X" * 40000, workspace, RecordingSink())
    assert result2.ok is True
    assert not stale.exists()
