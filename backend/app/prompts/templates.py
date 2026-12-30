"""拆解 / 实现 / 审查 / 格式修正提示词模板。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

OUTPUT_FILE_HINT = (
    "请将最终的结构化 JSON 结果写入工作区文件 .ai-dev-flow/step_output.json，"
    "同时在标准输出中打印同样的 JSON 代码块（```json ... ```）。"
)

DECOMPOSE_SCHEMA_HINT = """{
  "summary": "拆解摘要",
  "subtasks": [
    {"id": "T1", "title": "子任务标题", "description": "说明", "files": ["相关文件路径"]}
  ],
  "affected_files": ["预计涉及的文件路径"],
  "acceptance_criteria": ["验收点"],
  "open_questions": ["需要人工确认的疑问或拍板点（如字段类型/枚举、边界行为、缺失附件或上下游协议）"],
  "question_items": [
    {
      "id": "Q1",
      "question": "待人工确认的问题原文",
      "category": "internal_tech | external_contract | business_rule | general",
      "blocking": true,
      "recommended_answer": "AI 推荐方案（可为空字符串）",
      "owner": "建议确认方（如 产品经理 / 音乐总线 / 研发自查）"
    }
  ],
  "risks": ["技术、回归、数据或兼容性风险点"]
}"""

REVIEW_SCHEMA_HINT = """{
  "summary": "整体审查结论",
  "risk_score": 0,
  "requirement_coverage": "complete | partial | none",
  "questions": [
    {
      "id": "Q1",
      "severity": "blocker | high | medium | low | info",
      "category": "logic",
      "file": "文件路径",
      "line": 1,
      "title": "问题标题",
      "detail": "问题详情",
      "suggestion": "修改建议"
    }
  ],
  "test_gaps": ["测试缺口"],
  "recommendation": "approve_or_human | human_review | reject",
  "checklist_results": [
    {"item": "核对项原文", "status": "pass | warn | fail | na", "note": "核对说明"}
  ]
}"""


def _guidelines_block(guidelines: Optional[str]) -> str:
    text = (guidelines or "").strip()
    if not text:
        return ""
    return f"\n仓库与团队规范（必须遵守）：\n{text}\n"


def _review_checklist_block(review_checklist: Optional[List[str]]) -> str:
    items: List[str] = []
    for raw in review_checklist or []:
        item = str(raw or "").strip()
        if item and item not in items:
            items.append(item)
    if not items:
        return ""
    lines = "\n".join(f"- {item}" for item in items)
    return (
        "\n审查核对清单（必须逐项核对并给出结论）：\n"
        f"{lines}\n"
        "请在输出 JSON 中提供 checklist_results 数组，逐项对应以上核对项，每项格式："
        '{"item": "核对项原文", "status": "pass|warn|fail|na", "note": "简要说明"}。\n'
    )


def build_decompose_prompt(
    requirement: Dict[str, Any],
    iteration: int = 1,
    extra_instruction: Optional[str] = None,
    guidelines: Optional[str] = None,
    previous_decompose: Optional[Dict[str, Any]] = None,
    qa_resolutions: Optional[List[str]] = None,
) -> str:
    extra_block = f"\n附加指令：\n{extra_instruction}\n" if extra_instruction else ""
    guidelines_block = _guidelines_block(guidelines)
    previous_block = ""
    if previous_decompose:
        previous_block = (
            "\n上一轮拆解结果（用于收敛修改，请在此基础上更新）：\n"
            + json.dumps(previous_decompose, ensure_ascii=False, indent=2)
            + "\n"
        )
    qa_block = ""
    if qa_resolutions:
        resolution_lines = "\n".join(
            f"- {str(item).strip()}" for item in qa_resolutions if str(item).strip()
        )
        if resolution_lines:
            qa_block = (
                "\n人工已确认的答复与收敛要求：\n"
                f"{resolution_lines}\n"
                "请严格遵守以上已确认结论：\n"
                "1. 严格采纳已拍板（confirmed）、采纳推荐（adopt_recommended）和暂缓/Mock（deferred）结论，"
                "据此更新 summary、subtasks、affected_files、acceptance_criteria；\n"
                "2. 从新一轮 open_questions 和 question_items 中移除已解决的问题，"
                "仅保留仍需确认的剩余问题或新发现的关键疑问。\n"
            )
    return f"""STAGE: decompose
ITERATION: {iteration}
SOURCE_KEY: {requirement.get('source_key') or ''}

你是一名资深研发工程师，请对下面的需求进行拆解分析。

需求来源：{requirement.get('source_type')}
需求标题：{requirement.get('title')}
需求正文：
{requirement.get('description') or ''}

验收点：
{json.dumps(requirement.get('acceptance_criteria') or [], ensure_ascii=False)}
讨论评论：
{json.dumps(requirement.get('comments') or [], ensure_ascii=False)}
元信息：
{json.dumps(requirement.get('metadata') or {}, ensure_ascii=False)}
{guidelines_block}{previous_block}{qa_block}{extra_block}
请将需要人工拍板或需求描述不明确的点（如缺失附件、字段类型/默认值、接口边界）单独列入 open_questions，将技术/兼容/回归隐患列入 risks。
同时为每个待确认点输出 question_items，标注 category（internal_tech / external_contract / business_rule / general）、blocking、recommended_answer 与 owner，并确保 open_questions 与 question_items 一一对应。
请输出如下结构的 JSON（严格遵守字段类型与枚举）：
{DECOMPOSE_SCHEMA_HINT}

{OUTPUT_FILE_HINT}
"""


def build_implement_prompt(
    run: Dict[str, Any],
    requirement: Dict[str, Any],
    decompose: Optional[Dict[str, Any]],
    iteration: int,
    previous_review: Optional[Dict[str, Any]] = None,
    human_comments: Optional[List[str]] = None,
    decompose_comments: Optional[List[str]] = None,
    extra_instruction: Optional[str] = None,
    guidelines: Optional[str] = None,
) -> str:
    parts: List[str] = [
        "STAGE: implement",
        f"ITERATION: {iteration}",
        f"SOURCE_KEY: {run.get('source_key') or ''}",
        "",
        "请在当前工作区（独立 Git Worktree）内完成代码修改。",
        "",
        f"需求标题：{requirement.get('title')}",
        "需求正文：",
        requirement.get("description") or "",
        "",
        "需求拆解结果：",
        json.dumps(decompose or {}, ensure_ascii=False, indent=2),
        "",
    ]
    guideline_text = (guidelines or "").strip()
    if guideline_text:
        parts.append("仓库与团队规范（必须遵守）：")
        parts.append(guideline_text)
        parts.append("")
    if decompose_comments:
        parts.append("人工确认拆解说明（含待确认点答复，请严格遵循）：")
        for comment in decompose_comments:
            parts.append(f"- {comment}")
        parts.append("")
    if previous_review:
        parts.append("上一轮审查报告：")
        parts.append(json.dumps(previous_review, ensure_ascii=False, indent=2))
        parts.append("")
    if human_comments:
        parts.append("人工打回意见（本轮必须修复）：")
        for comment in human_comments:
            parts.append(f"- {comment}")
        parts.append("")
    if extra_instruction:
        parts.append("附加指令：")
        parts.append(extra_instruction)
        parts.append("")
    parts.append(
        "要求：\n"
        "1. 直接在工作区内修改或新增文件完成需求；\n"
        "2. 修改必须针对上一轮审查问题与人工意见进行增量修复；\n"
        "3. 完成后可自行 git commit，也可交由系统自动提交；\n"
        f"4. 如提供结构化输出，请写入 .ai-dev-flow/step_output.json，格式："
        '{"summary": "实现摘要", "notes": ["说明"], "files_changed": ["文件路径"]}。'
    )
    return "\n".join(parts) + "\n"


def build_review_prompt(
    run: Dict[str, Any],
    requirement: Dict[str, Any],
    decompose: Optional[Dict[str, Any]],
    verify_result: Optional[Dict[str, Any]],
    diff_payload: Optional[Dict[str, Any]],
    iteration: int,
    extra_instruction: Optional[str] = None,
    guidelines: Optional[str] = None,
    review_checklist: Optional[List[str]] = None,
) -> str:
    diff = diff_payload or {}
    summary = diff.get("summary") or {}
    files = diff.get("files") or []
    patch_text = "\n".join(
        f"--- {item.get('path')} ({item.get('status')}, +{item.get('insertions', 0)}/-{item.get('deletions', 0)})\n{item.get('patch', '')}"
        for item in files
    )
    extra_block = f"\n附加指令：\n{extra_instruction}\n" if extra_instruction else ""
    guidelines_block = _guidelines_block(guidelines)
    checklist_block = _review_checklist_block(review_checklist)
    return f"""STAGE: review
ITERATION: {iteration}
SOURCE_KEY: {run.get('source_key') or ''}

请作为一名严格的代码审查者，对本次变更进行审查并输出结构化审查报告。

需求标题：{requirement.get('title')}
需求正文：
{requirement.get('description') or ''}
验收点：
{json.dumps(requirement.get('acceptance_criteria') or [], ensure_ascii=False)}
拆解结果：
{json.dumps(decompose or {}, ensure_ascii=False)}

验证命令结果：
{json.dumps(verify_result or {}, ensure_ascii=False)}
变更统计：
{json.dumps(summary, ensure_ascii=False)}
{guidelines_block}{checklist_block}{extra_block}
代码 Diff：
{patch_text}

请输出如下结构的 JSON（严格遵守字段类型与枚举，risk_score 为 0~100 的整数）：
{REVIEW_SCHEMA_HINT}

{OUTPUT_FILE_HINT}
"""


def build_repair_prompt(stage: str, raw_output: str, error_text: str, schema_hint: str) -> str:
    return f"""STAGE: {stage}
FORMAT_REPAIR: true

你的上一次输出不符合要求的结构化 JSON Schema，这是格式修正重试。
校验错误：
{error_text}

上一次原始输出（可能被截断）：
{raw_output[:6000]}

请仅重新输出一个严格符合以下 Schema 的合法 JSON（不要包含多余解释文字，并写入 .ai-dev-flow/step_output.json）：
{schema_hint}
"""
