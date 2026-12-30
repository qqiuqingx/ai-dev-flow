import asyncio
import http.server
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from app.adapters.agents import CLIAdapter, OpenAICompatibleAdapter
from app.adapters.verifier import Verifier


class RecordingSink:
    def __init__(self):
        self.records = []

    def write(self, stream, text, level="info"):
        self.records.append((stream, level, text))

    @property
    def texts(self):
        return [item[2] for item in self.records]


def _run_adapter(adapter, prompt, workspace, sink, timeout):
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


def _run_verifier(verifier, commands, workdir, env, sink, timeout):
    async def _coro():
        return await verifier.run(
            commands,
            workdir,
            env,
            sink,
            timeout_sec=timeout,
            cancel_event=asyncio.Event(),
        )

    return asyncio.run(_coro())


def test_cli_adapter_timeout_and_cancel(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = tmp_path / "sleep_agent.py"
    script.write_text(
        "import sys, time\n"
        "print('started', flush=True)\n"
        "print('err line', file=sys.stderr, flush=True)\n"
        "time.sleep(10)\n"
        "print('finished', flush=True)\n",
        encoding="utf-8",
    )
    adapter = CLIAdapter(
        {
            "command": [sys.executable, str(script)],
            "stdin_mode": "none",
            "timeout_sec": 1,
            "env": {"MOCK_FLAG": "1"},
        }
    )
    sink = RecordingSink()
    start = time.monotonic()
    result = _run_adapter(adapter, "ignored", workspace, sink, 1)
    elapsed = time.monotonic() - start
    assert result.ok is False
    assert result.timed_out is True
    assert result.exit_code == 124
    assert elapsed < 6.0
    assert "started" in sink.texts
    assert "err line" in sink.texts
    assert "finished" not in sink.texts
    assert any("超时" in text for text in sink.texts)

    async def _cancel_flow():
        sink2 = RecordingSink()
        event = asyncio.Event()
        task = asyncio.ensure_future(
            adapter.run(
                prompt="ignored",
                workspace_dir=workspace,
                output_schema=None,
                log_sink=sink2,
                timeout_sec=30,
                cancel_event=event,
            )
        )
        await asyncio.sleep(0.4)
        event.set()
        return await task, sink2

    result2, sink2 = asyncio.run(_cancel_flow())
    assert result2.ok is False
    assert result2.cancelled is True
    assert result2.exit_code == -1
    assert any("取消" in text for text in sink2.texts)


class _OpenAIHandler(http.server.BaseHTTPRequestHandler):
    mode = "stream"
    captured = []

    def log_message(self, format, *args):  # noqa: A002
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length)
        type(self).captured.append(
            {
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "json": json.loads(body.decode("utf-8")),
            }
        )
        if type(self).mode == "error":
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error": "boom"}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            {"choices": [{"delta": {"content": "Hello "}}]},
            {"choices": [{"delta": {"content": "world"}}]},
            {"choices": [{"delta": {"reasoning_content": "thinking"}}]},
            {"choices": [{"delta": {}}], "usage": {"total_tokens": 7}},
        ]
        for chunk in chunks:
            self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def _start_openai_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OpenAIHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    return server, port


def test_openai_compatible_adapter_streaming(monkeypatch):
    server, port = _start_openai_server()
    try:
        _OpenAIHandler.mode = "stream"
        _OpenAIHandler.captured = []
        monkeypatch.setenv("MOCK_OPENAI_KEY", "test-key-123")
        adapter = OpenAICompatibleAdapter(
            {
                "base_url": "http://127.0.0.1:%d/v1" % port,
                "model": "mock-model",
                "api_key_env": "MOCK_OPENAI_KEY",
                "temperature": 0.2,
                "timeout_sec": 10,
            }
        )
        sink = RecordingSink()
        result = _run_adapter(adapter, "say hello", Path("/tmp"), sink, 10)
        assert result.ok is True
        assert result.output_text == "Hello world"
        assert result.tokens == 7
        assert "Hello " in sink.texts and "world" in sink.texts
        assert any("thinking" in text for text in sink.texts)
        captured = _OpenAIHandler.captured[0]
        assert captured["path"] == "/v1/chat/completions"
        assert captured["auth"] == "Bearer test-key-123"
        assert captured["json"]["model"] == "mock-model"
        assert captured["json"]["stream"] is True
        assert captured["json"]["messages"][0]["content"] == "say hello"
        # 不泄漏 API Key 到日志
        assert not any("test-key-123" in text for text in sink.texts)

        _OpenAIHandler.mode = "error"
        sink_err = RecordingSink()
        error_result = _run_adapter(adapter, "fail", Path("/tmp"), sink_err, 10)
        assert error_result.ok is False
        assert error_result.exit_code == 500
        assert any("HTTP 500" in text for text in sink_err.texts)

        monkeypatch.delenv("MOCK_OPENAI_KEY", raising=False)
        no_key = _run_adapter(adapter, "no key", Path("/tmp"), RecordingSink(), 10)
        assert no_key.ok is False
        assert "MOCK_OPENAI_KEY" in no_key.message
    finally:
        server.shutdown()
        server.server_close()


def test_verifier_env_output_and_timeout(tmp_path):
    workdir = tmp_path / "w"
    workdir.mkdir()
    verifier = Verifier()

    sink = RecordingSink()
    command = "%s -c \"import os; print('VAR=' + os.environ['MY_TEST_ENV'])\"" % sys.executable
    result = _run_verifier(
        verifier, [command], workdir, {"MY_TEST_ENV": "hello-verifier"}, sink, 10
    )
    assert result["exit_code"] == 0
    assert result["commands"][0]["exit_code"] == 0
    assert any("VAR=hello-verifier" in text for text in sink.texts)

    sink_timeout = RecordingSink()
    timeout_command = "%s -c \"import time; print('start', flush=True); time.sleep(5)\"" % sys.executable
    start = time.monotonic()
    timeout_result = _run_verifier(
        verifier, [timeout_command], workdir, None, sink_timeout, 1
    )
    elapsed = time.monotonic() - start
    assert timeout_result["timed_out"] is True
    assert timeout_result["exit_code"] == 124
    assert elapsed < 5.0
    assert any("超时" in text for text in sink_timeout.texts)

    fail_result = _run_verifier(
        verifier, ["exit 7", "echo should-not-run"], workdir, {}, RecordingSink(), 5
    )
    assert fail_result["exit_code"] == 7
    assert len(fail_result["commands"]) == 1
