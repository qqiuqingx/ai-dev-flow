import json
import sqlite3

from fastapi.testclient import TestClient


def _insert_run(
    conn,
    run_id,
    repo_id,
    status,
    risk_score,
    iteration=1,
    title=None,
    created_at="2026-12-29T10:00:00.000+08:00",
):
    conn.execute(
        """
        INSERT INTO runs
            (id, source_type, source_key, title, repo_id, base_branch, status,
             current_stage, iteration, risk_score, auto_merge, pause_after_decompose,
             execution_mode, stage_agents_json, created_at, updated_at)
        VALUES (?, 'manual', NULL, ?, ?, 'main', ?, 'gate_eval', ?, ?, 0, 0,
                'auto', '{}', ?, ?)
        """,
        (
            run_id,
            title or run_id,
            repo_id,
            status,
            iteration,
            risk_score,
            created_at,
            created_at,
        ),
    )


def _seed_analytics_rows(data_dir):
    conn = sqlite3.connect(str(data_dir / "app.db"))
    try:
        _insert_run(conn, "run_a1", "repo-a", "MERGED", 5, 1, "A1", "2026-12-29T10:01:00.000+08:00")
        _insert_run(conn, "run_a2", "repo-a", "AUTO_PASSED", 15, 2, "A2", "2026-12-29T10:02:00.000+08:00")
        _insert_run(conn, "run_b1", "repo-b", "WAITING_HUMAN", 30, 1, "B1", "2026-12-29T10:03:00.000+08:00")
        _insert_run(conn, "run_a3", "repo-a", "FAILED", None, 1, "A3", "2026-12-29T10:04:00.000+08:00")
        _insert_run(conn, "run_b2", "repo-b", "REJECTED", 60, 1, "B2", "2026-12-29T10:05:00.000+08:00")
        conn.execute(
            """
            INSERT INTO human_actions (run_id, iteration, action, comment, created_at)
            VALUES
                ('run_a2', 2, 'request_changes', '补充校验', '2026-12-29T10:02:10.000+08:00'),
                ('run_b2', 2, 'request_changes', '关闭', '2026-12-29T10:05:10.000+08:00')
            """
        )
        # gate_eval 输出：run_a1 为自动合并（MERGED），run_a2 为 AUTO_PASSED
        conn.execute(
            """
            INSERT INTO run_steps (id, run_id, stage, iteration, attempt, status, output_json)
            VALUES
                ('step_a1_gate', 'run_a1', 'gate_eval', 1, 1, 'SUCCEEDED', ?),
                ('step_a2_gate_i1', 'run_a2', 'gate_eval', 1, 1, 'SUCCEEDED', ?),
                ('step_a2_gate', 'run_a2', 'gate_eval', 2, 1, 'SUCCEEDED', ?)
            """,
            (
                json.dumps({"passed": True, "status": "MERGED", "summary": "auto"}),
                json.dumps({"passed": True, "status": "AUTO_PASSED", "summary": "pass"}),
                json.dumps({"passed": True, "status": "AUTO_PASSED", "summary": "pass"}),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_quality_analytics_aggregates_and_filters(client, data_dir):
    _seed_analytics_rows(data_dir)
    response = client.get("/api/v1/analytics/quality")
    assert response.status_code == 200, response.text
    data = response.json()["data"]

    summary = data["summary"]
    assert summary["total_runs"] == 5
    assert summary["completed_runs"] == 2
    assert summary["merged_runs"] == 1
    assert summary["auto_passed_runs"] == 1
    assert summary["failed_runs"] == 1
    assert summary["waiting_human_runs"] == 1

    risk = data["risk_score"]
    assert risk["sample_count"] == 4
    assert risk["avg"] == 27.5
    assert risk["median"] == 22.5
    buckets = {item["label"]: item["count"] for item in risk["buckets"]}
    assert buckets == {"0-10": 1, "11-25": 1, "26-50": 1, "51-100": 1}

    quality = data["quality"]
    assert quality["request_changes_count"] == 2
    assert quality["request_changes_rate"] == 0.4
    assert quality["auto_pass_count"] == 2
    assert quality["auto_pass_rate"] == 0.4
    assert quality["rework_after_first_pass_count"] == 1
    assert quality["avg_iterations"] == 1.2

    assert len(data["trend"]) == 5
    first = data["trend"][0]
    assert first["run_id"] == "run_b2"
    assert first["had_changes_requested"] is True
    assert first["iterations"] == 1
    assert first["title"] == "B2"

    by_repo = {item["repo_id"]: item for item in data["by_repo"]}
    assert by_repo["repo-a"]["total"] == 3
    assert by_repo["repo-a"]["avg_risk_score"] == 10.0
    assert by_repo["repo-a"]["reject_or_rework_rate"] == 0.3333
    assert by_repo["repo-a"]["merged_count"] == 1
    assert by_repo["repo-b"]["total"] == 2
    assert by_repo["repo-b"]["avg_risk_score"] == 45.0
    assert by_repo["repo-b"]["reject_or_rework_rate"] == 0.5
    assert by_repo["repo-b"]["merged_count"] == 0
    assert data["threshold"] == 25

    # repo 过滤
    filtered = client.get(
        "/api/v1/analytics/quality", params={"repo_id": "repo-b"}
    ).json()["data"]
    assert filtered["summary"]["total_runs"] == 2
    assert filtered["risk_score"]["sample_count"] == 2
    assert len(filtered["trend"]) == 2
    assert [item["repo_id"] for item in filtered["by_repo"]] == ["repo-b"]

    # limit 限制趋势数量
    limited = client.get(
        "/api/v1/analytics/quality", params={"limit": 2}
    ).json()["data"]
    assert len(limited["trend"]) == 2
    assert limited["summary"]["total_runs"] == 5

    # 参数校验
    assert (
        client.get("/api/v1/analytics/quality", params={"limit": 0}).status_code
        == 400
    )
    assert (
        client.get("/api/v1/analytics/quality", params={"limit": 1001}).status_code
        == 400
    )


def test_quality_analytics_empty_database(client):
    response = client.get("/api/v1/analytics/quality")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["summary"]["total_runs"] == 0
    assert data["risk_score"]["sample_count"] == 0
    assert data["risk_score"]["avg"] is None
    assert data["risk_score"]["median"] is None
    assert data["quality"]["request_changes_rate"] == 0.0
    assert data["quality"]["auto_pass_rate"] == 0.0
    assert data["quality"]["avg_iterations"] == 0
    assert data["trend"] == []
    assert data["by_repo"] == []


def test_rework_after_first_pass_counts_only_after_first_gate_passed(client, data_dir):
    conn = sqlite3.connect(str(data_dir / "app.db"))
    try:
        # 第 1 轮门禁通过后仍被人工打回：应计入
        _insert_run(conn, "run_pass", "repo-a", "WAITING_HUMAN", 20, 2, "Pass first")
        # 第 1 轮门禁未通过就被打回：不应计入
        _insert_run(conn, "run_fail", "repo-a", "AUTO_PASSED", 10, 2, "Fail first")
        # 第 1 轮门禁 status 达到 AUTO_PASSED（passed 缺失）：应计入
        _insert_run(conn, "run_status", "repo-a", "AUTO_PASSED", 15, 2, "Status first")
        conn.execute(
            """
            INSERT INTO human_actions (run_id, iteration, action, comment, created_at)
            VALUES
                ('run_pass', 2, 'request_changes', 'rework', '2026-12-29T10:00:00.000+08:00'),
                ('run_fail', 2, 'request_changes', 'rework', '2026-12-29T10:00:00.000+08:00'),
                ('run_status', 2, 'request_changes', 'rework', '2026-12-29T10:00:00.000+08:00')
            """
        )
        conn.execute(
            """
            INSERT INTO run_steps (id, run_id, stage, iteration, attempt, status, output_json)
            VALUES
                ('s_pass_i1', 'run_pass', 'gate_eval', 1, 1, 'SUCCEEDED', ?),
                ('s_pass_i2', 'run_pass', 'gate_eval', 2, 1, 'SUCCEEDED', ?),
                ('s_fail_i1', 'run_fail', 'gate_eval', 1, 1, 'SUCCEEDED', ?),
                ('s_fail_i2', 'run_fail', 'gate_eval', 2, 1, 'SUCCEEDED', ?),
                ('s_status_i1', 'run_status', 'gate_eval', 1, 1, 'SUCCEEDED', ?)
            """,
            (
                json.dumps({"passed": True, "status": "AUTO_PASSED"}),
                json.dumps({"passed": False, "status": "WAITING_HUMAN"}),
                json.dumps({"passed": False, "status": "WAITING_HUMAN"}),
                json.dumps({"passed": True, "status": "AUTO_PASSED"}),
                json.dumps({"status": "AUTO_PASSED"}),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    data = client.get("/api/v1/analytics/quality").json()["data"]
    assert data["quality"]["request_changes_count"] == 3
    assert data["quality"]["rework_after_first_pass_count"] == 2
