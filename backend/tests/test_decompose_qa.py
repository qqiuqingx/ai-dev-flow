import json

from app.db.database import Database
from app.db.models import DecomposeResult
from app.db.serializers import build_decompose_qa_view, serialize_run_detail
from helpers import (
    all_stages,
    create_run,
    find_step,
    register_repo,
    setup_mock_profile,
    wait_for_run,
)


def test_decompose_result_question_items_bidirectional_compat():
    # 仅提供 open_questions（存量字符串/对象混合）：自动生成 Q1..Qn 的 question_items
    legacy = DecomposeResult.model_validate(
        {
            "summary": "旧版拆解",
            "open_questions": [
                "operateType 缺省时是否不传给下游？",
                {
                    "question": "是否需要校验枚举值范围",
                    "suggestion": "先透传整型",
                    "category": "external_contract",
                    "blocking": False,
                    "owner": "音乐总线",
                },
                {"question": "老数据是否兼容", "recommended_answer": "保持兼容"},
            ],
            "risks": ["下游超时可能影响主链路"],
        }
    )
    assert legacy.open_questions == [
        "operateType 缺省时是否不传给下游？",
        "是否需要校验枚举值范围（建议：先透传整型）",
        "老数据是否兼容",
    ]
    assert [item.id for item in legacy.question_items] == ["Q1", "Q2", "Q3"]
    assert legacy.question_items[0].category == "general"
    assert legacy.question_items[0].blocking is True
    assert legacy.question_items[0].recommended_answer == ""
    assert legacy.question_items[1].category == "external_contract"
    assert legacy.question_items[1].blocking is False
    assert legacy.question_items[1].recommended_answer == "先透传整型"
    assert legacy.question_items[1].owner == "音乐总线"
    assert legacy.question_items[2].recommended_answer == "保持兼容"

    # 仅提供 question_items：自动派生 open_questions，并归一化非法枚举
    only_items = DecomposeResult.model_validate(
        {
            "question_items": [
                {
                    "id": "Q7",
                    "question": "字段是否必填？",
                    "category": "UNKNOWN",
                    "blocking": "false",
                    "recommended_answer": "非必填",
                },
                "遗留字符串问题",
            ]
        }
    )
    assert only_items.question_items[0].id == "Q7"
    assert only_items.question_items[0].category == "general"
    assert only_items.question_items[0].blocking is False
    assert only_items.question_items[1].question == "遗留字符串问题"
    assert only_items.open_questions == ["字段是否必填？（建议：非必填）", "遗留字符串问题"]

    # 完全不提供时为默认空列表
    empty = DecomposeResult.model_validate({"summary": "空"})
    assert empty.open_questions == []
    assert empty.question_items == []

    # 空列表 [] 也应触发双向补齐：open_questions 有值但 question_items 为空
    questions_with_empty_items = DecomposeResult.model_validate(
        {"open_questions": ["问题甲"]}
        | {"question_items": []}
    )
    assert questions_with_empty_items.question_items[0].question == "问题甲"
    assert questions_with_empty_items.question_items[0].id == "Q1"
    assert questions_with_empty_items.open_questions == ["问题甲"]

    # 空列表 [] 也应触发双向补齐：question_items 有值但 open_questions 为空
    items_with_empty_questions = DecomposeResult.model_validate(
        {
            "open_questions": [],
            "question_items": [
                {
                    "id": "Q9",
                    "question": "问题乙",
                    "recommended_answer": "推荐乙",
                }
            ],
        }
    )
    assert items_with_empty_questions.question_items[0].id == "Q9"
    assert items_with_empty_questions.open_questions == ["问题乙（建议：推荐乙）"]


def test_build_decompose_qa_view_maps_legacy_open_questions_and_saved_drafts(tmp_path):
    db = Database(tmp_path / "qa-legacy.db")
    run_id = "run_legacy_001"
    db.create_run(
        {
            "id": run_id,
            "source_type": "manual",
            "title": "存量拆解兼容",
            "repo_id": "demo",
            "base_branch": "main",
            "stage_agents": {},
        }
    )
    db.create_step(
        {
            "id": "step_0001",
            "run_id": run_id,
            "stage": "decompose",
            "iteration": 1,
            "attempt": 1,
            "status": "SUCCEEDED",
            "output": {"summary": "存量输出", "open_questions": ["问题一", "问题二"]},
        }
    )

    view = build_decompose_qa_view(db, run_id)
    assert view["step_id"] == "step_0001"
    assert [item["id"] for item in view["items"]] == ["Q1", "Q2"]
    assert all(item["category"] == "general" for item in view["items"])
    assert all(item["blocking"] is True for item in view["items"])
    assert all(item["status"] == "pending" for item in view["items"])
    assert view["stats"] == {
        "total": 2,
        "pending": 2,
        "confirmed": 0,
        "adopt_recommended": 0,
        "deferred": 0,
        "blocking_pending": 2,
    }

    db.upsert_decompose_qa(
        run_id,
        "step_0001",
        [
            {
                "question_id": "Q2",
                "question_text": "问题二",
                "status": "confirmed",
                "answer": "已确认",
            }
        ],
    )
    view2 = build_decompose_qa_view(db, run_id)
    assert view2["items"][1]["status"] == "confirmed"
    assert view2["items"][1]["answer"] == "已确认"
    assert view2["items"][1]["updated_at"] is not None
    assert view2["stats"]["pending"] == 1
    assert view2["stats"]["confirmed"] == 1
    assert view2["stats"]["blocking_pending"] == 1

    detail = serialize_run_detail(db, db.get_run(run_id))
    assert detail["decompose_qa"]["stats"]["total"] == 2


def test_decompose_qa_draft_save_validation_and_markdown_export(
    client, make_git_repo
):
    repo = make_git_repo("qa-draft-repo")
    register_repo(client, repo_id="qa-draft-repo", local_path=repo)
    setup_mock_profile(
        client,
        "mock-cli",
        env={"MOCK_DECOMPOSE_QUESTIONS": "1", "MOCK_ALWAYS_PASS": "1"},
    )
    run = create_run(
        client,
        "qa-draft-repo",
        all_stages("mock-cli"),
        title="拆解 Q&A 草稿测试",
        source_key="CSP-1219",
        execution_mode="pause_after_decompose",
    )
    run_id = run["id"]
    detail = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    qa = detail["decompose_qa"]
    step_id = qa["step_id"]
    assert step_id
    assert qa["stats"]["total"] == 3
    assert qa["stats"]["pending"] == 3
    assert qa["stats"]["blocking_pending"] == 2
    items = {item["id"]: item for item in qa["items"]}
    assert items["Q1"]["category"] == "business_rule"
    assert items["Q1"]["owner"] == "产品经理"
    assert items["Q1"]["recommended_answer"] == "缺省时透传整型"
    assert items["Q2"]["category"] == "external_contract"
    assert items["Q3"]["blocking"] is False

    # 导出默认仅待确认，按分类分组并包含外协确认模板
    export_resp = client.get("/api/v1/runs/%s/decompose-qa/export" % run_id)
    assert export_resp.status_code == 200, export_resp.text
    export_data = export_resp.json()["data"]
    assert export_data["count"] == 3
    assert export_data["step_id"] == step_id
    markdown = export_data["markdown"]
    assert "拆解 Q&A 草稿测试" in markdown
    assert "CSP-1219" in markdown
    assert run_id in markdown
    assert "Q1" in markdown and "Q3" in markdown
    assert "是否透传 operateType？" in markdown
    assert "建议确认方：产品经理" in markdown
    assert "缺省时透传整型" in markdown
    assert "答复模板" in markdown
    assert "业务拍板" in markdown

    filtered = client.get(
        "/api/v1/runs/%s/decompose-qa/export" % run_id,
        params={"category": "external_contract"},
    )
    assert filtered.status_code == 200
    filtered_data = filtered.json()["data"]
    assert filtered_data["count"] == 1
    assert "是否允许 operateType 为 null？" in filtered_data["markdown"]
    assert "是否透传 operateType？" not in filtered_data["markdown"]

    # 保存草稿并校验状态更新
    save_resp = client.put(
        "/api/v1/runs/%s/decompose-qa" % run_id,
        json={
            "step_id": step_id,
            "answers": [
                {"question_id": "Q1", "status": "confirmed", "answer": "透传整型"},
                {
                    "question_id": "Q2",
                    "status": "adopt_recommended",
                    "answer": "允许为 null，null 不输出",
                },
                {"question_id": "Q3", "status": "deferred", "answer": ""},
            ],
        },
    )
    assert save_resp.status_code == 200, save_resp.text
    saved_view = save_resp.json()["data"]
    assert saved_view["stats"]["pending"] == 0
    assert saved_view["stats"]["confirmed"] == 1
    assert saved_view["stats"]["adopt_recommended"] == 1
    assert saved_view["stats"]["deferred"] == 1
    assert saved_view["stats"]["blocking_pending"] == 0

    # GET /runs/{id} 回显已保存草稿
    detail2 = client.get("/api/v1/runs/%s" % run_id).json()["data"]
    echoed = {item["id"]: item for item in detail2["decompose_qa"]["items"]}
    assert echoed["Q1"]["status"] == "confirmed"
    assert echoed["Q1"]["answer"] == "透传整型"
    assert echoed["Q2"]["status"] == "adopt_recommended"
    assert echoed["Q3"]["status"] == "deferred"

    # 再次导出全部条目时展示当前状态与答复
    export_all = client.get(
        "/api/v1/runs/%s/decompose-qa/export" % run_id,
        params={"only_pending": "false"},
    )
    all_data = export_all.json()["data"]
    assert all_data["count"] == 3
    assert "**当前答复**：透传整型" in all_data["markdown"]
    assert "状态：已拍板" in all_data["markdown"]

    # 非法参数校验
    bad_status = client.put(
        "/api/v1/runs/%s/decompose-qa" % run_id,
        json={"answers": [{"question_id": "Q1", "status": "nonsense"}]},
    )
    assert bad_status.status_code == 422
    assert bad_status.json()["code"] == "VALIDATION_ERROR"

    unknown_qid = client.put(
        "/api/v1/runs/%s/decompose-qa" % run_id,
        json={"answers": [{"question_id": "Q99", "status": "confirmed"}]},
    )
    assert unknown_qid.status_code == 422
    assert unknown_qid.json()["code"] == "VALIDATION_ERROR"

    unknown_step = client.put(
        "/api/v1/runs/%s/decompose-qa" % run_id,
        json={"step_id": "step_9999", "answers": []},
    )
    assert unknown_step.status_code == 404

    missing_run = client.put(
        "/api/v1/runs/run_20990101_999/decompose-qa", json={"answers": []}
    )
    assert missing_run.status_code == 404

    # 非 WAITING_DECOMPOSE_CONFIRM 状态返回 409
    other = create_run(
        client,
        "qa-draft-repo",
        all_stages("mock-cli"),
        execution_mode="step_by_step",
    )
    wait_for_run(client, other["id"], "WAITING_NEXT_STEP")
    conflict_resp = client.put(
        "/api/v1/runs/%s/decompose-qa" % other["id"],
        json={"answers": []},
    )
    assert conflict_resp.status_code == 409
    assert conflict_resp.json()["code"] == "CONFLICT"


def test_refine_decompose_validates_and_reruns_with_previous_context(
    client, make_git_repo, tmp_path
):
    repo = make_git_repo("refine-repo")
    register_repo(client, repo_id="refine-repo", local_path=repo)
    capture_file = tmp_path / "refine-prompts.jsonl"
    env = {
        "MOCK_DECOMPOSE_QUESTIONS": "1",
        "MOCK_REFINE_CLEAR_QUESTIONS": "1",
        "MOCK_ALWAYS_PASS": "1",
        "MOCK_CAPTURE_PROMPT_FILE": str(capture_file),
    }
    setup_mock_profile(client, "mock-cli", env=env)
    setup_mock_profile(client, "mock-cli-decompose-2", env=env)
    setup_mock_profile(
        client,
        "review-only",
        supported_stages=["review"],
        env={"MOCK_ALWAYS_PASS": "1"},
    )

    run = create_run(
        client,
        "refine-repo",
        all_stages("mock-cli"),
        execution_mode="pause_after_decompose",
    )
    run_id = run["id"]
    detail = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    initial_step_id = detail["decompose_qa"]["step_id"]
    assert find_step(detail, "decompose", iteration=1, status="SUCCEEDED", attempt=1)

    # 无任何有效答复与补充说明 -> 422
    empty = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={"action": "refine_decompose"},
    )
    assert empty.status_code == 422
    assert empty.json()["code"] == "VALIDATION_ERROR"

    # 非法 override_agent
    bad_override = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "refine_decompose",
            "comment": "收敛",
            "override_agent": "review-only",
        },
    )
    assert bad_override.status_code == 400
    assert bad_override.json()["details"]["field"] == "override_agent"

    missing_override = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "refine_decompose",
            "comment": "收敛",
            "override_agent": "ghost-profile",
        },
    )
    assert missing_override.status_code == 404

    # 携带已确认答复 + 补充说明 + 切换拆解 Agent 重新拆解
    refine = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "refine_decompose",
            "comment": "请按已确认结论收敛方案",
            "override_agent": "mock-cli-decompose-2",
            "extra_instruction": "聚焦剩余待确认问题",
            "qa_answers": [
                {
                    "question_id": "Q1",
                    "status": "confirmed",
                    "answer": "operateType 缺省时透传整型",
                },
                {
                    "question_id": "Q2",
                    "status": "adopt_recommended",
                    "answer": "允许为 null，null 不输出",
                },
                {"question_id": "Q3", "status": "deferred", "answer": ""},
            ],
        },
    )
    assert refine.status_code == 200, refine.text
    refine_data = refine.json()["data"]
    assert refine_data["status"] == "RUNNING"
    assert refine_data["current_stage"] == "decompose"
    assert refine_data["override_agent"] == "mock-cli-decompose-2"

    detail2 = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    assert detail2["iteration"] == 1
    assert detail2["current_stage"] == "decompose"
    new_step = find_step(
        detail2, "decompose", iteration=1, status="SUCCEEDED", attempt=2
    )
    assert new_step["agent_profile_id"] == "mock-cli-decompose-2"
    assert detail2["latest_decompose"]["open_questions"] == []
    assert detail2["decompose_qa"]["items"] == []

    refine_actions = [
        action
        for action in detail2["human_actions"]
        if action["action"] == "refine_decompose"
    ]
    assert len(refine_actions) == 1
    payload = refine_actions[0]["payload"]
    assert payload["from_step_id"] == initial_step_id
    assert len(payload["qa_resolutions"]) == 3
    assert {item["question_id"] for item in payload["qa_resolutions"]} == {
        "Q1",
        "Q2",
        "Q3",
    }

    captured = [
        json.loads(line)
        for line in capture_file.read_text(encoding="utf-8").splitlines()
    ]
    decompose_prompts = [
        item["prompt"] for item in captured if item["stage"] == "decompose"
    ]
    assert len(decompose_prompts) >= 2
    refine_prompt = decompose_prompts[-1]
    assert "上一轮拆解结果" in refine_prompt
    assert "mock decompose summary" in refine_prompt
    assert "人工已确认的答复与收敛要求" in refine_prompt
    assert "operateType 缺省时透传整型" in refine_prompt
    assert "已拍板" in refine_prompt and "confirmed" in refine_prompt
    assert "允许为 null，null 不输出" in refine_prompt
    assert "adopt_recommended" in refine_prompt
    assert "deferred" in refine_prompt
    assert "请按已确认结论收敛方案" in refine_prompt
    assert "聚焦剩余待确认问题" in refine_prompt


def test_approve_decompose_qa_injected_into_implement_and_report(
    client, make_git_repo, tmp_path
):
    repo = make_git_repo("qa-approve-repo")
    register_repo(client, repo_id="qa-approve-repo", local_path=repo)
    capture_file = tmp_path / "qa-approve-prompts.jsonl"
    setup_mock_profile(
        client,
        "mock-cli",
        env={
            "MOCK_DECOMPOSE_QUESTIONS": "1",
            "MOCK_ALWAYS_PASS": "1",
            "MOCK_CAPTURE_PROMPT_FILE": str(capture_file),
        },
    )
    run = create_run(
        client,
        "qa-approve-repo",
        all_stages("mock-cli"),
        title="携带 Q&A 进入实现",
        execution_mode="pause_after_decompose",
    )
    run_id = run["id"]
    wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")

    approve = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "approve_decompose",
            "comment": "确认拆解并开始编码",
            "qa_answers": [
                {
                    "question_id": "Q1",
                    "status": "confirmed",
                    "answer": "operateType 缺省透传整型",
                },
                {
                    "question_id": "Q2",
                    "status": "adopt_recommended",
                    "answer": "",
                },
                {"question_id": "Q3", "status": "deferred", "answer": "先 Mock"},
            ],
        },
    )
    assert approve.status_code == 200, approve.text
    detail = wait_for_run(client, run_id, "AUTO_PASSED")
    assert detail["decompose_qa"]["stats"]["pending"] == 0
    approve_actions = [
        action
        for action in detail["human_actions"]
        if action["action"] == "approve_decompose"
    ]
    assert len(approve_actions) == 1
    snapshot = approve_actions[0]["payload"]["qa_resolutions"]
    assert len(snapshot) == 3
    assert any(item["status"] == "confirmed" for item in snapshot)

    captured = [
        json.loads(line)
        for line in capture_file.read_text(encoding="utf-8").splitlines()
    ]
    implement_prompts = [
        item["prompt"] for item in captured if item["stage"] == "implement"
    ]
    assert implement_prompts
    impl_prompt = implement_prompts[0]
    assert "人工确认拆解说明" in impl_prompt
    assert "operateType 缺省透传整型" in impl_prompt
    assert "允许为 null，null 时不输出该字段" in impl_prompt
    assert "先 Mock" in impl_prompt
    assert "confirmed" in impl_prompt
    assert "adopt_recommended" in impl_prompt
    assert "deferred" in impl_prompt
    assert "确认拆解并开始编码" in impl_prompt

    report = client.get("/api/v1/runs/%s/report?format=json" % run_id)
    assert report.status_code == 200
    markdown = report.json()["data"]["markdown"]
    assert "| ID | 分类 | 阻塞 | 问题 | 状态 | 确认结论 |" in markdown
    assert "是否透传 operateType？" in markdown
    assert "operateType 缺省透传整型" in markdown
    assert "允许为 null，null 时不输出该字段" in markdown
    assert "业务拍板" in markdown
    assert "外部契约" in markdown


def test_refine_decompose_keeps_answers_for_same_id_different_question(
    client, make_git_repo, tmp_path
):
    repo = make_git_repo("qa-multi-round-repo")
    register_repo(client, repo_id="qa-multi-round-repo", local_path=repo)
    capture_file = tmp_path / "qa-multi-round-prompts.jsonl"
    setup_mock_profile(
        client,
        "mock-cli",
        env={
            "MOCK_ROUND_RENUMBER_QUESTIONS": "1",
            "MOCK_ALWAYS_PASS": "1",
            "MOCK_CAPTURE_PROMPT_FILE": str(capture_file),
        },
    )
    run = create_run(
        client,
        "qa-multi-round-repo",
        all_stages("mock-cli"),
        title="多轮重新拆解编号复用回归",
        execution_mode="pause_after_decompose",
    )
    run_id = run["id"]
    detail = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    first_items = detail["decompose_qa"]["items"]
    assert len(first_items) == 1
    assert first_items[0]["id"] == "Q1"
    assert "问题 A" in first_items[0]["question"]

    refine = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "refine_decompose",
            "comment": "已确认问题 A，请继续收敛剩余问题",
            "qa_answers": [
                {
                    "question_id": "Q1",
                    "status": "confirmed",
                    "answer": "问题 A 确认结论：缺省透传整型",
                }
            ],
        },
    )
    assert refine.status_code == 200, refine.text

    detail2 = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    second_items = detail2["decompose_qa"]["items"]
    assert len(second_items) == 1
    assert second_items[0]["id"] == "Q1"
    assert "问题 B" in second_items[0]["question"]
    assert second_items[0]["question"] != first_items[0]["question"]

    approve = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "approve_decompose",
            "qa_answers": [
                {
                    "question_id": "Q1",
                    "status": "confirmed",
                    "answer": "问题 B 确认结论：需要新增幂等校验",
                }
            ],
        },
    )
    assert approve.status_code == 200, approve.text
    wait_for_run(client, run_id, "AUTO_PASSED")

    captured = [
        json.loads(line)
        for line in capture_file.read_text(encoding="utf-8").splitlines()
    ]
    implement_prompts = [
        item["prompt"] for item in captured if item["stage"] == "implement"
    ]
    assert implement_prompts
    impl_prompt = implement_prompts[-1]
    assert "问题 A" in impl_prompt
    assert "问题 A 确认结论：缺省透传整型" in impl_prompt
    assert "问题 B" in impl_prompt
    assert "问题 B 确认结论：需要新增幂等校验" in impl_prompt


def test_report_does_not_show_pending_recommendation_as_confirmed_conclusion(
    client, make_git_repo
):
    repo = make_git_repo("qa-report-pending-repo")
    register_repo(client, repo_id="qa-report-pending-repo", local_path=repo)
    setup_mock_profile(
        client,
        "mock-cli",
        env={"MOCK_DECOMPOSE_QUESTIONS": "1", "MOCK_ALWAYS_PASS": "1"},
    )
    run = create_run(
        client,
        "qa-report-pending-repo",
        all_stages("mock-cli"),
        title="待确认项报告结论列回归",
        execution_mode="pause_after_decompose",
    )
    run_id = run["id"]
    wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")

    approve = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "approve_decompose",
            "qa_answers": [
                {
                    "question_id": "Q1",
                    "status": "confirmed",
                    "answer": "确认结论：缺省时透传整型",
                }
            ],
        },
    )
    assert approve.status_code == 200, approve.text
    wait_for_run(client, run_id, "AUTO_PASSED")

    report = client.get("/api/v1/runs/%s/report?format=json" % run_id)
    assert report.status_code == 200
    markdown = report.json()["data"]["markdown"]
    rows = [line for line in markdown.splitlines() if line.startswith("| ")]
    q1_row = next(line for line in rows if line.startswith("| Q1 |"))
    assert "确认结论：缺省时透传整型" in q1_row
    q2_row = next(line for line in rows if line.startswith("| Q2 |"))
    assert q2_row.endswith("| 待确认 | — |")
    assert "允许为 null" not in q2_row
    q3_row = next(line for line in rows if line.startswith("| Q3 |"))
    assert q3_row.endswith("| 待确认 | — |")
    assert "允许为 null，null 时不输出该字段" not in markdown
