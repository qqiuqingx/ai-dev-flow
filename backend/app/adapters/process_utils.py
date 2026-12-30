"""跨平台子进程组终止工具。"""
from __future__ import annotations

import asyncio
import os
import signal
from typing import Optional

import sys


def _kill_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    if proc.returncode is not None:
        return
    if sys.platform != "win32":
        try:
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, sig)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        if sig == signal.SIGKILL:
            proc.kill()
        else:
            proc.terminate()
    except (ProcessLookupError, OSError):
        pass


async def terminate_process_group(proc: asyncio.subprocess.Process, grace_sec: float = 3.0) -> None:
    """向整个进程组发送 SIGTERM，宽限后 SIGKILL，防止子进程残留。"""
    if proc.returncode is not None:
        return
    _kill_group(proc, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_sec)
        return
    except asyncio.TimeoutError:
        pass
    _kill_group(proc, signal.SIGKILL)
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except asyncio.TimeoutError:
        pass


def pgid_of(proc: asyncio.subprocess.Process) -> Optional[int]:
    try:
        return os.getpgid(proc.pid)
    except Exception:
        return None
