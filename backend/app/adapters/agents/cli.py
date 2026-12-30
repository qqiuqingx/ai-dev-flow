"""CLI Agent 适配器：命令模板驱动，独立进程组，实时采集 stdout/stderr。"""
from __future__ import annotations

import asyncio
import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .base import AgentRunResult, BaseAgentAdapter
from ..process_utils import terminate_process_group

if TYPE_CHECKING:
    from ...engine.log_store import LogSink


class CLIAdapter(BaseAgentAdapter):
    async def run(
        self,
        *,
        prompt: str,
        workspace_dir: Path,
        output_schema: Optional[Dict[str, Any]] = None,
        log_sink: LogSink,
        timeout_sec: int = 900,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> AgentRunResult:
        if cancel_event is None:
            cancel_event = asyncio.Event()
        command = self.config.get("command")
        if isinstance(command, str):
            command = shlex.split(command)
        if not command or not isinstance(command, list):
            message = "CLIAdapter 配置缺少 command 命令模板"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        output_file = workspace_dir / ".ai-dev-flow" / "step_output.json"
        output_file.parent.mkdir(parents=True, exist_ok=True)

        args: List[str] = []
        for item in command:
            arg = str(item)
            arg = arg.replace("{workspace}", str(workspace_dir))
            arg = arg.replace("{output_file}", str(output_file))
            arg = arg.replace("{prompt}", prompt)
            args.append(arg)

        env = os.environ.copy()
        config_env = self.config.get("env") or {}
        if isinstance(config_env, dict):
            for key, value in config_env.items():
                if value is not None:
                    env[str(key)] = str(value)
        env["AI_DEV_FLOW_WORKSPACE"] = str(workspace_dir)
        env["AI_DEV_FLOW_OUTPUT_FILE"] = str(output_file)

        stdin_mode = str(self.config.get("stdin_mode", "prompt"))
        use_stdin = stdin_mode != "none"

        log_sink.write(
            "system",
            f"启动 CLI Agent: {' '.join(args[:6])}{' ...' if len(args) > 6 else ''}",
            "info",
        )

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(workspace_dir),
                stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError:
            message = f"命令不存在: {args[0] if args else ''}"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=127, message=message)
        except OSError as exc:
            message = f"启动 CLI Agent 失败: {exc}"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        output_chunks: List[str] = []

        async def _read_stream(stream: Any, stream_name: str) -> None:
            try:
                while True:
                    raw = await stream.readline()
                    if not raw:
                        break
                    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if stream_name == "stdout":
                        output_chunks.append(text + "\n")
                    log_sink.write(stream_name, text, "info")
            except (asyncio.CancelledError, GeneratorExit):
                raise

        stdout_task = asyncio.ensure_future(_read_stream(proc.stdout, "stdout"))
        stderr_task = asyncio.ensure_future(_read_stream(proc.stderr, "stderr"))
        proc_wait_task = asyncio.ensure_future(proc.wait())
        cancel_task = asyncio.ensure_future(cancel_event.wait())

        timed_out = False
        cancelled = False
        try:
            if use_stdin and proc.stdin is not None:
                try:
                    proc.stdin.write((prompt + "\n").encode("utf-8"))
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
            done, _pending = await asyncio.wait(
                {proc_wait_task, cancel_task},
                timeout=timeout_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                timed_out = True
            elif cancel_task in done and cancel_event.is_set():
                cancelled = True
            if timed_out or cancelled:
                reason = "超时" if timed_out else "被取消"
                log_sink.write("system", f"Agent 执行{reason}，终止进程组", "warning")
                await terminate_process_group(proc)
        except asyncio.CancelledError:
            cancelled = True
            await terminate_process_group(proc)
            log_sink.write("system", "Agent 任务被取消，终止进程组", "warning")
            raise
        finally:
            if not proc_wait_task.done():
                if proc.returncode is None and not timed_out and not cancelled:
                    await terminate_process_group(proc)
            if not cancel_task.done():
                cancel_task.cancel()
            # 等待输出读取完成（保证日志不丢行）
            try:
                await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task, return_exceptions=True),
                    timeout=3.0,
                )
            except asyncio.TimeoutError:
                for task in (stdout_task, stderr_task):
                    if not task.done():
                        task.cancel()

        exit_code = proc.returncode if proc.returncode is not None else -1
        output_text = "".join(output_chunks)
        if cancelled:
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=-1,
                message="cancelled",
                cancelled=True,
            )
        if timed_out:
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=124,
                message=f"timeout after {timeout_sec}s",
                timed_out=True,
            )
        if exit_code != 0:
            log_sink.write("system", f"Agent 进程退出码 {exit_code}", "error")
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=exit_code,
                message=f"process exited with code {exit_code}",
            )
        log_sink.write("system", "Agent 执行完成", "info")
        return AgentRunResult(ok=True, output_text=output_text, exit_code=0)
