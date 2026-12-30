"""Run 整条流程 Markdown 归档报告生成。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ..db.database import parse_repo_row
from ..db.models import QUESTION_CATEGORY_LABELS, QUESTION_STATUS_LABELS
from ..db.serializers import serialize_run_detail
from ..utils import json_loads


def _format_duration(ms: Optional[int]) -> str:
    if ms is None:
        return "—"
    if ms < 1000:
        return f"{max(0, int(ms))}ms"
    seconds = ms / 1000.0
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    rest = int(seconds % 60)
    if minutes < 60:
        return f"{minutes}m {rest}s"
    hours = minutes // 60
    return f"{hours}h {minutes % 60}m"


def _cell(value: Any, max_len: int = 300) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text.replace("|", "\\|") or "—"


def _latest_output(
    db: Any, run_id: str, stage: str, iteration: Optional[int] = None
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    step = None
    if iteration is not None:
        step = db.find_latest_step(run_id, stage, iteration)
    if step is None:
        step = db.find_latest_step(run_id, stage)
    if step is None or not step.get("output_json"):
        return step, None
    parsed = json_loads(step.get("output_json"), None)
    return step, parsed if isinstance(parsed, dict) else None


def build_run_markdown(
    db: Any,
    run_row: Dict[str, Any],
    *,
    live_diff: Optional[Dict[str, Any]] = None,
) -> str:
    run_id = run_row["id"]
    iteration = int(run_row.get("iteration") or 1)
    detail = serialize_run_detail(db, run_row)
    input_spec = detail.get("input_spec") or {}
    repo_row = db.get_repo(run_row["repo_id"])
    repo = parse_repo_row(repo_row) if repo_row else {}

    decompose_step, decompose = _latest_output(db, run_id, "decompose", iteration)
    if decompose is None:
        _, decompose = _latest_output(db, run_id, "decompose")
    verify_step, verify_output = _latest_output(db, run_id, "verify_diff", iteration)
    if verify_output is None:
        _, verify_output = _latest_output(db, run_id, "verify_diff")
    review_step, review = _latest_output(db, run_id, "review", iteration)
    if review is None:
        _, review = _latest_output(db, run_id, "review")
    gate_step, gate = _latest_output(db, run_id, "gate_eval", iteration)
    if gate is None:
        _, gate = _latest_output(db, run_id, "gate_eval")

    verify_output = verify_output or {}
    verify = verify_output.get("verify") or {}
    recorded_diff = verify_output.get("diff") or {}
    diff = live_diff if isinstance(live_diff, dict) and live_diff else recorded_diff
    diff_summary = diff.get("summary") or {}
    diff_files = diff.get("files") or []

    lines: List[str] = []
    title = detail.get("title") or run_id
    lines.append(f"# Run 归档报告：{title}")
    lines.append("")
    lines.append("## 任务元信息")
    lines.append("")
    lines.append(f"- Run ID：`{run_id}`")
    source = (
        f"Jira `{detail.get('source_key')}`"
        if detail.get("source_type") == "jira"
        else "手动输入"
    )
    lines.append(f"- 来源：{source}")
    lines.append(f"- 仓库：`{detail.get('repo_id')}`")
    branch = detail.get("base_branch") or ""
    if detail.get("feature_branch"):
        branch = f"{branch} ← {detail.get('feature_branch')}"
    lines.append(f"- 分支：`{branch}`")
    lines.append(f"- 执行模式：`{detail.get('execution_mode') or 'auto'}`")
    lines.append(f"- 状态：`{detail.get('status')}`")
    lines.append(f"- 当前阶段：`{detail.get('current_stage') or '—'}`")
    lines.append(f"- 迭代轮次：{iteration}")
    lines.append(f"- 风险分：{detail.get('risk_score') if detail.get('risk_score') is not None else '—'}")
    lines.append(f"- 耗时：{_format_duration(detail.get('duration_ms'))}")
    lines.append(f"- 创建时间：{detail.get('created_at') or '—'}")
    lines.append(f"- 完成时间：{detail.get('finished_at') or '—'}")
    if detail.get("worktree_path"):
        lines.append(f"- Worktree：`{detail.get('worktree_path')}`")
    group_info = detail.get("group")
    if isinstance(group_info, dict) and group_info.get("id"):
        lines.append(
            f"- 所属任务组：{group_info.get('title') or group_info.get('id')} "
            f"(`{group_info.get('id')}`)"
        )
    if detail.get("error_message"):
        lines.append(f"- 错误信息：{_cell(detail.get('error_message'))}")
    lines.append("")

    lines.append("## 需求信息")
    lines.append("")
    lines.append(f"### 标题\n\n{input_spec.get('title') or title}\n")
    description = input_spec.get("description") or ""
    lines.append("### 需求正文\n")
    lines.append(description.strip() if description and description.strip() else "（无正文）")
    lines.append("")
    acceptance = input_spec.get("acceptance_criteria") or []
    if acceptance:
        lines.append("### 验收点\n")
        for item in acceptance:
            lines.append(f"- {item}")
        lines.append("")

    lines.append("## 需求拆解")
    lines.append("")
    if not decompose:
        lines.append("尚无拆解结果。")
    else:
        lines.append(f"- 摘要：{decompose.get('summary') or '（无摘要）'}")
        affected = decompose.get("affected_files") or []
        if affected:
            lines.append(f"- 预计涉及文件：{', '.join(f'`{item}`' for item in affected)}")
        open_questions = decompose.get("open_questions") or []
        qa_items = (detail.get("decompose_qa") or {}).get("items") or []
        qa_has_answers = any(
            (item.get("status") or "pending") != "pending"
            or str(item.get("answer") or "").strip()
            for item in qa_items
        )
        if qa_items and qa_has_answers:
            lines.append("- 待人工确认点：")
            lines.append("")
            lines.append("| ID | 分类 | 阻塞 | 问题 | 状态 | 确认结论 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for item in qa_items:
                category = item.get("category") or "general"
                status = item.get("status") or "pending"
                answer = str(item.get("answer") or "").strip()
                if answer:
                    conclusion = answer
                elif status == "adopt_recommended":
                    conclusion = (
                        str(item.get("recommended_answer") or "").strip()
                        or "采纳 AI 推荐方案"
                    )
                else:
                    conclusion = "—"
                lines.append(
                    f"| {_cell(item.get('id'))} | "
                    f"{_cell(QUESTION_CATEGORY_LABELS.get(category, category))} | "
                    f"{'是' if item.get('blocking') else '否'} | "
                    f"{_cell(item.get('question'))} | "
                    f"{_cell(QUESTION_STATUS_LABELS.get(status, status))} | "
                    f"{_cell(conclusion)} |"
                )
        elif open_questions:
            lines.append("- 待人工确认点：")
            for question in open_questions:
                lines.append(f"  - {question}")
        risks = decompose.get("risks") or []
        if risks:
            lines.append("- 风险点：")
            for risk in risks:
                lines.append(f"  - {risk}")
        subtasks = decompose.get("subtasks") or []
        if subtasks:
            lines.append("")
            lines.append("| # | 子任务 | 说明 | 涉及文件 |")
            lines.append("| --- | --- | --- | --- |")
            for index, task in enumerate(subtasks, start=1):
                files = task.get("files") or []
                lines.append(
                    f"| {index} | {_cell(task.get('title'))} | "
                    f"{_cell(task.get('description'))} | {_cell(', '.join(files))} |"
                )
        acceptance_list = decompose.get("acceptance_criteria") or []
        if acceptance_list:
            lines.append("")
            lines.append("拆解验收点：")
            for item in acceptance_list:
                lines.append(f"- {item}")
    lines.append("")

    lines.append("## 代码变更（Diff）")
    lines.append("")
    if not diff:
        lines.append("暂无 Diff 记录。")
    else:
        lines.append(
            f"- 变更文件数：{diff_summary.get('files_changed', len(diff_files))}，"
            f"新增行：{diff_summary.get('insertions', 0)}，"
            f"删除行：{diff_summary.get('deletions', 0)}"
        )
        sensitive_hits = diff_summary.get("sensitive_hits") or []
        if sensitive_hits:
            lines.append(
                f"- 敏感路径命中：{', '.join(f'`{item}`' for item in sensitive_hits)}"
            )
        commits = diff.get("commits") or []
        if commits:
            lines.append("- 提交记录：")
            for commit in commits:
                lines.append(
                    f"  - `{str(commit.get('hash') or '')[:7]}` {_cell(commit.get('message'))}"
                )
        if diff_files:
            lines.append("")
            lines.append("| 文件 | 状态 | 新增 | 删除 | 敏感 |")
            lines.append("| --- | --- | --- | --- | --- |")
            for item in diff_files:
                lines.append(
                    f"| `{_cell(item.get('path'))}` | {_cell(item.get('status'))} | "
                    f"{item.get('insertions', 0)} | {item.get('deletions', 0)} | "
                    f"{'是' if item.get('is_sensitive') else '否'} |"
                )
    lines.append("")

    lines.append("## 构建验证")
    lines.append("")
    if not verify:
        lines.append("暂无构建验证记录。")
    else:
        exit_code = verify.get("exit_code")
        lines.append(f"- 退出码：{exit_code if exit_code is not None else '—'}")
        if verify.get("timed_out"):
            lines.append("- 结果：超时")
        commands = verify.get("commands") or []
        if commands:
            lines.append("")
            lines.append("| 命令 | 退出码 | 耗时 |")
            lines.append("| --- | --- | --- |")
            for command in commands:
                lines.append(
                    f"| `{_cell(command.get('command'))}` | "
                    f"{command.get('exit_code', 0)} | "
                    f"{_format_duration(command.get('duration_ms'))} |"
                )
    lines.append("")

    lines.append("## 审查报告")
    lines.append("")
    if not review:
        lines.append("尚无审查报告。")
    else:
        lines.append(f"- 摘要：{review.get('summary') or '（无摘要）'}")
        lines.append(f"- 风险分：{review.get('risk_score', 0)}")
        lines.append(
            f"- 需求覆盖：{review.get('requirement_coverage') or 'unknown'}"
        )
        lines.append(f"- 建议：{review.get('recommendation') or '—'}")
        questions = review.get("questions") or []
        if questions:
            lines.append("")
            lines.append("### 审查疑问点")
            lines.append("")
            lines.append("| ID | 严重度 | 位置 | 标题 | 详情 | 建议 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for question in questions:
                location = question.get("file") or ""
                if question.get("line") is not None:
                    location = f"{location}:{question.get('line')}"
                lines.append(
                    f"| {_cell(question.get('id'))} | {_cell(question.get('severity'))} | "
                    f"{_cell(location)} | {_cell(question.get('title'))} | "
                    f"{_cell(question.get('detail'))} | {_cell(question.get('suggestion'))} |"
                )
        test_gaps = review.get("test_gaps") or []
        if test_gaps:
            lines.append("")
            lines.append("测试缺口：")
            for gap in test_gaps:
                lines.append(f"- {gap}")
        checklist_results = review.get("checklist_results") or []
        if checklist_results:
            lines.append("")
            lines.append("### Checklist 核对结果")
            lines.append("")
            lines.append("| 核对项 | 状态 | 说明 |")
            lines.append("| --- | --- | --- |")
            for item in checklist_results:
                lines.append(
                    f"| {_cell(item.get('item'))} | {_cell(item.get('status'))} | "
                    f"{_cell(item.get('note'))} |"
                )
    lines.append("")

    lines.append("## 门禁判定")
    lines.append("")
    if not gate:
        lines.append("尚无门禁判定结果。")
    else:
        lines.append(f"- 结论：{'通过' if gate.get('passed') else '未通过'}")
        lines.append(f"- 决策状态：{gate.get('status') or gate.get('decision') or '—'}")
        lines.append(f"- 摘要：{gate.get('summary') or '（无摘要）'}")
        if gate.get("risk_threshold") is not None:
            lines.append(f"- 风险分阈值：{gate.get('risk_threshold')}")
        hits = gate.get("hits") or []
        if hits:
            lines.append("")
            lines.append("命中规则：")
            for hit in hits:
                lines.append(
                    f"- [{hit.get('type') or 'rule'}] **{hit.get('key')}**："
                    f"{_cell(hit.get('message'))}"
                )
        merge = gate.get("merge")
        if isinstance(merge, dict) and merge:
            lines.append("")
            lines.append(
                f"- 本地合并：策略 `{merge.get('strategy')}`，"
                f"commit `{str(merge.get('commit_hash') or '')[:12]}`"
            )
        if gate.get("merge_error"):
            lines.append(f"- 合并错误：{_cell(gate.get('merge_error'))}")
    lines.append("")

    lines.append("## 人工操作审计记录")
    lines.append("")
    actions = detail.get("human_actions") or []
    if not actions:
        lines.append("暂无人工作业记录。")
    else:
        lines.append("| 时间 | 轮次 | 动作 | 备注 |")
        lines.append("| --- | --- | --- | --- |")
        for action in actions:
            lines.append(
                f"| {_cell(action.get('created_at'))} | {action.get('iteration', 1)} | "
                f"{_cell(action.get('action'))} | {_cell(action.get('comment'))} |"
            )
    lines.append("")
    builder_note = ""
    if repo and live_diff:
        builder_note = "Diff 数据来源：实时 Worktree 采集。"
    elif repo and recorded_diff:
        builder_note = "Diff 数据来源：verify_diff 节点记录（Worktree 可能已清理）。"
    if builder_note:
        lines.append(f"> {builder_note}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
