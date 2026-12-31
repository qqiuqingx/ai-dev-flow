"""Workflow Orchestrator：6 阶段流水线、状态机、并发调度与人工介入动作。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..adapters import git_manager
from ..adapters.agents import (
    AgentRunResult,
    build_adapter,
    clear_step_output_file,
    parse_structured_output,
)
from ..adapters.inputs import (
    JiraNotFoundError,
    JiraProvider,
    JiraUpstreamError,
    ManualProvider,
)
from ..adapters.notifiers import NotifierDispatcher
from ..adapters.verifier import Verifier
from ..config import AppConfig
from ..db.database import Database, parse_profile_row, parse_repo_row
from ..db.models import (
    ACTION_TYPES,
    AGENT_STAGES,
    QUESTION_ANSWER_STATUSES,
    QUESTION_CATEGORY_LABELS,
    QUESTION_STATUS_LABELS,
    STAGES,
    TERMINAL_RUN_STATUSES,
    DecomposeResult,
    ImplementSummary,
    ReviewReport,
)
from ..db.serializers import build_decompose_qa_view
from ..errors import ApiError, conflict, not_found, validation_error
from ..prompts.templates import (
    DECOMPOSE_SCHEMA_HINT,
    REVIEW_SCHEMA_HINT,
    build_decompose_prompt,
    build_implement_prompt,
    build_review_prompt,
    build_repair_prompt,
)
from ..utils import (
    json_loads,
    now_iso,
    sanitize_branch_key,
    short_run_id,
    truncate,
)
from .gate import evaluate_gate
from .log_store import LogStore, StepLogWriter


class StepCancelled(Exception):
    pass


class StepFailed(Exception):
    def __init__(
        self,
        message: str,
        metrics: Optional[Dict[str, Any]] = None,
        output: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.metrics = metrics or {}
        self.output = output


class Orchestrator:
    def __init__(
        self,
        db: Database,
        log_store: LogStore,
        config: AppConfig,
        verifier: Optional[Verifier] = None,
    ) -> None:
        self.db = db
        self.log_store = log_store
        self.config = config
        self.verifier = verifier or Verifier()
        self.semaphore: Optional[asyncio.Semaphore] = None
        self.tasks: Dict[str, asyncio.Task] = {}
        self.cancel_events: Dict[str, asyncio.Event] = {}
        self.current_step: Dict[str, str] = {}

    def on_startup(self) -> None:
        if self.semaphore is None:
            self.semaphore = asyncio.Semaphore(max(1, self.config.max_concurrency))

    async def on_shutdown(self) -> None:
        for run_id, event in list(self.cancel_events.items()):
            event.set()
        for task in list(self.tasks.values()):
            if not task.done():
                task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)

    # ------------------------------------------------------------------
    # 调度入口
    # ------------------------------------------------------------------
    def submit(
        self,
        run_id: str,
        *,
        start_stage: str = "fetch_input",
        iteration: Optional[int] = None,
        extra_instruction: Optional[str] = None,
        agent_override: Optional[str] = None,
        precreated_step_id: Optional[str] = None,
    ) -> None:
        if self.semaphore is None:
            self.on_startup()
        existing = self.tasks.get(run_id)
        if existing is not None and not existing.done():
            return
        self.cancel_events[run_id] = asyncio.Event()
        task = asyncio.ensure_future(
            self._run_wrapper(
                run_id,
                start_stage=start_stage,
                iteration=iteration,
                extra_instruction=extra_instruction,
                agent_override=agent_override,
                precreated_step_id=precreated_step_id,
            )
        )
        self.tasks[run_id] = task

        def _cleanup(_task: asyncio.Task) -> None:
            if self.tasks.get(run_id) is _task:
                self.tasks.pop(run_id, None)

        task.add_done_callback(_cleanup)

    async def _run_wrapper(
        self,
        run_id: str,
        *,
        start_stage: str,
        iteration: Optional[int],
        extra_instruction: Optional[str],
        agent_override: Optional[str],
        precreated_step_id: Optional[str],
    ) -> None:
        assert self.semaphore is not None
        cancel_event = self.cancel_events.setdefault(run_id, asyncio.Event())
        if cancel_event.is_set():
            await self._finalize_cancel(run_id)
            return
        acquired = False
        acquire_task = asyncio.ensure_future(self.semaphore.acquire())
        wait_cancel = asyncio.ensure_future(cancel_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {acquire_task, wait_cancel}, return_when=asyncio.FIRST_COMPLETED
            )
            if wait_cancel in done and cancel_event.is_set():
                if acquire_task.done() and not acquire_task.cancelled():
                    try:
                        self.semaphore.release()
                    except ValueError:
                        pass
                else:
                    acquire_task.cancel()
                    try:
                        await acquire_task
                    except BaseException:
                        pass
                await self._finalize_cancel(run_id)
                return
            acquired = True
        except asyncio.CancelledError:
            if acquire_task.done() and not acquire_task.cancelled():
                try:
                    self.semaphore.release()
                except ValueError:
                    pass
            else:
                acquire_task.cancel()
                try:
                    await acquire_task
                except BaseException:
                    pass
            await self._finalize_cancel(run_id)
            return
        finally:
            if not wait_cancel.done():
                wait_cancel.cancel()
        try:
            await self._run_pipeline(
                run_id,
                start_stage=start_stage,
                iteration=iteration,
                extra_instruction=extra_instruction,
                agent_override=agent_override,
                precreated_step_id=precreated_step_id,
            )
        except asyncio.CancelledError:
            await self._finalize_cancel(run_id)
        except Exception as exc:  # pragma: no cover - 兜底保护
            run = self.db.get_run(run_id)
            if run and run["status"] not in TERMINAL_RUN_STATUSES:
                self.db.update_run(
                    run_id,
                    status="FAILED",
                    error_message=f"内部错误: {exc}",
                    finished_at=now_iso(),
                )
            await self._notify(run_id, "FAILED", f"内部错误: {exc}")
        finally:
            if acquired:
                try:
                    self.semaphore.release()
                except ValueError:
                    pass

    async def _run_pipeline(
        self,
        run_id: str,
        *,
        start_stage: str,
        iteration: Optional[int],
        extra_instruction: Optional[str],
        agent_override: Optional[str],
        precreated_step_id: Optional[str],
    ) -> None:
        cancel_event = self.cancel_events.setdefault(run_id, asyncio.Event())
        run = self.db.get_run(run_id)
        if not run:
            return
        if run["status"] == "CANCELLED" or cancel_event.is_set():
            await self._finalize_cancel(run_id)
            return
        if run["status"] == "QUEUED":
            run = self.db.update_run(run_id, status="RUNNING") or run
        repo_row = self.db.get_repo(run["repo_id"])
        if repo_row is None:
            message = f"目标仓库不存在: {run['repo_id']}"
            self.db.update_run(
                run_id, status="FAILED", error_message=message, finished_at=now_iso()
            )
            await self._notify(run_id, "FAILED", message)
            return
        repo = parse_repo_row(repo_row)
        settings = self.db.get_settings()
        if start_stage not in STAGES:
            start_stage = "fetch_input"
        start_index = STAGES.index(start_stage)
        current_iteration = iteration if iteration is not None else int(run["iteration"])

        first_stage = True
        for stage in STAGES[start_index:]:
            fresh = self.db.get_run(run_id) or run
            if cancel_event.is_set() or fresh["status"] == "CANCELLED":
                await self._finalize_cancel(run_id)
                return
            step_id = precreated_step_id if first_stage else None
            extra = extra_instruction if first_stage else None
            override = agent_override if first_stage else None
            first_stage = False
            try:
                await self._execute_stage(
                    run_id,
                    repo,
                    repo_row,
                    stage,
                    current_iteration,
                    settings,
                    cancel_event,
                    extra_instruction=extra,
                    agent_override=override,
                    precreated_step_id=step_id,
                )
            except StepCancelled:
                await self._finalize_cancel(run_id)
                return
            except StepFailed as exc:
                fresh = self.db.get_run(run_id) or run
                if fresh["status"] not in TERMINAL_RUN_STATUSES:
                    self.db.update_run(
                        run_id,
                        status="FAILED",
                        error_message=exc.message,
                        finished_at=now_iso(),
                    )
                await self._notify(run_id, "FAILED", exc.message)
                return
            except asyncio.CancelledError:
                await self._finalize_cancel(run_id)
                return

            if stage == "decompose":
                fresh = self.db.get_run(run_id) or run
                execution_mode = fresh.get("execution_mode") or "auto"
                pause_after_decompose = bool(fresh.get("pause_after_decompose"))
                should_pause_decompose = (
                    execution_mode in ("step_by_step", "pause_after_decompose")
                    or pause_after_decompose
                    or self._has_refine_action(run_id, current_iteration)
                )
                if should_pause_decompose and not self._decompose_confirmed(
                    run_id, current_iteration
                ):
                    self.db.update_run(
                        run_id,
                        status="WAITING_DECOMPOSE_CONFIRM",
                        current_stage="decompose",
                    )
                    await self._notify(
                        run_id, "WAITING_DECOMPOSE_CONFIRM", "需求拆解完成，等待人工确认"
                    )
                    return
            if stage == "gate_eval":
                return
            fresh = self.db.get_run(run_id) or run
            if (fresh.get("execution_mode") or "auto") == "step_by_step":
                self.db.update_run(
                    run_id,
                    status="WAITING_NEXT_STEP",
                    current_stage=stage,
                )
                await self._notify(
                    run_id,
                    "WAITING_NEXT_STEP",
                    f"阶段 {stage} 已完成，等待人工确认推进下一步",
                )
                return

    def _decompose_confirmed(self, run_id: str, iteration: int) -> bool:
        for action in self.db.list_human_actions(run_id):
            if action["action"] == "approve_decompose" and action["iteration"] == iteration:
                return True
        return False

    def _has_refine_action(self, run_id: str, iteration: int) -> bool:
        for action in self.db.list_human_actions(run_id):
            if (
                action["action"] == "refine_decompose"
                and int(action["iteration"]) == iteration
            ):
                return True
        return False

    async def _finalize_cancel(self, run_id: str) -> None:
        run = self.db.get_run(run_id)
        if not run:
            return
        if run["status"] not in TERMINAL_RUN_STATUSES:
            self.db.update_run(
                run_id,
                status="CANCELLED",
                finished_at=now_iso(),
                error_message=run.get("error_message") or "Cancelled by user",
            )
        for step in self.db.list_steps_by_status(run_id, ["RUNNING", "PENDING"]):
            self.db.update_step(
                step["id"],
                status="CANCELLED",
                finished_at=now_iso(),
                error_message="cancelled",
            )
            writer = self.log_store.writers.get((run_id, step["id"]))
            if writer is not None and not writer.finished:
                writer.write("system", "任务已取消", "warning")
                writer.finish("CANCELLED")

    async def _notify(
        self,
        run_id: str,
        status: str,
        reason: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            run = self.db.get_run(run_id)
            if not run:
                return
            settings = self.db.get_settings()
            dispatcher = NotifierDispatcher(settings)
            await dispatcher.notify(run, status, reason, extra)
        except Exception:  # pragma: no cover - 通知失败不影响主流程
            return

    # ------------------------------------------------------------------
    # 单阶段执行外壳（step 记录、日志生命周期、指标）
    # ------------------------------------------------------------------
    async def _execute_stage(
        self,
        run_id: str,
        repo: Dict[str, Any],
        repo_row: Dict[str, Any],
        stage: str,
        iteration: int,
        settings: Dict[str, Any],
        cancel_event: asyncio.Event,
        *,
        extra_instruction: Optional[str] = None,
        agent_override: Optional[str] = None,
        precreated_step_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        run = self.db.get_run(run_id)
        if not run:
            raise StepFailed("Run 不存在")
        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        agent_profile_id: Optional[str] = None
        if stage in AGENT_STAGES:
            agent_profile_id = agent_override or stage_agents.get(stage)
        started_at = now_iso()
        if precreated_step_id:
            step_id = precreated_step_id
            step = self.db.get_step(step_id)
            if step is None:
                raise StepFailed("预创建的 Step 不存在")
            update_fields: Dict[str, Any] = {"status": "RUNNING", "started_at": started_at}
            if agent_profile_id:
                update_fields["agent_profile_id"] = agent_profile_id
            self.db.update_step(step_id, **update_fields)
        else:
            attempt = self.db.next_attempt(run_id, stage, iteration)
            step_id = self.db.next_step_id()
            log_rel = self.log_store.relative_log_path(run_id, step_id)
            self.db.create_step(
                {
                    "id": step_id,
                    "run_id": run_id,
                    "stage": stage,
                    "iteration": iteration,
                    "attempt": attempt,
                    "agent_profile_id": agent_profile_id,
                    "status": "RUNNING",
                    "log_path": log_rel,
                    "started_at": started_at,
                }
            )
        step = self.db.get_step(step_id) or {}
        self.current_step[run_id] = step_id
        writer = self.log_store.get_writer(run_id, step_id)
        writer.write(
            "system",
            f"Stage {stage} 开始 (iteration={iteration}, attempt={step.get('attempt', 1)})",
            "info",
        )
        self.db.update_run(run_id, current_stage=stage)
        started = time.monotonic()
        metrics: Dict[str, Any] = {}
        live_metrics: Dict[str, Any] = {}

        def _on_metadata_update(update: Dict[str, Any]) -> None:
            if not isinstance(update, dict) or not update:
                return
            merged = {**live_metrics, **update}
            if merged == live_metrics:
                return
            live_metrics.clear()
            live_metrics.update(merged)
            try:
                # 只持久化实时元数据，不覆盖既有 output / status 字段。
                self.db.update_step(step_id, metrics=dict(live_metrics))
            except Exception as persist_exc:  # noqa: BLE001 - 元数据持久化 best-effort
                writer.write(
                    "system",
                    f"Orca 实时元数据持久化失败（best-effort）: {persist_exc}",
                    "warning",
                )

        def _final_metrics(value: Any) -> Dict[str, Any]:
            merged: Dict[str, Any] = dict(live_metrics)
            if isinstance(value, dict):
                merged.update(value)
            merged["duration_ms"] = int((time.monotonic() - started) * 1000)
            return merged

        try:
            if cancel_event.is_set():
                raise StepCancelled()
            output, metrics = await self._dispatch_stage(
                run_id=run_id,
                repo=repo,
                run=run,
                stage=stage,
                iteration=iteration,
                settings=settings,
                writer=writer,
                cancel_event=cancel_event,
                agent_profile_id=agent_profile_id,
                extra_instruction=extra_instruction,
                on_metadata_update=_on_metadata_update,
            )
            metrics = _final_metrics(metrics)
            self.db.update_step(
                step_id,
                status="SUCCEEDED",
                output=output,
                metrics=metrics,
                finished_at=now_iso(),
                error_message=None,
            )
            writer.write("system", f"Stage {stage} 完成", "info")
            writer.finish("SUCCEEDED")
            return {"output": output, "metrics": metrics}
        except StepCancelled:
            metrics = _final_metrics(None)
            self.db.update_step(
                step_id,
                status="CANCELLED",
                metrics=metrics,
                finished_at=now_iso(),
                error_message="cancelled",
            )
            writer.write("system", f"Stage {stage} 已取消", "warning")
            writer.finish("CANCELLED")
            raise
        except StepFailed as exc:
            merged_metrics = _final_metrics(exc.metrics or {})
            self.db.update_step(
                step_id,
                status="FAILED",
                output=exc.output,
                metrics=merged_metrics,
                finished_at=now_iso(),
                error_message=exc.message,
            )
            writer.write("system", f"Stage {stage} 失败: {exc.message}", "error")
            writer.finish("FAILED")
            exc.metrics = merged_metrics
            raise
        except asyncio.CancelledError:
            metrics = _final_metrics(None)
            self.db.update_step(
                step_id,
                status="CANCELLED",
                metrics=metrics,
                finished_at=now_iso(),
                error_message="cancelled",
            )
            writer.write("system", f"Stage {stage} 被取消", "warning")
            writer.finish("CANCELLED")
            raise
        except Exception as exc:
            message = f"阶段 {stage} 执行异常: {exc.__class__.__name__}: {exc}"
            metrics = _final_metrics(None)
            self.db.update_step(
                step_id,
                status="FAILED",
                metrics=metrics,
                finished_at=now_iso(),
                error_message=message,
            )
            writer.write("system", message, "error")
            writer.finish("FAILED")
            raise StepFailed(message, metrics=metrics)
        finally:
            self.current_step.pop(run_id, None)
            self.log_store.release_writer(run_id, step_id)

    # ------------------------------------------------------------------
    # 各阶段具体实现
    # ------------------------------------------------------------------
    async def _dispatch_stage(
        self,
        *,
        run_id: str,
        repo: Dict[str, Any],
        run: Dict[str, Any],
        stage: str,
        iteration: int,
        settings: Dict[str, Any],
        writer: StepLogWriter,
        cancel_event: asyncio.Event,
        agent_profile_id: Optional[str],
        extra_instruction: Optional[str],
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        if stage == "fetch_input":
            return await self._stage_fetch_input(run_id, repo, run, writer, settings)
        guidelines = self._merged_guidelines(repo, settings)
        if stage == "decompose":
            return await self._stage_decompose(
                run_id,
                run,
                writer,
                iteration,
                agent_profile_id,
                cancel_event,
                extra_instruction,
                guidelines=guidelines,
                on_metadata_update=on_metadata_update,
            )
        if stage == "implement":
            return await self._stage_implement(
                run_id,
                run,
                writer,
                iteration,
                agent_profile_id,
                cancel_event,
                extra_instruction,
                guidelines=guidelines,
                on_metadata_update=on_metadata_update,
            )
        if stage == "verify_diff":
            return await self._stage_verify_diff(run_id, repo, run, writer, settings, cancel_event)
        if stage == "review":
            return await self._stage_review(
                run_id,
                run,
                writer,
                iteration,
                agent_profile_id,
                cancel_event,
                extra_instruction,
                guidelines=guidelines,
                review_checklist=self._merged_review_checklist(repo, settings),
                on_metadata_update=on_metadata_update,
            )
        if stage == "gate_eval":
            return await self._stage_gate_eval(run_id, repo, run, writer, iteration, settings)
        raise StepFailed(f"未知阶段: {stage}")

    @staticmethod
    def _merged_guidelines(repo: Dict[str, Any], settings: Dict[str, Any]) -> str:
        templates = settings.get("prompt_templates")
        if not isinstance(templates, dict):
            templates = {}
        parts: List[str] = []
        global_text = str(templates.get("global_guidelines") or "").strip()
        repo_text = str(repo.get("repo_guidelines") or "").strip()
        if global_text:
            parts.append(global_text)
        if repo_text:
            parts.append(repo_text)
        return "\n\n".join(parts)

    @staticmethod
    def _merged_review_checklist(
        repo: Dict[str, Any], settings: Dict[str, Any]
    ) -> List[str]:
        templates = settings.get("prompt_templates")
        if not isinstance(templates, dict):
            templates = {}
        items: List[str] = []
        for source in (
            templates.get("global_review_checklist") or [],
            repo.get("review_checklist") or [],
        ):
            if not isinstance(source, list):
                continue
            for raw in source:
                item = str(raw or "").strip()
                if item and item not in items:
                    items.append(item)
        return items

    async def _stage_fetch_input(
        self,
        run_id: str,
        repo: Dict[str, Any],
        run: Dict[str, Any],
        writer: StepLogWriter,
        settings: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        provisional = json_loads(run.get("input_spec_json"), {}) or {}
        source_type = run["source_type"]
        if source_type == "manual":
            spec = ManualProvider().build_spec(
                title=run.get("title") or provisional.get("title") or "",
                description=provisional.get("description") or "",
                source_key=run.get("source_key"),
                acceptance_criteria=provisional.get("acceptance_criteria") or [],
                comments=provisional.get("comments") or [],
                metadata=provisional.get("metadata") or {},
            )
            writer.write("system", "使用手动输入需求规格", "info")
        else:
            source_key = run.get("source_key") or ""
            writer.write("system", f"只读拉取 Jira 单据 {source_key}", "info")
            provider = JiraProvider(settings.get("jira") or {})
            try:
                fetched = await provider.fetch_issue(source_key)
            except JiraNotFoundError as exc:
                raise StepFailed(str(exc))
            except JiraUpstreamError as exc:
                raise StepFailed(f"Jira 拉取失败: {exc}")
            override_title = provisional.get("title") or None
            override_desc = provisional.get("description") or None
            title = override_title or fetched.get("title") or source_key
            description = override_desc if override_desc is not None else fetched.get("description") or ""
            spec = {
                "source_type": "jira",
                "source_key": source_key,
                "title": title,
                "description": description,
                "acceptance_criteria": fetched.get("acceptance_criteria") or [],
                "comments": fetched.get("comments") or [],
                "metadata": fetched.get("metadata") or {},
            }
            writer.write(
                "system",
                f"Jira 单据已拉取: {title}",
                "info",
            )

        worktree_path = self.config.worktrees_dir / run_id
        branch_name = run.get("feature_branch") or (
            f"ai/{sanitize_branch_key(run.get('source_key'), 'manual')}-{short_run_id(run_id)}"
        )
        try:
            await asyncio.to_thread(
                git_manager.ensure_worktree,
                repo["local_path"],
                worktree_path,
                run["base_branch"],
                branch_name,
            )
        except git_manager.BranchNotFoundError as exc:
            raise StepFailed(str(exc))
        except git_manager.GitError as exc:
            raise StepFailed(f"创建 Worktree 失败: {exc}")

        from ..utils import json_dumps

        self.db.update_run(
            run_id,
            title=spec["title"],
            input_spec_json=json_dumps(spec),
            feature_branch=branch_name,
            worktree_path=str(worktree_path),
        )
        writer.write("system", f"Worktree 已就绪: {worktree_path} (branch={branch_name})", "info")
        return spec, {}

    def _resolve_agent(
        self,
        stage: str,
        agent_profile_id: Optional[str],
        run: Dict[str, Any],
    ) -> Tuple[str, Dict[str, Any]]:
        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        profile_id = agent_profile_id or stage_agents.get(stage)
        if not profile_id:
            raise StepFailed(f"未配置 {stage} 阶段的 Agent Profile")
        row = self.db.get_profile(profile_id)
        if row is None:
            raise StepFailed(f"Agent Profile 不存在: {profile_id}")
        profile = parse_profile_row(row)
        if not profile["enabled"]:
            raise StepFailed(f"Agent Profile 已禁用: {profile_id}")
        if stage not in profile["supported_stages"]:
            raise StepFailed(f"Agent Profile {profile_id} 不支持阶段 {stage}")
        return profile_id, profile

    @staticmethod
    def _profile_timeout(profile: Dict[str, Any], default: int) -> int:
        config = profile.get("config") or {}
        try:
            value = int(config.get("timeout_sec", default))
            return value if value > 0 else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _agent_metrics(result: Any) -> Dict[str, Any]:
        """把 AgentRunResult 的 exit_code/tokens 与协议元数据合并为 step metrics。"""
        metrics: Dict[str, Any] = {
            "exit_code": getattr(result, "exit_code", None),
            "tokens": getattr(result, "tokens", None),
        }
        metadata = getattr(result, "metadata", None)
        if isinstance(metadata, dict):
            for key, value in metadata.items():
                if key in ("exit_code", "tokens", "duration_ms"):
                    continue
                metrics[key] = value
        return metrics

    async def _run_structured_agent(
        self,
        *,
        stage: str,
        adapter: Any,
        profile_id: str,
        prompt: str,
        workspace: Path,
        model_cls: Any,
        schema_hint: str,
        writer: StepLogWriter,
        timeout_sec: int,
        cancel_event: asyncio.Event,
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Tuple[Any, AgentRunResult]:
        clear_step_output_file(workspace)
        result = await adapter.run(
            prompt=prompt,
            workspace_dir=workspace,
            output_schema=None,
            log_sink=writer,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            on_metadata_update=on_metadata_update,
        )
        if result.cancelled or cancel_event.is_set():
            raise StepCancelled()
        if not result.ok:
            raise StepFailed(
                f"Agent({profile_id}) 执行失败: {result.message}",
                metrics=self._agent_metrics(result),
            )
        data, error = parse_structured_output(workspace, result.output_text, model_cls)
        if data is not None:
            return data, result

        writer.write(
            "system",
            f"Agent 输出格式校验失败，触发 1 次格式修正重试: {truncate(error, 500)}",
            "warning",
        )
        clear_step_output_file(workspace)
        repair_prompt = build_repair_prompt(stage, result.output_text, error or "", schema_hint)
        repair_result = await adapter.run(
            prompt=repair_prompt,
            workspace_dir=workspace,
            output_schema=None,
            log_sink=writer,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            on_metadata_update=on_metadata_update,
        )
        if repair_result.cancelled or cancel_event.is_set():
            raise StepCancelled()
        if not repair_result.ok:
            raise StepFailed(
                f"Agent({profile_id}) 格式修正重试失败: {repair_result.message}",
                metrics=self._agent_metrics(repair_result),
            )
        data2, error2 = parse_structured_output(
            workspace, repair_result.output_text, model_cls
        )
        if data2 is None:
            failed_metrics = self._agent_metrics(repair_result)
            if not failed_metrics.get("tokens") and result.tokens:
                failed_metrics["tokens"] = result.tokens
            raise StepFailed(
                f"Agent 输出 JSON 校验失败（已重试 1 次）: {truncate(error2, 1000)}",
                metrics=failed_metrics,
            )
        writer.write("system", "格式修正重试成功", "info")
        return data2, repair_result

    async def _stage_decompose(
        self,
        run_id: str,
        run: Dict[str, Any],
        writer: StepLogWriter,
        iteration: int,
        agent_profile_id: Optional[str],
        cancel_event: asyncio.Event,
        extra_instruction: Optional[str],
        guidelines: Optional[str] = None,
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        workspace = self._require_workspace(run)
        profile_id, profile = self._resolve_agent("decompose", agent_profile_id, run)
        try:
            adapter = build_adapter(profile["adapter_type"], profile["config"])
        except ValueError as exc:
            raise StepFailed(str(exc))
        requirement = json_loads(run.get("input_spec_json"), {}) or {}
        previous_decompose: Optional[Dict[str, Any]] = None
        qa_resolutions: List[str] = []
        refine_actions = [
            action
            for action in self.db.list_human_actions(run_id)
            if action["action"] == "refine_decompose"
            and int(action["iteration"]) == iteration
        ]
        if refine_actions:
            previous_step = self._find_previous_succeeded_decompose(run_id)
            if previous_step is not None:
                parsed = json_loads(previous_step.get("output_json"), None)
                if isinstance(parsed, dict):
                    previous_decompose = parsed
            qa_resolutions = self._format_qa_resolutions(run_id, iteration=iteration)
            for action in refine_actions:
                comment_text = str(action.get("comment") or "").strip()
                if comment_text:
                    line = f"人工补充说明：{comment_text}"
                    if line not in qa_resolutions:
                        qa_resolutions.append(line)
                payload = json_loads(action.get("payload_json"), {}) or {}
                extra_text = str(payload.get("extra_instruction") or "").strip()
                if extra_text:
                    line = f"人工补充指令：{extra_text}"
                    if line not in qa_resolutions:
                        qa_resolutions.append(line)
        prompt = build_decompose_prompt(
            requirement,
            iteration,
            extra_instruction,
            guidelines=guidelines,
            previous_decompose=previous_decompose,
            qa_resolutions=qa_resolutions or None,
        )
        timeout_sec = self._profile_timeout(profile, 900)
        writer.write("system", f"使用 Agent Profile: {profile_id} (adapter={profile['adapter_type']})", "info")
        data, result = await self._run_structured_agent(
            stage="decompose",
            adapter=adapter,
            profile_id=profile_id,
            prompt=prompt,
            workspace=workspace,
            model_cls=DecomposeResult,
            schema_hint=DECOMPOSE_SCHEMA_HINT,
            writer=writer,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            on_metadata_update=on_metadata_update,
        )
        output = data.model_dump()
        metrics = self._agent_metrics(result)
        writer.write(
            "system",
            f"拆解完成: 子任务 {len(output.get('subtasks', []))} 个，预计涉及文件 {len(output.get('affected_files', []))} 个",
            "info",
        )
        return output, metrics

    async def _stage_implement(
        self,
        run_id: str,
        run: Dict[str, Any],
        writer: StepLogWriter,
        iteration: int,
        agent_profile_id: Optional[str],
        cancel_event: asyncio.Event,
        extra_instruction: Optional[str],
        guidelines: Optional[str] = None,
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        workspace = self._require_workspace(run)
        profile_id, profile = self._resolve_agent("implement", agent_profile_id, run)
        try:
            adapter = build_adapter(profile["adapter_type"], profile["config"])
        except ValueError as exc:
            raise StepFailed(str(exc))
        requirement = json_loads(run.get("input_spec_json"), {}) or {}
        decompose_step = self.db.find_latest_step(run_id, "decompose")
        decompose = json_loads((decompose_step or {}).get("output_json"), {}) or {}
        previous_review: Optional[Dict[str, Any]] = None
        if iteration > 1:
            prev_step = self.db.find_latest_step(run_id, "review", iteration - 1)
            previous_review = json_loads((prev_step or {}).get("output_json"), {}) or None
        human_comments: List[str] = []
        decompose_comments: List[str] = []
        for action in self.db.list_human_actions(run_id):
            if (
                action["action"] == "request_changes"
                and int(action["iteration"]) == iteration
                and action.get("comment")
            ):
                human_comments.append(str(action["comment"]))
            elif action["action"] == "approve_decompose" and action.get("comment"):
                text = str(action["comment"]).strip()
                if text and text not in decompose_comments:
                    decompose_comments.append(text)
        for resolution in self._format_qa_resolutions(run_id, iteration=iteration):
            if resolution not in decompose_comments:
                decompose_comments.append(resolution)
        prompt = build_implement_prompt(
            run,
            requirement,
            decompose,
            iteration,
            previous_review=previous_review,
            human_comments=human_comments,
            decompose_comments=decompose_comments,
            extra_instruction=extra_instruction,
            guidelines=guidelines,
        )
        timeout_sec = self._profile_timeout(profile, 900)
        writer.write("system", f"使用 Agent Profile: {profile_id} (adapter={profile['adapter_type']})", "info")
        clear_step_output_file(workspace)
        result = await adapter.run(
            prompt=prompt,
            workspace_dir=workspace,
            output_schema=None,
            log_sink=writer,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            on_metadata_update=on_metadata_update,
        )
        if result.cancelled or cancel_event.is_set():
            raise StepCancelled()
        if not result.ok:
            raise StepFailed(
                f"Agent({profile_id}) 执行失败: {result.message}",
                metrics=self._agent_metrics(result),
            )
        summary_model, _err = parse_structured_output(workspace, result.output_text, ImplementSummary)
        summary_model = summary_model or ImplementSummary(summary=f"Implemented by {profile_id}")
        commit_message = f"feat({run.get('source_key') or 'manual'}): {run.get('title') or run_id}"
        try:
            commit_info = await asyncio.to_thread(
                git_manager.ensure_commit,
                workspace,
                commit_message,
                run["base_branch"],
                run_id,
                iteration,
            )
        except git_manager.GitError as exc:
            failed_metrics = self._agent_metrics(result)
            raise StepFailed(f"代码提交失败: {exc}", metrics=failed_metrics)
        output = {
            "summary": summary_model.summary or f"Implemented by {profile_id}",
            "notes": summary_model.notes,
            "files_changed": summary_model.files_changed,
            "commits": commit_info.get("commits", []),
            "commit_hash": commit_info.get("commit_hash"),
            "auto_committed": commit_info.get("committed", False),
            "agent_profile_id": profile_id,
            "iteration": iteration,
        }
        writer.write(
            "system",
            f"实现完成: 提交数 {len(output['commits'])}，自动提交={output['auto_committed']}",
            "info",
        )
        return output, self._agent_metrics(result)

    async def _stage_verify_diff(
        self,
        run_id: str,
        repo: Dict[str, Any],
        run: Dict[str, Any],
        writer: StepLogWriter,
        settings: Dict[str, Any],
        cancel_event: asyncio.Event,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        workspace = self._require_workspace(run)
        timeout_sec = int(
            repo.get("timeout_sec") or settings.get("verify_timeout_sec", 600) or 600
        )
        verify_result = await self.verifier.run(
            repo.get("verify_commands") or [],
            workspace,
            repo.get("env") or {},
            writer,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
        )
        if verify_result.get("cancelled") or cancel_event.is_set():
            raise StepCancelled()
        try:
            diff = await asyncio.to_thread(
                git_manager.collect_diff,
                workspace,
                run["base_branch"],
                run.get("feature_branch"),
                repo.get("sensitive_paths") or [],
            )
        except git_manager.GitError as exc:
            raise StepFailed(
                f"采集 Diff 失败: {exc}",
                metrics={"exit_code": verify_result.get("exit_code", 0)},
            )
        try:
            dirty_files = await asyncio.to_thread(git_manager.is_worktree_dirty, workspace)
        except git_manager.GitError:
            dirty_files = []
        head_commit = diff.get("head_commit")
        if not head_commit:
            try:
                head_commit = await asyncio.to_thread(
                    git_manager.get_head_commit, workspace
                )
            except git_manager.GitError as exc:
                raise StepFailed(
                    f"获取 HEAD 提交失败: {exc}",
                    metrics={"exit_code": verify_result.get("exit_code", 0)},
                )
            diff["head_commit"] = head_commit
        output = {
            "verify": verify_result,
            "diff": diff,
            "head_commit": head_commit,
            "dirty_files": dirty_files,
        }
        summary = diff.get("summary") or {}
        writer.write(
            "system",
            f"验证退出码={verify_result.get('exit_code')}，变更文件={summary.get('files_changed')}，变更行={summary.get('changed_lines')}，锁定提交={head_commit}",
            "info" if verify_result.get("exit_code") == 0 else "error",
        )
        if dirty_files:
            writer.write(
                "system",
                f"验证阶段结束后工作区存在未提交改动（已记录，可能影响后续审查）: {', '.join(dirty_files[:10])}",
                "warning",
            )
        metrics = {
            "exit_code": verify_result.get("exit_code", 0),
            "files_changed": summary.get("files_changed", 0),
            "changed_lines": summary.get("changed_lines", 0),
        }
        return output, metrics

    async def _stage_review(
        self,
        run_id: str,
        run: Dict[str, Any],
        writer: StepLogWriter,
        iteration: int,
        agent_profile_id: Optional[str],
        cancel_event: asyncio.Event,
        extra_instruction: Optional[str],
        guidelines: Optional[str] = None,
        review_checklist: Optional[List[str]] = None,
        on_metadata_update: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        workspace = self._require_workspace(run)
        profile_id, profile = self._resolve_agent("review", agent_profile_id, run)
        try:
            adapter = build_adapter(profile["adapter_type"], profile["config"])
        except ValueError as exc:
            raise StepFailed(str(exc))
        requirement = json_loads(run.get("input_spec_json"), {}) or {}
        decompose_step = self.db.find_latest_step(run_id, "decompose")
        decompose = json_loads((decompose_step or {}).get("output_json"), {}) or {}
        verify_step = self.db.find_latest_step(run_id, "verify_diff", iteration)
        verify_output = json_loads((verify_step or {}).get("output_json"), {}) or {}
        verify_diff = verify_output.get("diff") if isinstance(verify_output.get("diff"), dict) else {}
        verified_head = verify_output.get("head_commit") or verify_diff.get("head_commit")
        if not verified_head:
            raise StepFailed("缺少 verify_diff 记录的 head_commit，无法确认审查基线提交")
        head_before = await asyncio.to_thread(git_manager.get_head_commit, workspace)
        if head_before != verified_head:
            raise StepFailed(
                f"审查开始前 HEAD({head_before}) 与 verify_diff 锁定提交({verified_head}) 不一致，"
                "验证完成后代码可能已被修改或追加提交"
            )
        dirty_before = set(
            await asyncio.to_thread(git_manager.is_worktree_dirty, workspace)
        )
        prompt = build_review_prompt(
            run,
            requirement,
            decompose,
            verify_output.get("verify"),
            verify_diff,
            iteration,
            extra_instruction,
            guidelines=guidelines,
            review_checklist=review_checklist,
        )
        timeout_sec = self._profile_timeout(profile, 900)
        writer.write("system", f"使用 Agent Profile: {profile_id} (adapter={profile['adapter_type']})", "info")
        data, result = await self._run_structured_agent(
            stage="review",
            adapter=adapter,
            profile_id=profile_id,
            prompt=prompt,
            workspace=workspace,
            model_cls=ReviewReport,
            schema_hint=REVIEW_SCHEMA_HINT,
            writer=writer,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            on_metadata_update=on_metadata_update,
        )
        head_after = await asyncio.to_thread(git_manager.get_head_commit, workspace)
        dirty_after = set(
            await asyncio.to_thread(git_manager.is_worktree_dirty, workspace)
        )
        if head_after != head_before:
            raise StepFailed(
                "审查阶段修改了仓库代码或提交记录："
                f"HEAD 从 {head_before} 变为 {head_after}"
            )
        new_dirty = sorted(dirty_after - dirty_before)
        if new_dirty:
            raise StepFailed(
                "审查阶段修改了仓库代码或提交记录：检测到未提交改动 "
                + ", ".join(new_dirty[:10])
            )
        output = data.model_dump()
        output["reviewed_commit"] = head_before
        self.db.update_run(run_id, risk_score=output.get("risk_score"))
        metrics = self._agent_metrics(result)
        writer.write(
            "system",
            f"审查完成: risk_score={output.get('risk_score')}，疑问数={len(output.get('questions', []))}，审查提交={head_before}",
            "info",
        )
        return output, metrics

    async def _stage_gate_eval(
        self,
        run_id: str,
        repo: Dict[str, Any],
        run: Dict[str, Any],
        writer: StepLogWriter,
        iteration: int,
        settings: Dict[str, Any],
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        review_step = self.db.find_latest_step(run_id, "review", iteration)
        verify_step = self.db.find_latest_step(run_id, "verify_diff", iteration)
        if review_step is None or not review_step.get("output_json"):
            raise StepFailed("缺少审查报告产物，无法执行门禁判定")
        if verify_step is None or not verify_step.get("output_json"):
            raise StepFailed("缺少验证与 Diff 产物，无法执行门禁判定")
        review = json_loads(review_step.get("output_json"), {}) or {}
        verify_output = json_loads(verify_step.get("output_json"), {}) or {}
        verify = verify_output.get("verify") or {}
        diff = verify_output.get("diff") or {}
        decision = evaluate_gate(
            review,
            verify,
            diff,
            settings.get("gate") or {},
            run.get("risk_threshold"),
            auto_merge=bool(run.get("auto_merge")),
        )
        writer.write("system", f"门禁判定: {decision['summary']}", "info" if decision["passed"] else "warning")
        for hit in decision.get("hits") or []:
            writer.write(
                "system",
                f"命中[{hit.get('type')}] {hit.get('key')}: {hit.get('message')}",
                "warning",
            )

        status = "WAITING_HUMAN"
        notify_reason = decision["summary"]
        extra: Optional[Dict[str, Any]] = None

        if decision["passed"]:
            if run.get("auto_merge"):
                try:
                    target_commit = self._resolve_verified_commit(run_id, iteration)
                    merge_result = await asyncio.to_thread(
                        git_manager.merge_to_base,
                        repo["local_path"],
                        run["base_branch"],
                        strategy="no_ff",
                        commit_message=(
                            f"feat({run.get('source_key') or 'manual'}): "
                            f"{run.get('title') or run_id}"
                        ),
                        target_ref=target_commit,
                    )
                    decision["merge"] = merge_result
                    status = "MERGED"
                    notify_reason = "门禁全部通过，已自动本地合并"
                    writer.write(
                        "system",
                        f"自动本地合并成功: {merge_result.get('commit_hash')}",
                        "info",
                    )
                except git_manager.MergeConflictError as exc:
                    decision["merge_error"] = str(exc)
                    decision["merge_conflict_files"] = exc.conflict_files
                    status = "WAITING_HUMAN"
                    notify_reason = f"自动合并发生冲突: {', '.join(exc.conflict_files)}"
                    extra = {"conflict_files": exc.conflict_files}
                    writer.write("system", notify_reason, "error")
                except git_manager.DirtyWorktreeError as exc:
                    decision["merge_error"] = str(exc)
                    decision["merge_dirty_files"] = exc.dirty_files
                    status = "WAITING_HUMAN"
                    notify_reason = "目标仓库存在未提交改动，无法自动合并"
                    extra = {"dirty_files": exc.dirty_files}
                    writer.write("system", notify_reason, "error")
                except git_manager.GitError as exc:
                    decision["merge_error"] = str(exc)
                    status = "WAITING_HUMAN"
                    notify_reason = f"自动本地合并失败: {exc}"
                    writer.write("system", notify_reason, "error")
            else:
                status = "AUTO_PASSED"
                notify_reason = "门禁全部通过，等待人工确认合并"

        decision["status"] = status
        updates: Dict[str, Any] = {"status": status}
        if status in ("MERGED",):
            updates["finished_at"] = now_iso()
            updates["error_message"] = None
        self.db.update_run(run_id, **updates)
        await self._notify(run_id, status, notify_reason, extra)
        return decision, {}

    def _resolve_verified_commit(self, run_id: str, iteration: int) -> str:
        """读取当前 iteration 最新 verify_diff 锁定的 head_commit，并校验 review 针对同一提交完成。"""
        verify_step = self.db.find_latest_step(run_id, "verify_diff", iteration)
        if verify_step is None:
            raise git_manager.GitError("缺少验证与 Diff 产物，无法锁定待合并提交")
        if verify_step.get("status") != "SUCCEEDED":
            raise git_manager.GitError(
                f"最新 verify_diff 步骤状态为 {verify_step.get('status')}，非 SUCCEEDED，拒绝合并"
            )
        if not verify_step.get("output_json"):
            raise git_manager.GitError("缺少验证与 Diff 产物，无法锁定待合并提交")
        verify_output = json_loads(verify_step.get("output_json"), {}) or {}
        diff_payload = verify_output.get("diff") if isinstance(verify_output.get("diff"), dict) else {}
        head_commit = verify_output.get("head_commit") or diff_payload.get("head_commit")
        if not isinstance(head_commit, str) or not head_commit.strip():
            raise git_manager.GitError("缺少已验证的 head_commit，拒绝合并未验证代码")
        head_commit = head_commit.strip()
        review_step = self.db.find_latest_step(run_id, "review", iteration)
        if review_step is None:
            raise git_manager.GitError("缺少审查报告产物，无法确认审查已完成")
        if review_step.get("status") != "SUCCEEDED":
            raise git_manager.GitError(
                f"最新 review 步骤状态为 {review_step.get('status')}，非 SUCCEEDED，拒绝合并"
            )
        if not review_step.get("output_json"):
            raise git_manager.GitError("缺少审查报告产物，无法确认审查已完成")
        review_output = json_loads(review_step.get("output_json"), {}) or {}
        reviewed_commit = review_output.get("reviewed_commit")
        if not isinstance(reviewed_commit, str) or not reviewed_commit.strip():
            raise git_manager.GitError("审查产物缺少 reviewed_commit，无法确认审查针对已验证提交完成")
        if reviewed_commit.strip() != head_commit:
            raise git_manager.GitError(
                f"审查提交 {reviewed_commit} 与验证提交 {head_commit} 不一致，拒绝合并"
            )
        return head_commit

    def _require_workspace(self, run: Dict[str, Any]) -> Path:
        worktree = run.get("worktree_path")
        if not worktree:
            raise StepFailed("Worktree 尚未创建")
        path = Path(worktree)
        if not path.exists():
            raise StepFailed(f"Worktree 目录不存在: {worktree}")
        return path

    # ------------------------------------------------------------------
    # 人工动作与重试 / 取消
    # ------------------------------------------------------------------
    async def apply_action(
        self,
        run_id: str,
        *,
        action: str,
        comment: Optional[str] = None,
        edited_decompose: Optional[Dict[str, Any]] = None,
        override_implement_agent: Optional[str] = None,
        merge_strategy: Optional[str] = None,
        override_agent: Optional[str] = None,
        extra_instruction: Optional[str] = None,
        run_remaining_auto: bool = False,
        qa_answers: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        run = self.db.get_run(run_id)
        if run is None:
            raise not_found("Run 不存在")
        if action not in ACTION_TYPES:
            raise validation_error(f"非法 action: {action}", field="action")
        if action == "request_changes":
            if not comment or not comment.strip():
                raise validation_error("request_changes 必须提供 comment", field="comment")
            if len(comment) > 10000:
                raise validation_error("comment 长度不能超过 10000", field="comment")
        elif comment is not None and len(comment) > 10000:
            raise validation_error("comment 长度不能超过 10000", field="comment")
        if extra_instruction is not None:
            if len(extra_instruction) > 10000:
                raise validation_error(
                    "extra_instruction 长度不能超过 10000", field="extra_instruction"
                )
            if not extra_instruction.strip():
                extra_instruction = None
        strategy = merge_strategy or "no_ff"
        if action == "approve_merge" and strategy not in ("no_ff", "squash"):
            raise validation_error("merge_strategy 只能是 no_ff 或 squash", field="merge_strategy")

        allowed_statuses = {
            "approve_decompose": ["WAITING_DECOMPOSE_CONFIRM"],
            "refine_decompose": ["WAITING_DECOMPOSE_CONFIRM"],
            "approve_merge": ["WAITING_HUMAN", "AUTO_PASSED"],
            "request_changes": ["WAITING_HUMAN", "AUTO_PASSED"],
            "reject": [
                "WAITING_DECOMPOSE_CONFIRM",
                "WAITING_NEXT_STEP",
                "WAITING_HUMAN",
                "AUTO_PASSED",
                "FAILED",
            ],
            "proceed_next": ["WAITING_NEXT_STEP"],
        }
        if run["status"] not in allowed_statuses[action]:
            raise conflict(
                f"当前状态 {run['status']} 不支持动作 {action}",
                current_status=run["status"],
                action=action,
            )

        if action == "approve_decompose":
            return await self._action_approve_decompose(
                run,
                comment,
                edited_decompose,
                run_remaining_auto,
                override_agent=override_agent or override_implement_agent,
                extra_instruction=extra_instruction,
                qa_answers=qa_answers,
            )
        if action == "refine_decompose":
            return await self._action_refine_decompose(
                run,
                comment,
                qa_answers=qa_answers,
                override_agent=override_agent,
                extra_instruction=extra_instruction,
            )
        if action == "approve_merge":
            return await self._action_approve_merge(run, comment, strategy)
        if action == "request_changes":
            return await self._action_request_changes(run, comment or "", override_implement_agent)
        if action == "proceed_next":
            return await self._action_proceed_next(
                run,
                comment,
                override_agent,
                extra_instruction,
                run_remaining_auto,
            )
        return await self._action_reject(run, comment)

    def _find_previous_succeeded_decompose(self, run_id: str) -> Optional[Dict[str, Any]]:
        for step in reversed(self.db.list_steps(run_id)):
            if (
                step["stage"] == "decompose"
                and step["status"] == "SUCCEEDED"
                and step.get("output_json")
            ):
                return step
        return None

    @staticmethod
    def _qa_input_to_dict(raw: Any) -> Dict[str, Any]:
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump()
        if not isinstance(raw, dict):
            raise ApiError(
                422,
                "VALIDATION_ERROR",
                "qa_answers 条目格式不合法",
                {"field": "qa_answers"},
            )
        return raw

    def _save_qa_answers(
        self, run_id: str, step_id: str, qa_answers: Optional[List[Any]]
    ) -> List[Dict[str, Any]]:
        if not qa_answers:
            return []
        step = self.db.get_step(step_id)
        if (
            step is None
            or step["run_id"] != run_id
            or step["stage"] != "decompose"
        ):
            raise not_found(f"拆解 Step 不存在: {step_id}")
        view = build_decompose_qa_view(self.db, run_id, step)
        question_map = {item["id"]: item["question"] for item in view["items"]}
        existing_map = {
            str(row.get("question_id")): row
            for row in self.db.list_decompose_qa(run_id, step_id)
        }
        records: List[Dict[str, Any]] = []
        for raw in qa_answers:
            item = self._qa_input_to_dict(raw)
            question_id = str(item.get("question_id") or "").strip()
            if not question_id:
                raise ApiError(
                    422,
                    "VALIDATION_ERROR",
                    "question_id 不能为空",
                    {"field": "question_id"},
                )
            status = str(item.get("status") or "pending").strip().lower()
            if status not in QUESTION_ANSWER_STATUSES:
                raise ApiError(
                    422,
                    "VALIDATION_ERROR",
                    f"非法 status: {status}，只能是 {list(QUESTION_ANSWER_STATUSES)}",
                    {"field": "status", "question_id": question_id},
                )
            answer = str(item.get("answer") or "")
            if len(answer) > 4000:
                raise ApiError(
                    422,
                    "VALIDATION_ERROR",
                    "answer 长度不能超过 4000",
                    {"field": "answer", "question_id": question_id},
                )
            if question_id not in question_map and question_id not in existing_map:
                raise ApiError(
                    422,
                    "VALIDATION_ERROR",
                    f"question_id 不存在于当前拆解结果: {question_id}",
                    {"field": "question_id", "question_id": question_id},
                )
            question_text = question_map.get(question_id)
            if question_text is None:
                question_text = str(
                    (existing_map.get(question_id) or {}).get("question_text") or ""
                )
            records.append(
                {
                    "question_id": question_id,
                    "question_text": question_text,
                    "status": status,
                    "answer": answer,
                }
            )
        if records:
            self.db.upsert_decompose_qa(run_id, step_id, records)
        return records

    def _qa_snapshot(self, run_id: str, step_id: Optional[str]) -> List[Dict[str, Any]]:
        if not step_id:
            return []
        step = self.db.get_step(step_id)
        if step is None:
            return []
        view = build_decompose_qa_view(self.db, run_id, step)
        snapshot: List[Dict[str, Any]] = []
        for item in view["items"]:
            status = item.get("status") or "pending"
            answer = str(item.get("answer") or "").strip()
            if status == "pending" and not answer:
                continue
            snapshot.append(
                {
                    "question_id": item["id"],
                    "id": item["id"],
                    "question": item["question"],
                    "category": item.get("category") or "general",
                    "blocking": bool(item.get("blocking", True)),
                    "recommended_answer": item.get("recommended_answer") or "",
                    "owner": item.get("owner") or "",
                    "status": status,
                    "answer": answer,
                }
            )
        return snapshot

    def _format_qa_resolutions(
        self, run_id: str, iteration: Optional[int] = None
    ) -> List[str]:
        entries: Dict[str, Dict[str, Any]] = {}
        for action in self.db.list_human_actions(run_id):
            if action["action"] not in ("refine_decompose", "approve_decompose"):
                continue
            if iteration is not None and int(action["iteration"]) > iteration:
                continue
            payload = json_loads(action.get("payload_json"), {}) or {}
            for raw in payload.get("qa_resolutions") or []:
                if not isinstance(raw, dict):
                    continue
                qid = str(raw.get("question_id") or raw.get("id") or "").strip()
                if not qid:
                    continue
                status = str(raw.get("status") or "pending").strip().lower()
                answer = str(raw.get("answer") or "").strip()
                if status == "pending" and not answer:
                    continue
                question = str(raw.get("question") or "").strip()
                key = question.lower() if question else f"__id__:{qid}"
                entries[key] = {
                    "question_id": qid,
                    "question": question,
                    "category": str(raw.get("category") or "general"),
                    "blocking": bool(raw.get("blocking", True)),
                    "recommended_answer": str(raw.get("recommended_answer") or ""),
                    "owner": str(raw.get("owner") or ""),
                    "status": status,
                    "answer": answer,
                }
        step = None
        if iteration is not None:
            step = self.db.find_latest_step(run_id, "decompose", iteration)
        if step is None:
            step = self.db.find_latest_step(run_id, "decompose")
        if step is not None:
            view = build_decompose_qa_view(self.db, run_id, step)
            for item in view["items"]:
                status = item.get("status") or "pending"
                answer = str(item.get("answer") or "").strip()
                if status == "pending" and not answer:
                    continue
                qid = str(item["id"])
                question = str(item.get("question") or "").strip()
                key = question.lower() if question else f"__id__:{qid}"
                entries[key] = {
                    "question_id": qid,
                    "question": question,
                    "category": item.get("category") or "general",
                    "blocking": bool(item.get("blocking", True)),
                    "recommended_answer": item.get("recommended_answer") or "",
                    "owner": item.get("owner") or "",
                    "status": status,
                    "answer": answer,
                }
        lines: List[str] = []
        for item in entries.values():
            qid = item.get("question_id") or ""
            status = item["status"]
            status_label = QUESTION_STATUS_LABELS.get(status, status)
            category_label = QUESTION_CATEGORY_LABELS.get(
                item.get("category") or "general", item.get("category") or "general"
            )
            blocking_label = "阻塞" if item.get("blocking") else "非阻塞"
            answer = item.get("answer") or ""
            if not answer:
                if status == "adopt_recommended":
                    answer = item.get("recommended_answer") or "采纳 AI 推荐方案"
                elif status == "deferred":
                    answer = "暂缓处理（可先用 Mock 或占位实现）"
                elif status == "confirmed":
                    answer = "已确认（未填写文字结论）"
            question = item.get("question") or ""
            lines.append(
                f"{qid}（{category_label}·{blocking_label}）"
                f"[{status_label}·{status}] {question}：{answer}"
            )
        return lines

    def _validate_decompose_override(self, profile_id: str) -> None:
        row = self.db.get_profile(profile_id)
        if row is None:
            raise not_found(f"Agent Profile 不存在: {profile_id}")
        profile = parse_profile_row(row)
        if not profile["enabled"]:
            raise validation_error(
                f"Agent Profile 已禁用: {profile_id}", field="override_agent"
            )
        if "decompose" not in profile["supported_stages"]:
            raise validation_error(
                f"Agent Profile {profile_id} 不支持阶段 decompose",
                field="override_agent",
            )

    async def _action_approve_decompose(
        self,
        run: Dict[str, Any],
        comment: Optional[str],
        edited_decompose: Optional[Dict[str, Any]],
        run_remaining_auto: bool = False,
        *,
        override_agent: Optional[str] = None,
        extra_instruction: Optional[str] = None,
        qa_answers: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        run_id = run["id"]
        iteration = int(run["iteration"])
        payload: Dict[str, Any] = {}
        if run_remaining_auto:
            payload["run_remaining_auto"] = True
        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        resolved_override: Optional[str] = None
        if override_agent:
            self._validate_implement_override(override_agent)
            stage_agents["implement"] = override_agent
            resolved_override = override_agent
            payload["override_agent"] = override_agent
        if extra_instruction:
            payload["extra_instruction"] = extra_instruction
        decompose_step_id: Optional[str] = None
        if edited_decompose is not None:
            from pydantic import ValidationError

            try:
                model = DecomposeResult.model_validate(edited_decompose)
            except ValidationError as exc:
                raise validation_error(
                    f"edited_decompose 校验失败: {truncate(str(exc), 500)}",
                    field="edited_decompose",
                )
            edited = model.model_dump()
            step = self.db.find_latest_step(run_id, "decompose", iteration)
            if step is not None:
                self.db.update_step(step["id"], output=edited)
                decompose_step_id = step["id"]
            payload["edited_decompose"] = edited
        if qa_answers:
            if decompose_step_id is None:
                step = self.db.find_latest_step(run_id, "decompose", iteration)
                decompose_step_id = step["id"] if step is not None else None
            if decompose_step_id is not None:
                self._save_qa_answers(run_id, decompose_step_id, qa_answers)
        if decompose_step_id is None:
            step = self.db.find_latest_step(run_id, "decompose", iteration)
            decompose_step_id = step["id"] if step is not None else None
        snapshot = self._qa_snapshot(run_id, decompose_step_id)
        if snapshot:
            payload["qa_resolutions"] = snapshot
        self.db.add_human_action(
            run_id, iteration, "approve_decompose", comment, payload or None
        )
        from ..utils import json_dumps

        updates: Dict[str, Any] = {
            "status": "RUNNING",
            "current_stage": "implement",
            "error_message": None,
        }
        if resolved_override:
            updates["stage_agents_json"] = json_dumps(stage_agents)
        if run_remaining_auto:
            updates["execution_mode"] = "auto"
            updates["pause_after_decompose"] = 0
        self.db.update_run(run_id, **updates)
        self.submit(
            run_id,
            start_stage="implement",
            iteration=iteration,
            extra_instruction=extra_instruction,
            agent_override=resolved_override,
        )
        return {
            "run_id": run_id,
            "status": "RUNNING",
            "iteration": iteration,
            "current_stage": "implement",
            "override_agent": resolved_override,
            "run_remaining_auto": bool(run_remaining_auto),
        }

    async def _action_refine_decompose(
        self,
        run: Dict[str, Any],
        comment: Optional[str],
        *,
        qa_answers: Optional[List[Any]] = None,
        override_agent: Optional[str] = None,
        extra_instruction: Optional[str] = None,
    ) -> Dict[str, Any]:
        from ..utils import json_dumps

        run_id = run["id"]
        iteration = int(run["iteration"])
        latest_step = self.db.find_latest_step(run_id, "decompose", iteration)
        if latest_step is None:
            latest_step = self.db.find_latest_step(run_id, "decompose")
        if latest_step is None:
            raise conflict("尚未生成拆解结果，无法重新拆解")
        step_id = latest_step["id"]
        if qa_answers:
            self._save_qa_answers(run_id, step_id, qa_answers)
        view = build_decompose_qa_view(self.db, run_id, latest_step)
        answered_items = [
            item
            for item in view["items"]
            if item.get("status") != "pending"
            or str(item.get("answer") or "").strip()
        ]
        comment_text = (comment or "").strip()
        extra_text = (extra_instruction or "").strip()
        if not answered_items and not comment_text and not extra_text:
            raise ApiError(
                422,
                "VALIDATION_ERROR",
                "请至少答复一个待确认点，或填写补充说明 / 附加指令后再重新拆解",
                {"field": "qa_answers"},
            )

        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        resolved_override: Optional[str] = None
        if override_agent:
            self._validate_decompose_override(override_agent)
            stage_agents["decompose"] = override_agent
            resolved_override = override_agent

        snapshot = self._qa_snapshot(run_id, step_id)
        payload: Dict[str, Any] = {
            "from_step_id": step_id,
            "qa_resolutions": snapshot,
            "override_agent": resolved_override,
            "extra_instruction": extra_text or None,
        }
        self.db.add_human_action(
            run_id, iteration, "refine_decompose", comment, payload
        )

        attempt = self.db.next_attempt(run_id, "decompose", iteration)
        new_step_id = self.db.next_step_id()
        log_rel = self.log_store.relative_log_path(run_id, new_step_id)
        agent_profile_id = resolved_override or stage_agents.get("decompose")
        self.db.create_step(
            {
                "id": new_step_id,
                "run_id": run_id,
                "stage": "decompose",
                "iteration": iteration,
                "attempt": attempt,
                "agent_profile_id": agent_profile_id,
                "status": "PENDING",
                "log_path": log_rel,
            }
        )
        updates: Dict[str, Any] = {
            "status": "RUNNING",
            "current_stage": "decompose",
            "finished_at": None,
            "error_message": None,
        }
        if resolved_override:
            updates["stage_agents_json"] = json_dumps(stage_agents)
        self.db.update_run(run_id, **updates)
        self.submit(
            run_id,
            start_stage="decompose",
            iteration=iteration,
            extra_instruction=extra_instruction,
            agent_override=resolved_override,
            precreated_step_id=new_step_id,
        )
        return {
            "run_id": run_id,
            "status": "RUNNING",
            "iteration": iteration,
            "current_stage": "decompose",
            "override_agent": resolved_override,
            "step_id": new_step_id,
        }

    async def _action_proceed_next(
        self,
        run: Dict[str, Any],
        comment: Optional[str],
        override_agent: Optional[str],
        extra_instruction: Optional[str],
        run_remaining_auto: bool,
    ) -> Dict[str, Any]:
        run_id = run["id"]
        iteration = int(run["iteration"])
        current_stage = run.get("current_stage")
        if current_stage not in STAGES:
            raise conflict(f"当前阶段 {current_stage} 无法推进")
        index = STAGES.index(current_stage)
        if index >= len(STAGES) - 1:
            raise conflict("当前阶段已是最后阶段，无法继续推进下一步")
        next_stage = STAGES[index + 1]

        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        resolved_override: Optional[str] = None
        if override_agent:
            if next_stage not in AGENT_STAGES:
                raise validation_error(
                    f"阶段 {next_stage} 不支持切换 Agent Profile",
                    field="override_agent",
                )
            row = self.db.get_profile(override_agent)
            if row is None:
                raise not_found(f"Agent Profile 不存在: {override_agent}")
            profile = parse_profile_row(row)
            if not profile["enabled"]:
                raise validation_error(
                    f"Agent Profile 已禁用: {override_agent}", field="override_agent"
                )
            if next_stage not in profile["supported_stages"]:
                raise validation_error(
                    f"Agent Profile {override_agent} 不支持阶段 {next_stage}",
                    field="override_agent",
                )
            stage_agents[next_stage] = override_agent
            resolved_override = override_agent

        payload: Dict[str, Any] = {
            "from_stage": current_stage,
            "next_stage": next_stage,
        }
        if resolved_override:
            payload["override_agent"] = resolved_override
        if extra_instruction:
            payload["extra_instruction"] = extra_instruction
        if run_remaining_auto:
            payload["run_remaining_auto"] = True
        self.db.add_human_action(
            run_id, iteration, "proceed_next", comment, payload
        )

        from ..utils import json_dumps

        updates: Dict[str, Any] = {
            "status": "RUNNING",
            "current_stage": next_stage,
            "finished_at": None,
            "error_message": None,
        }
        if resolved_override:
            updates["stage_agents_json"] = json_dumps(stage_agents)
        if run_remaining_auto:
            updates["execution_mode"] = "auto"
            updates["pause_after_decompose"] = 0
        self.db.update_run(run_id, **updates)
        self.submit(
            run_id,
            start_stage=next_stage,
            iteration=iteration,
            extra_instruction=extra_instruction,
            agent_override=resolved_override,
        )
        return {
            "run_id": run_id,
            "status": "RUNNING",
            "iteration": iteration,
            "current_stage": next_stage,
            "next_stage": next_stage,
            "override_agent": resolved_override,
            "run_remaining_auto": bool(run_remaining_auto),
        }

    async def _action_approve_merge(
        self,
        run: Dict[str, Any],
        comment: Optional[str],
        strategy: str,
    ) -> Dict[str, Any]:
        run_id = run["id"]
        feature_branch = run.get("feature_branch")
        if not feature_branch:
            raise conflict("尚未创建特性分支，无法合并")
        repo_row = self.db.get_repo(run["repo_id"])
        if repo_row is None:
            raise not_found("关联仓库不存在")
        repo = parse_repo_row(repo_row)
        commit_message = (
            f"Merge branch '{feature_branch}' into {run['base_branch']}"
            if strategy == "no_ff"
            else f"feat({run.get('source_key') or 'manual'}): {run.get('title') or run_id}"
        )
        try:
            target_commit = self._resolve_verified_commit(run_id, int(run["iteration"]))
        except git_manager.GitError as exc:
            raise conflict(
                f"无法确认已验证待合并提交，拒绝合并: {exc}",
                merge_strategy=strategy,
            )
        try:
            merge_result = await asyncio.to_thread(
                git_manager.merge_to_base,
                repo["local_path"],
                run["base_branch"],
                strategy=strategy,
                commit_message=commit_message,
                target_ref=target_commit,
            )
        except git_manager.MergeConflictError as exc:
            self.db.update_run(run_id, status="WAITING_HUMAN")
            raise conflict(
                "本地合并发生冲突",
                conflict_files=exc.conflict_files,
                merge_strategy=strategy,
            )
        except git_manager.DirtyWorktreeError as exc:
            raise conflict(
                "目标仓库存在未提交改动，无法合并",
                dirty_files=exc.dirty_files,
                merge_strategy=strategy,
            )
        except git_manager.GitError as exc:
            raise conflict(f"本地合并失败: {exc}", merge_strategy=strategy)

        self.db.add_human_action(
            run_id,
            int(run["iteration"]),
            "approve_merge",
            comment,
            {"merge_strategy": strategy, "merge": merge_result},
        )
        updated = self.db.update_run(
            run_id,
            status="MERGED",
            finished_at=now_iso(),
            error_message=None,
        )
        await self._notify(run_id, "MERGED", "人工确认并完成本地合并", {"merge": merge_result})
        return {
            "run_id": run_id,
            "status": "MERGED",
            "iteration": int(run["iteration"]),
            "current_stage": (updated or run).get("current_stage"),
            "merge": merge_result,
        }

    def _validate_implement_override(self, profile_id: str) -> None:
        row = self.db.get_profile(profile_id)
        if row is None:
            raise not_found(f"Agent Profile 不存在: {profile_id}")
        profile = parse_profile_row(row)
        if not profile["enabled"]:
            raise validation_error(
                f"Agent Profile 已禁用: {profile_id}", field="override_implement_agent"
            )
        if "implement" not in profile["supported_stages"]:
            raise validation_error(
                f"Agent Profile {profile_id} 不支持 implement 阶段",
                field="override_implement_agent",
            )

    async def _action_request_changes(
        self,
        run: Dict[str, Any],
        comment: str,
        override_implement_agent: Optional[str],
    ) -> Dict[str, Any]:
        run_id = run["id"]
        if override_implement_agent:
            self._validate_implement_override(override_implement_agent)
        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        if override_implement_agent:
            stage_agents["implement"] = override_implement_agent
        new_iteration = int(run["iteration"]) + 1
        payload: Dict[str, Any] = {}
        if override_implement_agent:
            payload["override_implement_agent"] = override_implement_agent
        self.db.add_human_action(
            run_id, new_iteration, "request_changes", comment, payload or None
        )
        from ..utils import json_dumps

        self.db.update_run(
            run_id,
            status="RUNNING",
            iteration=new_iteration,
            current_stage="implement",
            stage_agents_json=json_dumps(stage_agents),
            finished_at=None,
            error_message=None,
        )
        self.submit(run_id, start_stage="implement", iteration=new_iteration)
        return {
            "run_id": run_id,
            "status": "RUNNING",
            "iteration": new_iteration,
            "current_stage": "implement",
        }

    async def _action_reject(
        self, run: Dict[str, Any], comment: Optional[str]
    ) -> Dict[str, Any]:
        run_id = run["id"]
        self.db.add_human_action(run_id, int(run["iteration"]), "reject", comment, None)
        updated = self.db.update_run(
            run_id, status="REJECTED", finished_at=now_iso(), error_message=comment
        )
        return {
            "run_id": run_id,
            "status": "REJECTED",
            "iteration": int(run["iteration"]),
            "current_stage": (updated or run).get("current_stage"),
        }

    async def retry_step(
        self,
        run_id: str,
        step_id: str,
        *,
        agent_profile_id: Optional[str] = None,
        extra_instruction: Optional[str] = None,
    ) -> Dict[str, Any]:
        run = self.db.get_run(run_id)
        if run is None:
            raise not_found("Run 不存在")
        if run["status"] in TERMINAL_RUN_STATUSES:
            raise conflict(
                f"Run 已处于终态 {run['status']}，不允许重试步骤",
                current_status=run["status"],
            )
        step = self.db.get_step(step_id)
        if step is None or step["run_id"] != run_id:
            raise not_found("Step 不存在")
        active_task = self.tasks.get(run_id)
        if run["status"] in ("RUNNING", "QUEUED") or (
            active_task is not None and not active_task.done()
        ):
            raise conflict("Run 当前正在运行，无法并行触发重跑")
        stage = step["stage"]
        iteration = int(step["iteration"])
        stage_agents = json_loads(run.get("stage_agents_json"), {}) or {}
        resolved_profile = None
        if agent_profile_id:
            if stage not in AGENT_STAGES:
                raise validation_error(
                    f"阶段 {stage} 不支持切换 Agent Profile", field="agent_profile_id"
                )
            row = self.db.get_profile(agent_profile_id)
            if row is None:
                raise not_found(f"Agent Profile 不存在: {agent_profile_id}")
            profile = parse_profile_row(row)
            if not profile["enabled"]:
                raise validation_error(
                    f"Agent Profile 已禁用: {agent_profile_id}", field="agent_profile_id"
                )
            if stage not in profile["supported_stages"]:
                raise validation_error(
                    f"Agent Profile {agent_profile_id} 不支持阶段 {stage}",
                    field="agent_profile_id",
                )
            resolved_profile = agent_profile_id
        elif stage in AGENT_STAGES:
            resolved_profile = stage_agents.get(stage) or step.get("agent_profile_id")
        if extra_instruction is not None:
            if len(extra_instruction) > 10000:
                raise validation_error(
                    "extra_instruction 长度不能超过 10000", field="extra_instruction"
                )
            if not extra_instruction.strip():
                extra_instruction = None

        if resolved_profile and stage in AGENT_STAGES:
            stage_agents[stage] = resolved_profile
            from ..utils import json_dumps

            self.db.update_run(run_id, stage_agents_json=json_dumps(stage_agents))

        attempt = self.db.next_attempt(run_id, stage, iteration)
        new_step_id = self.db.next_step_id()
        log_rel = self.log_store.relative_log_path(run_id, new_step_id)
        self.db.create_step(
            {
                "id": new_step_id,
                "run_id": run_id,
                "stage": stage,
                "iteration": iteration,
                "attempt": attempt,
                "agent_profile_id": resolved_profile if stage in AGENT_STAGES else None,
                "status": "PENDING",
                "log_path": log_rel,
            }
        )
        self.db.update_run(
            run_id,
            status="RUNNING",
            current_stage=stage,
            finished_at=None,
            error_message=None,
        )
        self.submit(
            run_id,
            start_stage=stage,
            iteration=iteration,
            extra_instruction=extra_instruction,
            agent_override=resolved_profile if stage in AGENT_STAGES else None,
            precreated_step_id=new_step_id,
        )
        return {
            "step": self.db.get_step(new_step_id),
            "run": self.db.get_run(run_id),
        }

    async def cancel_run(self, run_id: str, reason: Optional[str] = None) -> Dict[str, Any]:
        run = self.db.get_run(run_id)
        if run is None:
            raise not_found("Run 不存在")
        if run["status"] in TERMINAL_RUN_STATUSES:
            raise conflict(f"Run 已处于终态: {run['status']}", current_status=run["status"])
        event = self.cancel_events.get(run_id)
        if event is not None:
            event.set()
        task = self.tasks.get(run_id)
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10.0)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            except (asyncio.CancelledError, Exception):
                pass
        if event is not None:
            event.set()
        self.db.update_run(
            run_id,
            status="CANCELLED",
            finished_at=now_iso(),
            error_message=reason or "Cancelled by user",
        )
        for step in self.db.list_steps_by_status(run_id, ["RUNNING", "PENDING"]):
            self.db.update_step(
                step["id"],
                status="CANCELLED",
                finished_at=now_iso(),
                error_message="cancelled",
            )
            writer = self.log_store.writers.get((run_id, step["id"]))
            if writer is not None and not writer.finished:
                writer.write("system", "任务已取消", "warning")
                writer.finish("CANCELLED")
        updated = self.db.get_run(run_id) or run
        return {"run_id": run_id, "status": updated["status"]}
