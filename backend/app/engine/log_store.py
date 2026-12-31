"""文件日志存储与 SSE 实时广播器。"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Protocol, Tuple

from ..utils import json_dumps, now_iso
from ..db.models import TERMINAL_STEP_STATUSES


class LogSink(Protocol):
    def write(self, stream: str, text: str, level: str = "info") -> Any: ...


def format_sse(event: str, data: Dict[str, Any], event_id: Optional[str] = None) -> str:
    lines: List[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json_dumps(data)}")
    return "\n".join(lines) + "\n\n"


def read_log_file(path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if not path.exists():
        return records
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    records.append(item)
    except OSError:
        return records
    return records


class StepLogWriter:
    """单个 Step 的日志写入器，同时也是 LogSink。"""

    def __init__(self, path: Path, run_id: str, step_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self.step_id = step_id
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.last_seq = 0
        self.finished = False
        self.finish_status: Optional[str] = None
        self.subscribers: List[asyncio.Queue] = []

    def write(self, stream: str, text: str, level: str = "info") -> Dict[str, Any]:
        if self.finished:
            return {}
        with self._lock:
            self.last_seq += 1
            record = {
                "seq": self.last_seq,
                "ts": now_iso(),
                "stream": stream,
                "level": level,
                "text": text,
            }
            line = json_dumps(record) + "\n"
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
            for queue in list(self.subscribers):
                try:
                    queue.put_nowait({"type": "log", "line": record})
                except Exception:  # pragma: no cover - 防御性
                    pass
        return record

    def finish(self, status: str) -> None:
        with self._lock:
            if self.finished:
                return
            self.finished = True
            self.finish_status = status
            payload = {"type": "done", "status": status, "last_seq": self.last_seq}
            for queue in list(self.subscribers):
                try:
                    queue.put_nowait(payload)
                except Exception:  # pragma: no cover
                    pass

    def subscribe_queue(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        with self._lock:
            if self.finished:
                queue.put_nowait(
                    {"type": "done", "status": self.finish_status, "last_seq": self.last_seq}
                )
            else:
                self.subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            if queue in self.subscribers:
                self.subscribers.remove(queue)


class LogStore:
    def __init__(self, logs_dir: Path) -> None:
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.writers: Dict[Tuple[str, str], StepLogWriter] = {}

    def log_path(self, run_id: str, step_id: str) -> Path:
        return self.logs_dir / run_id / f"{step_id}.log"

    def relative_log_path(self, run_id: str, step_id: str) -> str:
        return f"{run_id}/{step_id}.log"

    def get_writer(self, run_id: str, step_id: str) -> StepLogWriter:
        key = (run_id, step_id)
        writer = self.writers.get(key)
        if writer is None:
            writer = StepLogWriter(self.log_path(run_id, step_id), run_id, step_id)
            self.writers[key] = writer
        return writer

    def release_writer(self, run_id: str, step_id: str) -> None:
        self.writers.pop((run_id, step_id), None)

    def append_line(
        self,
        run_id: str,
        step_id: str,
        text: str,
        stream: str = "system",
        level: str = "info",
    ) -> Dict[str, Any]:
        """向已存在或已结束的 Step 日志追加一行，保持 seq 连续且不破坏活动 writer。"""
        key = (run_id, step_id)
        writer = self.writers.get(key)
        temporary = False
        if writer is None or writer.finished:
            if writer is not None:
                self.writers.pop(key, None)
            writer = StepLogWriter(self.log_path(run_id, step_id), run_id, step_id)
            records = read_log_file(writer.path)
            if records:
                try:
                    writer.last_seq = int(records[-1].get("seq", 0))
                except (TypeError, ValueError):
                    writer.last_seq = len(records)
            self.writers[key] = writer
            temporary = True
        try:
            return writer.write(stream, text, level)
        finally:
            if temporary:
                self.writers.pop(key, None)

    def read_lines(
        self,
        run_id: str,
        step_id: str,
        from_seq: int = 0,
        limit: int = 500,
        stream: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> Dict[str, Any]:
        records = read_log_file(self.log_path(run_id, step_id))
        file_last_seq = records[-1]["seq"] if records else 0
        matched: List[Dict[str, Any]] = []
        for record in records:
            if record.get("seq", 0) <= from_seq:
                continue
            if stream and record.get("stream") != stream:
                continue
            if keyword and keyword.lower() not in str(record.get("text", "")).lower():
                continue
            matched.append(record)
            if len(matched) > limit:
                break
        has_more = len(matched) > limit
        lines = matched[:limit]
        if has_more:
            next_seq = lines[-1]["seq"] if lines else from_seq
        else:
            next_seq = max(file_last_seq, from_seq)
        return {
            "lines": lines,
            "has_more": has_more,
            "next_seq": next_seq,
        }

    def read_tail(
        self,
        run_id: str,
        step_id: str,
        limit: int = 200,
        stream: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> Dict[str, Any]:
        """读取 Step 日志末尾（最近）的若干行，保持 seq 升序与 next_seq 语义。"""
        records = read_log_file(self.log_path(run_id, step_id))
        file_last_seq = records[-1]["seq"] if records else 0
        matched: List[Dict[str, Any]] = []
        for record in records:
            if stream and record.get("stream") != stream:
                continue
            if keyword and keyword.lower() not in str(record.get("text", "")).lower():
                continue
            matched.append(record)
        has_more = len(matched) > limit
        lines = matched[-limit:] if limit > 0 else []
        next_seq = max(file_last_seq, lines[-1]["seq"] if lines else 0)
        return {
            "lines": lines,
            "has_more": has_more,
            "next_seq": next_seq,
        }

    async def subscribe(
        self,
        run_id: str,
        step_id: str,
        from_seq: int,
        step_status: str,
        heartbeat_interval: float = 15.0,
    ) -> AsyncIterator[str]:
        key = (run_id, step_id)
        writer = self.writers.get(key)
        terminal = step_status in TERMINAL_STEP_STATUSES
        if writer is None and not terminal:
            writer = self.get_writer(run_id, step_id)

        # 先订阅实时队列，再读取磁盘历史，避免并发写入窗口丢行；
        # 后续统一用 last_sent_seq 去重，保证历史与实时不重复。
        queue: Optional[asyncio.Queue] = None
        if writer is not None and not writer.finished:
            queue = writer.subscribe_queue()
        elif writer is not None:
            terminal = True

        path = self.log_path(run_id, step_id)
        records = read_log_file(path)
        file_last_seq = int(records[-1].get("seq", 0) or 0) if records else 0
        writer_last_seq = int(writer.last_seq) if writer is not None else 0
        last_seq = max(file_last_seq, writer_last_seq)

        last_sent_seq = int(from_seq)
        try:
            for record in records:
                seq = int(record.get("seq", 0) or 0)
                if seq <= last_sent_seq:
                    continue
                yield format_sse("log", record, event_id=str(seq))
                last_sent_seq = seq

            if terminal or queue is None:
                status = (
                    writer.finish_status
                    if writer is not None and writer.finish_status
                    else step_status
                )
                if writer is not None:
                    last_seq = max(last_seq, int(writer.last_seq))
                yield format_sse(
                    "done",
                    {"step_id": step_id, "status": status, "last_seq": last_seq},
                )
                return
            assert queue is not None
            assert writer is not None
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=heartbeat_interval)
                except asyncio.TimeoutError:
                    yield format_sse("heartbeat", {"ts": now_iso()})
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "log":
                    line = item["line"]
                    seq = int(line.get("seq", 0) or 0)
                    if seq <= last_sent_seq:
                        continue
                    yield format_sse("log", line, event_id=str(seq))
                    last_sent_seq = seq
                elif item.get("type") == "done":
                    done_last_seq = int(item.get("last_seq", writer.last_seq) or 0)
                    last_seq = max(last_seq, last_sent_seq, done_last_seq)
                    yield format_sse(
                        "done",
                        {
                            "step_id": step_id,
                            "status": item.get("status", step_status),
                            "last_seq": last_seq,
                        },
                    )
                    return
        finally:
            if queue is not None and writer is not None:
                writer.unsubscribe(queue)
