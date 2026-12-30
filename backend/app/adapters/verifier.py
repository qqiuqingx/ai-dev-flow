"""Verifier Runner：在隔离 Worktree 内顺序执行仓库配置的验证命令并实时落日志。"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .process_utils import terminate_process_group

if TYPE_CHECKING:
    from ..engine.log_store import LogSink


class Verifier:
    async def run(
        self,
        commands: List[str],
        workdir: Path,
        env: Optional[Dict[str, str]],
        log_sink: LogSink,
        timeout_sec: int = 600,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> Dict[str, Any]:
        if cancel_event is None:
            cancel_event = asyncio.Event()
        started = time.monotonic()
        results: List[Dict[str, Any]] = []
        overall_exit = 0
        timed_out_any = False
        cancelled = False

        if not commands:
            log_sink.write("system", "仓库未配置验证命令，跳过验证", "info")
            return {
                "exit_code": 0,
                "commands": [],
                "skipped": True,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "timed_out": False,
                "cancelled": False,
            }

        merged_env = os.environ.copy()
        if isinstance(env, dict):
            for key, value in env.items():
                if value is not None:
                    merged_env[str(key)] = str(value)

        for command in commands:
            if cancel_event.is_set():
                cancelled = True
                break
            log_sink.write("system", f"$ {command}", "info")
            cmd_start = time.monotonic()
            exit_code = 0
            command_timed_out = False
            command_cancelled = False
            try:
                proc = await asyncio.create_subprocess_shell(
                    command,
                    cwd=str(workdir),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=merged_env,
                    start_new_session=True,
                )
            except OSError as exc:
                log_sink.write("stderr", f"启动验证命令失败: {exc}", "error")
                results.append(
                    {
                        "command": command,
                        "exit_code": 127,
                        "duration_ms": int((time.monotonic() - cmd_start) * 1000),
                    }
                )
                overall_exit = 127
                break

            async def _read(stream: Any, stream_name: str) -> None:
                while True:
                    raw = await stream.readline()
                    if not raw:
                        break
                    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    log_sink.write(stream_name, text, "info" if stream_name == "stdout" else "error")

            stdout_task = asyncio.ensure_future(_read(proc.stdout, "stdout"))
            stderr_task = asyncio.ensure_future(_read(proc.stderr, "stderr"))
            proc_task = asyncio.ensure_future(proc.wait())
            cancel_task = asyncio.ensure_future(cancel_event.wait())
            try:
                done, _ = await asyncio.wait(
                    {proc_task, cancel_task},
                    timeout=timeout_sec,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    command_timed_out = True
                    timed_out_any = True
                    log_sink.write("system", f"验证命令超时（{timeout_sec}s），终止进程组", "error")
                    await terminate_process_group(proc)
                elif cancel_task in done and cancel_event.is_set():
                    command_cancelled = True
                    cancelled = True
                    log_sink.write("system", "验证命令被取消，终止进程组", "warning")
                    await terminate_process_group(proc)
            except asyncio.CancelledError:
                await terminate_process_group(proc)
                raise
            finally:
                if not cancel_task.done():
                    cancel_task.cancel()
                if not proc_task.done() and proc.returncode is None and not command_timed_out and not command_cancelled:
                    await terminate_process_group(proc)
                try:
                    await asyncio.wait_for(
                        asyncio.gather(stdout_task, stderr_task, return_exceptions=True),
                        timeout=3.0,
                    )
                except asyncio.TimeoutError:
                    for task in (stdout_task, stderr_task):
                        if not task.done():
                            task.cancel()

            if command_cancelled:
                exit_code = -1
            elif command_timed_out:
                exit_code = 124
            else:
                exit_code = proc.returncode if proc.returncode is not None else -1
            duration_ms = int((time.monotonic() - cmd_start) * 1000)
            results.append(
                {
                    "command": command,
                    "exit_code": exit_code,
                    "duration_ms": duration_ms,
                }
            )
            if exit_code != 0:
                overall_exit = exit_code
                log_sink.write("system", f"验证命令失败，退出码 {exit_code}", "error")
                break
            log_sink.write("system", "验证命令通过", "info")

        return {
            "exit_code": overall_exit,
            "commands": results,
            "skipped": False,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "timed_out": timed_out_any,
            "cancelled": cancelled,
        }
