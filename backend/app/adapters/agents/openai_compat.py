"""OpenAI 兼容 Chat Completions 流式适配器（适用于 DeepSeek / Qwen / 内网模型网关）。"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import httpx

from .base import AgentRunResult, BaseAgentAdapter

if TYPE_CHECKING:
    from ...engine.log_store import LogSink


class OpenAICompatibleAdapter(BaseAgentAdapter):
    async def run(
        self,
        *,
        prompt: str,
        workspace_dir: Path,
        output_schema: Optional[Dict[str, Any]] = None,
        log_sink: LogSink,
        timeout_sec: int = 300,
        cancel_event: Optional[asyncio.Event] = None,
        on_metadata_update: Optional[Any] = None,
    ) -> AgentRunResult:
        if cancel_event is None:
            cancel_event = asyncio.Event()
        base_url = str(self.config.get("base_url") or "").rstrip("/")
        model = str(self.config.get("model") or "")
        api_key_env = str(self.config.get("api_key_env") or "OPENAI_API_KEY")
        if not base_url or not model:
            message = "OpenAI 适配器缺少 base_url 或 model 配置"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        api_key = os.environ.get(api_key_env, "") or str(self.config.get("api_key") or "")
        if not api_key:
            message = f"环境变量 {api_key_env} 未设置，无法调用模型 API"
            log_sink.write("system", message, "error")
            return AgentRunResult(ok=False, exit_code=-2, message=message)

        temperature = self.config.get("temperature", 0.1)
        max_tokens = self.config.get("max_tokens")
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        url = f"{base_url}/chat/completions"
        log_sink.write("system", f"调用模型 API: {base_url} model={model}", "info")

        output_parts: List[str] = []
        tokens: Optional[int] = None
        timed_out = False
        cancelled = False

        async def _stream() -> int:
            nonlocal tokens, cancelled
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec)) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code != 200:
                        body = ""
                        try:
                            raw = await response.aread()
                            body = raw.decode("utf-8", errors="replace")[:1000]
                        except Exception:
                            body = ""
                        log_sink.write(
                            "stderr",
                            f"模型 API 返回 HTTP {response.status_code}: {body}",
                            "error",
                        )
                        return response.status_code if response.status_code != 0 else 502
                    async for line in response.aiter_lines():
                        if cancel_event.is_set():
                            cancelled = True
                            return -1
                        line = line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[len("data:"):].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except ValueError:
                            continue
                        usage = chunk.get("usage")
                        if isinstance(usage, dict) and usage.get("total_tokens") is not None:
                            tokens = int(usage["total_tokens"])
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        content = delta.get("content")
                        if content:
                            output_parts.append(content)
                            log_sink.write("stdout", content, "info")
                        reasoning = delta.get("reasoning_content")
                        if reasoning:
                            log_sink.write("stderr", reasoning, "info")
            return 0

        stream_task = asyncio.ensure_future(_stream())
        cancel_task = asyncio.ensure_future(cancel_event.wait())

        async def _drain_cancel() -> None:
            stream_task.cancel()
            try:
                await stream_task
            except BaseException:  # noqa: BLE001 - 取消/异常均忽略，随后统一返回
                pass

        try:
            done, _pending = await asyncio.wait(
                {stream_task, cancel_task},
                timeout=timeout_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                timed_out = True
                await _drain_cancel()
                log_sink.write("system", f"模型 API 调用超时（{timeout_sec}s）", "error")
                return AgentRunResult(
                    ok=False,
                    output_text="".join(output_parts),
                    exit_code=124,
                    message=f"timeout after {timeout_sec}s",
                    timed_out=True,
                )
            if cancel_task in done and cancel_event.is_set():
                cancelled = True
                await _drain_cancel()
                log_sink.write("system", "模型 API 调用被取消", "warning")
                return AgentRunResult(
                    ok=False,
                    output_text="".join(output_parts),
                    exit_code=-1,
                    message="cancelled",
                    cancelled=True,
                )
            exit_code = await stream_task
        except asyncio.CancelledError:
            await _drain_cancel()
            log_sink.write("system", "模型 API 调用被取消", "warning")
            raise
        except httpx.HTTPError as exc:
            message = f"模型 API 请求失败: {exc.__class__.__name__}: {exc}"
            log_sink.write("stderr", message, "error")
            return AgentRunResult(ok=False, output_text="".join(output_parts), exit_code=-1, message=message)
        finally:
            if not cancel_task.done():
                cancel_task.cancel()
            if timed_out or cancelled:
                await _drain_cancel()

        output_text = "".join(output_parts)
        if cancelled:
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=exit_code,
                message="cancelled",
                cancelled=True,
            )
        if exit_code != 0:
            return AgentRunResult(
                ok=False,
                output_text=output_text,
                exit_code=exit_code,
                message=f"API error status={exit_code}",
                tokens=tokens,
            )
        log_sink.write("system", "模型 API 调用完成", "info")
        return AgentRunResult(ok=True, output_text=output_text, exit_code=0, tokens=tokens)
