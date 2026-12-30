import json

from app.adapters.agents import parse_structured_output
from app.db.models import DecomposeResult
from app.prompts.templates import build_decompose_prompt, build_implement_prompt
from helpers import (
    all_stages,
    create_run,
    find_step,
    register_repo,
    setup_mock_profile,
    wait_for_run,
)


def test_decompose_result_open_questions_and_risks_coercion():
    # 旧版拆解 JSON 不含 open_questions，仍然兼容
    legacy = json.dumps(
        {
            "summary": "旧版拆解",
            "subtasks": [{"id": "T1", "title": "修改接口"}],
            "affected_files": ["a.py"],
            "acceptance_criteria": ["编译通过"],
            "risks": ["字段可能为空"],
        },
        ensure_ascii=False,
    )
    model, err = parse_structured_output(None, legacy, DecomposeResult)
    assert err is None
    assert model is not None
    assert model.open_questions == []
    assert model.risks == ["字段可能为空"]

    # 支持字符串与对象混合结构
    modern = json.dumps(
        {
            "summary": "新版拆解",
            "subtasks": [],
            "affected_files": [],
            "acceptance_criteria": [],
            "open_questions": [
                "operateType 缺省时是否不传给下游？",
                {"question": "是否需要校验枚举值范围", "suggestion": "先透传整型"},
            ],
            "risks": [
                "下游超时可能影响主链路",
                {"risk": "旧数据无此字段", "impact": "反序列化需兼容 null"},
            ],
        },
        ensure_ascii=False,
    )
    model2, err2 = parse_structured_output(None, modern, DecomposeResult)
    assert err2 is None
    assert model2 is not None
    assert model2.open_questions == [
        "operateType 缺省时是否不传给下游？",
        "是否需要校验枚举值范围（建议：先透传整型）",
    ]
    assert model2.risks == [
        "下游超时可能影响主链路",
        "旧数据无此字段（建议：反序列化需兼容 null）",
    ]


def test_decompose_prompt_and_implement_comment_injection():
    req = {
        "source_type": "manual",
        "source_key": "CSP-1",
        "title": "接口新增字段",
        "description": "透传 operateType",
        "acceptance_criteria": [],
        "comments": [],
        "metadata": {},
    }
    decompose_prompt = build_decompose_prompt(req, iteration=1)
    assert '"open_questions"' in decompose_prompt
    assert "单独列入 open_questions" in decompose_prompt

    impl_prompt = build_implement_prompt(
        {"source_key": "CSP-1", "title": "接口新增字段"},
        req,
        {"summary": "s", "open_questions": ["Q1"], "risks": ["R1"]},
        1,
        decompose_comments=["Q1: operateType 为 Integer，为空时不透传"],
    )
    assert "人工确认拆解说明" in impl_prompt
    assert "Q1: operateType 为 Integer，为空时不透传" in impl_prompt


def test_approve_decompose_exposes_latest_decompose_and_forwards_answers_and_override(
    client, make_git_repo, tmp_path
):
    repo = make_git_repo("decompose-confirm-repo")
    register_repo(client, repo_id="decompose-confirm-repo", local_path=repo)
    capture_file = tmp_path / "captured.jsonl"
    setup_mock_profile(
        client,
        "mock-cli",
        env={
            "MOCK_ALWAYS_PASS": "1",
            "MOCK_CAPTURE_PROMPT_FILE": str(capture_file),
        },
    )
    setup_mock_profile(
        client,
        "mock-cli-impl",
        env={
            "MOCK_ALWAYS_PASS": "1",
            "MOCK_CAPTURE_PROMPT_FILE": str(capture_file),
        },
    )

    run = create_run(
        client,
        "decompose-confirm-repo",
        all_stages("mock-cli"),
        execution_mode="pause_after_decompose",
    )
    run_id = run["id"]
    detail = wait_for_run(client, run_id, "WAITING_DECOMPOSE_CONFIRM")
    assert isinstance(detail["latest_decompose"], dict)
    assert detail["latest_decompose"]["summary"] == "mock decompose summary"

    edited = dict(detail["latest_decompose"])
    edited["open_questions"] = ["operateType 是否允许为 null？"]
    edited["risks"] = ["转发协议需与省能运保持字段一致"]

    resp = client.post(
        "/api/v1/runs/%s/actions" % run_id,
        json={
            "action": "approve_decompose",
            "comment": "已确认：operateType 可为 null，null 时不输出该字段",
            "edited_decompose": edited,
            "override_agent": "mock-cli-impl",
            "run_remaining_auto": True,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["override_agent"] == "mock-cli-impl"
    assert data["run_remaining_auto"] is True

    final_detail = wait_for_run(client, run_id, "AUTO_PASSED")
    impl_step = find_step(final_detail, "implement", iteration=1, status="SUCCEEDED")
    assert impl_step["agent_profile_id"] == "mock-cli-impl"
    assert final_detail["latest_decompose"]["open_questions"] == [
        "operateType 是否允许为 null？"
    ]
    assert final_detail["latest_decompose"]["risks"] == [
        "转发协议需与省能运保持字段一致"
    ]

    captured = [
        json.loads(line)
        for line in capture_file.read_text(encoding="utf-8").splitlines()
    ]
    impl_prompts = [item["prompt"] for item in captured if item["stage"] == "implement"]
    assert impl_prompts
    assert "已确认：operateType 可为 null，null 时不输出该字段" in impl_prompts[0]

    # 归档报告应包含待确认点与风险点
    report_resp = client.get("/api/v1/runs/%s/report?format=json" % run_id)
    assert report_resp.status_code == 200
    markdown = report_resp.json()["data"]["markdown"]
    assert "待人工确认点" in markdown
    assert "operateType 是否允许为 null？" in markdown
    assert "转发协议需与省能运保持字段一致" in markdown
