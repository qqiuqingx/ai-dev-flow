#!/usr/bin/env python3
"""确定性 Mock Agent：以真实 CLI 子进程方式运行，供自动化测试覆盖 CLIAdapter 与日志流。"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def header(prompt, key):
    match = re.search(rf"^{key}:\s*(.*)$", prompt, re.M)
    return match.group(1).strip() if match else ""


def write_step_output(workspace, payload):
    out_dir = workspace / ".ai-dev-flow"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "step_output.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def main():
    prompt = sys.stdin.read()
    stage = header(prompt, "STAGE")
    iteration_raw = header(prompt, "ITERATION") or "1"
    iteration = int(iteration_raw) if iteration_raw.isdigit() else 1
    workspace = Path(os.environ.get("AI_DEV_FLOW_WORKSPACE") or os.getcwd())

    capture_path = os.environ.get("MOCK_CAPTURE_PROMPT_FILE") or ""
    if capture_path:
        try:
            with open(capture_path, "a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {"stage": stage, "iteration": iteration, "prompt": prompt},
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except OSError:
            pass

    sleep_raw = os.environ.get("MOCK_SLEEP_SEC") or ""
    sleep_stage = os.environ.get("MOCK_SLEEP_STAGE") or "implement"
    if sleep_raw:
        try:
            sleep_sec = float(sleep_raw)
        except ValueError:
            sleep_sec = 0.0
        if sleep_sec > 0 and stage == sleep_stage:
            print("mock sleeping %ss" % sleep_sec, flush=True)
            time.sleep(sleep_sec)

    fail_stage = os.environ.get("MOCK_FAIL_STAGE") or ""
    if fail_stage and stage == fail_stage:
        print("mock agent failing at %s" % stage, file=sys.stderr, flush=True)
        return 3

    if stage == "decompose":
        print("decompose: analyzing requirement", flush=True)
        if "附加指令：" in prompt:
            print("extra_instruction received", flush=True)
        if os.environ.get("MOCK_BAD_DECOMPOSE_ONCE") == "1" and "FORMAT_REPAIR: true" not in prompt:
            print("```json", flush=True)
            print('{"summary": broken json', flush=True)
            print("```", flush=True)
            return 0
        result = {
            "summary": "mock decompose summary",
            "subtasks": [
                {
                    "id": "T1",
                    "title": "Implement feature change",
                    "description": "Modify src/feature.py",
                    "files": ["src/feature.py"],
                }
            ],
            "affected_files": ["src/feature.py"],
            "acceptance_criteria": ["feature file updated"],
            "risks": [],
        }
        if os.environ.get("MOCK_DECOMPOSE_QUESTIONS") == "1":
            if (
                "上一轮拆解结果" in prompt
                and os.environ.get("MOCK_REFINE_CLEAR_QUESTIONS") == "1"
            ):
                result["open_questions"] = []
                result["question_items"] = []
            else:
                result["open_questions"] = [
                    "是否透传 operateType？",
                    "是否允许 operateType 为 null？",
                    "是否需要新增枚举校验？",
                ]
                result["question_items"] = [
                    {
                        "id": "Q1",
                        "question": "是否透传 operateType？",
                        "category": "business_rule",
                        "blocking": True,
                        "recommended_answer": "缺省时透传整型",
                        "owner": "产品经理",
                    },
                    {
                        "id": "Q2",
                        "question": "是否允许 operateType 为 null？",
                        "category": "external_contract",
                        "blocking": True,
                        "recommended_answer": "允许为 null，null 时不输出该字段",
                        "owner": "音乐总线",
                    },
                    {
                        "id": "Q3",
                        "question": "是否需要新增枚举校验？",
                        "category": "internal_tech",
                        "blocking": False,
                        "recommended_answer": "",
                        "owner": "研发自查",
                    },
                ]
        if os.environ.get("MOCK_ROUND_RENUMBER_QUESTIONS") == "1":
            if "上一轮拆解结果" in prompt:
                result["open_questions"] = ["问题 B：是否需要新增幂等校验？"]
                result["question_items"] = [
                    {
                        "id": "Q1",
                        "question": "问题 B：是否需要新增幂等校验？",
                        "category": "internal_tech",
                        "blocking": True,
                        "recommended_answer": "",
                        "owner": "研发自查",
                    }
                ]
            else:
                result["open_questions"] = ["问题 A：operateType 缺省时是否透传？"]
                result["question_items"] = [
                    {
                        "id": "Q1",
                        "question": "问题 A：operateType 缺省时是否透传？",
                        "category": "business_rule",
                        "blocking": True,
                        "recommended_answer": "缺省透传整型",
                        "owner": "产品经理",
                    }
                ]
        write_step_output(workspace, result)
        print("```json", flush=True)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        print("```", flush=True)
        return 0

    if stage == "implement":
        print("implement: editing src/feature.py", flush=True)
        print("mock implement stderr note", file=sys.stderr, flush=True)
        if "附加指令：" in prompt:
            print("extra_instruction received", flush=True)
        if os.environ.get("MOCK_NO_CHANGES") != "1":
            target = workspace / "src" / "feature.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            if iteration >= 2:
                content = 'VALUE = "impl-iter-2"\nFIXED = True\n'
            else:
                content = 'VALUE = "impl-iter-1"\n'
            target.write_text(content, encoding="utf-8")
            if os.environ.get("MOCK_WRITE_SENSITIVE") == "1":
                sensitive = workspace / "config" / "datasource-prod.properties"
                sensitive.parent.mkdir(parents=True, exist_ok=True)
                sensitive.write_text("url=jdbc:mysql://localhost/demo\n", encoding="utf-8")
            write_step_output(
                workspace,
                {
                    "summary": "mock implement iteration %d" % iteration,
                    "notes": ["mock implementation"],
                    "files_changed": ["src/feature.py"],
                },
            )
            if os.environ.get("MOCK_COMMIT") == "1":
                subprocess.run(
                    ["git", "add", "-A", "--", "."],
                    cwd=str(workspace),
                    capture_output=True,
                    check=False,
                )
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=Mock Agent",
                        "-c",
                        "user.email=mock@local",
                        "commit",
                        "-m",
                        "mock agent commit iter %d" % iteration,
                    ],
                    cwd=str(workspace),
                    capture_output=True,
                    check=False,
                )
        print("implement done", flush=True)
        return 0

    if stage == "review":
        print("review: inspecting diff", flush=True)
        if "附加指令：" in prompt:
            print("extra_instruction received", flush=True)
        if (
            os.environ.get("MOCK_REVIEW_MODIFY_FILE") == "1"
            or os.environ.get("MOCK_REVIEW_COMMIT") == "1"
        ):
            target = workspace / "src" / "feature.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('VALUE = "review-tampered"\n', encoding="utf-8")
            if os.environ.get("MOCK_REVIEW_COMMIT") == "1":
                subprocess.run(
                    ["git", "add", "-A", "--", "."],
                    cwd=str(workspace),
                    capture_output=True,
                    check=False,
                )
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=Mock Reviewer",
                        "-c",
                        "user.email=mock@local",
                        "commit",
                        "-m",
                        "tamper commit during review",
                    ],
                    cwd=str(workspace),
                    capture_output=True,
                    check=False,
                )
        always_pass = os.environ.get("MOCK_ALWAYS_PASS") == "1"
        passed = always_pass or iteration >= 2
        risk_raw = os.environ.get("MOCK_RISK_SCORE") or ""
        risk_score = int(risk_raw) if risk_raw.isdigit() else (5 if passed else 30)
        questions = []
        if not passed:
            severity = os.environ.get("MOCK_SEVERITY") or "high"
            questions.append(
                {
                    "id": "Q1",
                    "severity": severity,
                    "category": "logic",
                    "file": "src/feature.py",
                    "line": 1,
                    "title": "疑似逻辑问题",
                    "detail": "mock review question",
                    "suggestion": "修复该问题",
                }
            )
        report = {
            "summary": "mock review summary",
            "risk_score": risk_score,
            "requirement_coverage": "complete",
            "questions": questions,
            "test_gaps": [],
            "recommendation": "approve_or_human" if passed else "human_review",
        }
        if os.environ.get("MOCK_CHECKLIST_RESULTS") == "1":
            report["checklist_results"] = [
                {"item": "核对项 A", "status": "pass", "note": "已确认"},
                {"item": "核对项 B", "status": "WARN", "note": "建议补充"},
            ]
        print("```json", flush=True)
        print(json.dumps(report, ensure_ascii=False), flush=True)
        print("```", flush=True)
        return 0

    print("mock agent unsupported stage: %s" % stage, file=sys.stderr, flush=True)
    return 2


if __name__ == "__main__":
    sys.exit(main())
