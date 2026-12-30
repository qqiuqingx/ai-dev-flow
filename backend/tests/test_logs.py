import asyncio
import json
import time

from helpers import (
    all_stages,
    create_run,
    find_step,
    register_repo,
    setup_mock_profile,
    wait_for_run,
    wait_until,
)


def parse_sse(raw_lines):
    events = []
    current = {}
    for raw in raw_lines:
        line = raw if isinstance(raw, str) else raw.decode("utf-8")
        if line == "":
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith("id:"):
            current["id"] = line[len("id:"):].strip()
        elif line.startswith("event:"):
            current["event"] = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_text = line[len("data:"):].strip()
            try:
                current["data"] = json.loads(data_text)
            except ValueError:
                current["data"] = data_text
    if current:
        events.append(current)
    return events


def _setup_finished_run(client, make_git_repo, name="logs-repo", env=None):
    repo = make_git_repo(name)
    register_repo(client, repo_id=name, local_path=repo)
    profile_id = "mock-cli"
    setup_mock_profile(
        client, profile_id, env=env or {"MOCK_ALWAYS_PASS": "1"}
    )
    run = create_run(client, name, all_stages(profile_id), auto_merge=False)
    detail = wait_for_run(client, run["id"], "AUTO_PASSED")
    return run["id"], detail


def test_historical_log_query_filters_and_pagination(client, make_git_repo):
    run_id, detail = _setup_finished_run(client, make_git_repo)
    implement_step = find_step(detail, "implement", iteration=1, status="SUCCEEDED")
    base_url = "/api/v1/runs/%s/steps/%s/logs" % (run_id, implement_step["id"])

    full = client.get(base_url, params={"limit": 5000})
    assert full.status_code == 200
    data = full.json()["data"]
    assert data["step_id"] == implement_step["id"]
    assert data["step_status"] == "SUCCEEDED"
    assert data["has_more"] is False
    lines = data["lines"]
    assert len(lines) >= 5
    seqs = [line["seq"] for line in lines]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)
    assert seqs[0] == 1
    assert data["next_seq"] == seqs[-1]
    first = lines[0]
    assert set(["seq", "ts", "stream", "level", "text"]).issubset(first.keys())
    assert first["stream"] in ("stdout", "stderr", "system")

    # 分页：limit=2 从 0 开始累计读取，不丢行不重复
    collected = []
    from_seq = 0
    while True:
        page = client.get(
            base_url, params={"from_seq": from_seq, "limit": 2}
        ).json()["data"]
        collected.extend(page["lines"])
        if not page["has_more"]:
            break
        assert page["next_seq"] > from_seq
        from_seq = page["next_seq"]
    assert [line["seq"] for line in collected] == seqs

    # stream 过滤
    stderr_data = client.get(base_url, params={"stream": "stderr"}).json()["data"]
    assert stderr_data["lines"]
    assert all(line["stream"] == "stderr" for line in stderr_data["lines"])
    assert any("mock implement stderr note" in line["text"] for line in stderr_data["lines"])

    stdout_data = client.get(base_url, params={"stream": "stdout"}).json()["data"]
    assert stdout_data["lines"]
    assert all(line["stream"] == "stdout" for line in stdout_data["lines"])

    # keyword 过滤
    kw_data = client.get(
        base_url, params={"keyword": "implement: editing"}
    ).json()["data"]
    assert kw_data["lines"]
    assert all("implement: editing" in line["text"].lower() for line in kw_data["lines"])
    no_match = client.get(base_url, params={"keyword": "no-such-keyword-xyz"}).json()["data"]
    assert no_match["lines"] == []
    assert no_match["has_more"] is False

    # from_seq 超过末尾
    tail = client.get(base_url, params={"from_seq": 999999}).json()["data"]
    assert tail["lines"] == []

    # 参数校验
    assert client.get(base_url, params={"stream": "bad"}).status_code == 400
    assert client.get(base_url, params={"limit": 0}).status_code == 400
    assert client.get(base_url, params={"from_seq": -1}).status_code == 400
    missing = client.get("/api/v1/runs/%s/steps/step_9999/logs" % run_id)
    assert missing.status_code == 404


def test_sse_replay_for_finished_step(client, make_git_repo):
    run_id, detail = _setup_finished_run(
        client, make_git_repo, name="sse-repo"
    )
    decompose_step = find_step(detail, "decompose", status="SUCCEEDED")
    history = client.get(
        "/api/v1/runs/%s/steps/%s/logs" % (run_id, decompose_step["id"]),
        params={"limit": 5000},
    ).json()["data"]["lines"]
    url = "/api/v1/runs/%s/steps/%s/logs/stream" % (run_id, decompose_step["id"])

    with client.stream("GET", url) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        events = parse_sse(list(response.iter_lines()))

    log_events = [event for event in events if event["event"] == "log"]
    assert len(log_events) == len(history)
    assert [event["data"]["seq"] for event in log_events] == [
        line["seq"] for line in history
    ]
    assert all(event.get("id") == str(event["data"]["seq"]) for event in log_events)
    done_events = [event for event in events if event["event"] == "done"]
    assert len(done_events) == 1
    assert done_events[-1]["data"]["step_id"] == decompose_step["id"]
    assert done_events[-1]["data"]["status"] == "SUCCEEDED"
    assert done_events[-1]["data"]["last_seq"] == history[-1]["seq"]

    # 从指定 seq 续传
    with client.stream("GET", url, params={"from_seq": 2}) as response:
        resumed = parse_sse(list(response.iter_lines()))
    resumed_logs = [event for event in resumed if event["event"] == "log"]
    assert [event["data"]["seq"] for event in resumed_logs] == [
        line["seq"] for line in history if line["seq"] > 2
    ]
    assert not any(event["event"] == "heartbeat" for event in resumed)


def test_sse_live_stream_for_running_step(client, make_git_repo):
    repo = make_git_repo("live-sse-repo")
    register_repo(client, repo_id="live-sse-repo", local_path=repo)
    setup_mock_profile(
        client,
        "slow-cli",
        env={"MOCK_ALWAYS_PASS": "1", "MOCK_SLEEP_SEC": "1"},
    )
    run = create_run(client, "live-sse-repo", all_stages("slow-cli"), auto_merge=False)
    run_id = run["id"]

    def _implement_running():
        detail = client.get("/api/v1/runs/%s" % run_id).json()["data"]
        for step in detail["steps"]:
            if step["stage"] == "implement" and step["status"] == "RUNNING":
                return step
        return None

    step = wait_until(_implement_running, timeout=15, message="implement step did not start")
    url = "/api/v1/runs/%s/steps/%s/logs/stream" % (run_id, step["id"])
    with client.stream("GET", url) as response:
        assert response.status_code == 200
        events = parse_sse(list(response.iter_lines()))

    log_events = [event for event in events if event["event"] == "log"]
    assert log_events
    seqs = [event["data"]["seq"] for event in log_events]
    assert seqs == list(range(1, len(seqs) + 1))
    assert any("mock sleeping" in event["data"]["text"] for event in log_events)
    assert any("implement done" in event["data"]["text"] for event in log_events)
    done_events = [event for event in events if event["event"] == "done"]
    assert len(done_events) == 1
    assert done_events[0]["data"]["status"] == "SUCCEEDED"
    assert done_events[0]["data"]["last_seq"] == seqs[-1]

    # 跑完后确实进入 AUTO_PASSED
    wait_for_run(client, run_id, "AUTO_PASSED")


def test_log_store_subscribe_dedup_between_history_and_live_queue(tmp_path):
    from app.engine.log_store import LogStore

    async def _scenario():
        store = LogStore(tmp_path / "logs")
        writer = store.get_writer("run_dedup", "step_0001")
        writer.write("stdout", "line1")
        writer.write("stdout", "line2")
        writer.write("stdout", "line3")
        gen = store.subscribe(
            "run_dedup", "step_0001", 0, "RUNNING", heartbeat_interval=0.5
        )
        events = [await gen.__anext__()]
        # 在历史回放中途注入重复队列项与并发新写入
        queue = writer.subscribers[0]
        queue.put_nowait(
            {
                "type": "log",
                "line": {"seq": 2, "ts": "t", "stream": "stdout", "level": "info", "text": "dup2"},
            }
        )
        writer.write("stdout", "line4")
        queue.put_nowait(
            {
                "type": "log",
                "line": {"seq": 3, "ts": "t", "stream": "stdout", "level": "info", "text": "dup3"},
            }
        )
        writer.finish("SUCCEEDED")
        async for event in gen:
            events.append(event)
        return events

    events = asyncio.run(_scenario())
    log_events = [event for event in events if "event: log" in event]
    seqs = []
    for event in log_events:
        for line in event.splitlines():
            if line.startswith("id: "):
                seqs.append(int(line[4:]))
    assert seqs == [1, 2, 3, 4]
    texts = [json.loads(event.split("data: ", 1)[1].strip())["text"] for event in log_events]
    assert texts == ["line1", "line2", "line3", "line4"]
    done = [event for event in events if "event: done" in event]
    assert len(done) == 1
    done_data = json.loads(done[0].split("data: ", 1)[1].strip())
    assert done_data["status"] == "SUCCEEDED"
    assert done_data["last_seq"] == 4
    assert not any("event: heartbeat" in event for event in events)
