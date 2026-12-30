import sqlite3

from fastapi.testclient import TestClient

from app.main import create_app


def _insert_run(conn, run_id, status, current_stage="implement"):
    conn.execute(
        """
        INSERT INTO runs
            (id, source_type, source_key, title, repo_id, base_branch, status,
             current_stage, iteration, auto_merge, pause_after_decompose,
             stage_agents_json, created_at, updated_at)
        VALUES (?, 'manual', NULL, 'stale run', 'demo', 'main', ?, ?, 1, 0, 0,
                '{}', '2026-12-29T00:00:00.000+08:00', '2026-12-29T00:00:00.000+08:00')
        """,
        (run_id, status, current_stage),
    )


def _insert_step(conn, step_id, run_id, status):
    conn.execute(
        """
        INSERT INTO run_steps
            (id, run_id, stage, iteration, attempt, status, log_path)
        VALUES (?, ?, 'implement', 1, 1, ?, ?)
        """,
        (step_id, run_id, status, "%s/%s.log" % (run_id, step_id)),
    )


def test_startup_recovery_marks_stale_running_failed_and_keeps_waiting(data_dir):
    app1 = create_app(data_dir)
    assert app1 is not None
    conn = sqlite3.connect(str(data_dir / "app.db"))
    try:
        _insert_run(conn, "run_20261229_001", "RUNNING")
        _insert_step(conn, "step_0001", "run_20261229_001", "RUNNING")
        _insert_run(conn, "run_20261229_002", "QUEUED", current_stage="fetch_input")
        _insert_step(conn, "step_0002", "run_20261229_002", "PENDING")
        _insert_run(conn, "run_20261229_003", "WAITING_HUMAN", current_stage="gate_eval")
        _insert_run(conn, "run_20261229_004", "MERGED", current_stage="gate_eval")
        _insert_step(conn, "step_0003", "run_20261229_004", "SUCCEEDED")
        conn.commit()
    finally:
        conn.close()

    app2 = create_app(data_dir)
    with TestClient(app2, base_url="http://127.0.0.1") as client:
        client.headers.update({"X-API-Token": app2.state.api_token})
        running = client.get("/api/v1/runs/run_20261229_001").json()["data"]
        assert running["status"] == "FAILED"
        assert "restart" in running["error_message"].lower()
        assert running["steps"][0]["status"] == "FAILED"

        queued = client.get("/api/v1/runs/run_20261229_002").json()["data"]
        assert queued["status"] == "FAILED"
        assert queued["steps"][0]["status"] == "FAILED"

        waiting = client.get("/api/v1/runs/run_20261229_003").json()["data"]
        assert waiting["status"] == "WAITING_HUMAN"

        merged = client.get("/api/v1/runs/run_20261229_004").json()["data"]
        assert merged["status"] == "MERGED"
        assert merged["steps"][0]["status"] == "SUCCEEDED"
