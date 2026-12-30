import json

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def _profile_payload(profile_id="sec-cli"):
    return {
        "id": profile_id,
        "name": profile_id,
        "adapter_type": "cli",
        "supported_stages": ["decompose"],
        "config": {"command": ["echo", "hi"], "stdin_mode": "none"},
        "enabled": True,
    }


def _client(app):
    return TestClient(app, base_url="http://127.0.0.1")


def test_token_file_permissions_and_env_override(data_dir, tmp_path, monkeypatch):
    app = create_app(data_dir)
    token = app.state.api_token
    assert isinstance(token, str) and len(token) >= 32
    token_path = data_dir / ".api_token"
    assert token_path.exists()
    assert token_path.read_text(encoding="utf-8").strip() == token
    assert token_path.stat().st_mode & 0o777 == 0o600

    monkeypatch.setenv("AI_DEV_FLOW_API_TOKEN", "fixed-env-token-1234567890")
    app2 = create_app(tmp_path / "env-data")
    assert app2.state.api_token == "fixed-env-token-1234567890"
    assert (tmp_path / "env-data" / ".api_token").read_text(encoding="utf-8").strip() == (
        "fixed-env-token-1234567890"
    )


def test_health_is_exempt_and_api_requires_valid_token(data_dir):
    app = create_app(data_dir)
    token = app.state.api_token
    with _client(app) as client:
        health = client.get("/api/v1/health")
        assert health.status_code == 200

        missing = client.get("/api/v1/settings")
        assert missing.status_code == 401
        assert missing.json()["code"] == "UNAUTHORIZED"

        wrong_header = client.get(
            "/api/v1/settings", headers={"X-API-Token": "wrong-token"}
        )
        assert wrong_header.status_code == 401
        assert wrong_header.json()["code"] == "UNAUTHORIZED"

        wrong_bearer = client.get(
            "/api/v1/settings", headers={"Authorization": "Bearer wrong-token"}
        )
        assert wrong_bearer.status_code == 401

        ok_header = client.get(
            "/api/v1/settings", headers={"X-API-Token": token}
        )
        assert ok_header.status_code == 200

        ok_bearer = client.get(
            "/api/v1/settings", headers={"Authorization": f"Bearer {token}"}
        )
        assert ok_bearer.status_code == 200


def test_query_token_only_for_stream_and_report(data_dir):
    app = create_app(data_dir)
    token = app.state.api_token
    with _client(app) as client:
        # 常规接口 query token 不被接受
        general = client.get("/api/v1/runs", params={"token": token})
        assert general.status_code == 401

        # 报告下载接口允许 query token（鉴权通过后由业务返回 404）
        report = client.get(
            "/api/v1/runs/run_missing/report", params={"token": token}
        )
        assert report.status_code == 404
        assert report.json()["code"] == "NOT_FOUND"

        report_no_token = client.get("/api/v1/runs/run_missing/report")
        assert report_no_token.status_code == 401

        report_wrong = client.get(
            "/api/v1/runs/run_missing/report", params={"token": "bad"}
        )
        assert report_wrong.status_code == 401

        # SSE 日志流同样允许 query token
        stream = client.get(
            "/api/v1/runs/run_missing/steps/step_missing/logs/stream",
            params={"token": token},
        )
        assert stream.status_code == 404

        stream_no_token = client.get(
            "/api/v1/runs/run_missing/steps/step_missing/logs/stream"
        )
        assert stream_no_token.status_code == 401

        # 同源 HttpOnly cookie 也可用于上述只读接口
        client.cookies.set("ai_dev_flow_token", token)
        cookie_report = client.get("/api/v1/runs/run_missing/report")
        assert cookie_report.status_code == 404
        client.cookies.delete("ai_dev_flow_token")


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.0.1:8000",
        "localhost",
        "localhost:5173",
        "[::1]",
        "[::1]:8000",
    ],
)
def test_allowed_local_hosts(data_dir, host):
    app = create_app(data_dir)
    with _client(app) as client:
        response = client.get("/api/v1/health", headers={"Host": host})
        assert response.status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "127.0.0.1.evil.com",
        "testserver",
        "127.0.0.1:notaport",
    ],
)
def test_disallowed_hosts_rejected_403(data_dir, host):
    app = create_app(data_dir)
    token = app.state.api_token
    with _client(app) as client:
        response = client.get(
            "/api/v1/health",
            headers={"Host": host, "X-API-Token": token},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "FORBIDDEN"


def test_allow_test_host_only_when_explicitly_enabled(tmp_path):
    app = create_app(tmp_path / "test-host-data", allow_test_host=True)
    with _client(app) as client:
        response = client.get("/api/v1/health", headers={"Host": "testserver"})
        assert response.status_code == 200


def test_allowed_hosts_env_extension(data_dir, monkeypatch):
    monkeypatch.setenv("AI_DEV_FLOW_ALLOWED_HOSTS", "devbox.local,10.0.0.5:9000")
    app = create_app(data_dir)
    with _client(app) as client:
        assert (
            client.get("/api/v1/health", headers={"Host": "devbox.local:8000"}).status_code
            == 200
        )
        assert (
            client.get("/api/v1/health", headers={"Host": "10.0.0.5"}).status_code
            == 200
        )
        assert (
            client.get("/api/v1/health", headers={"Host": "other.local"}).status_code
            == 403
        )


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://[::1]:8080",
        "https://127.0.0.1:8443",
    ],
)
def test_allowed_local_origins(data_dir, origin):
    app = create_app(data_dir)
    with _client(app) as client:
        response = client.get("/api/v1/health", headers={"Origin": origin})
        assert response.status_code == 200


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "http://127.0.0.1.evil.com",
        "http://localhost.evil.com",
        "https://evil.example",
        "null",
    ],
)
def test_disallowed_origins_rejected_403(data_dir, origin):
    app = create_app(data_dir)
    token = app.state.api_token
    with _client(app) as client:
        response = client.post(
            "/api/v1/agent-profiles",
            json=_profile_payload("origin-bad"),
            headers={"Origin": origin, "X-API-Token": token},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "FORBIDDEN"


def test_allowed_origins_env_extension(data_dir, monkeypatch):
    monkeypatch.setenv("AI_DEV_FLOW_ALLOWED_ORIGINS", "https://devbox.local")
    app = create_app(data_dir)
    with _client(app) as client:
        assert (
            client.get(
                "/api/v1/health", headers={"Origin": "https://devbox.local"}
            ).status_code
            == 200
        )


def test_write_requests_require_json_content_type(data_dir):
    app = create_app(data_dir)
    token = app.state.api_token
    payload = _profile_payload("ct-cli")
    body = json.dumps(payload)
    with _client(app) as client:
        # 缺失 Content-Type
        missing = client.post(
            "/api/v1/agent-profiles",
            headers={"X-API-Token": token},
        )
        assert missing.status_code == 415
        assert missing.json()["code"] == "UNSUPPORTED_MEDIA_TYPE"

        # text/plain
        plain = client.post(
            "/api/v1/agent-profiles",
            content=body,
            headers={"X-API-Token": token, "Content-Type": "text/plain"},
        )
        assert plain.status_code == 415

        # application/x-www-form-urlencoded
        form = client.post(
            "/api/v1/agent-profiles",
            content=body,
            headers={
                "X-API-Token": token,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        assert form.status_code == 415

        # PUT 同样要求 JSON
        put_missing = client.put(
            "/api/v1/settings",
            content="{}",
            headers={"X-API-Token": token, "Content-Type": "text/plain"},
        )
        assert put_missing.status_code == 415

        # application/json; charset=utf-8 允许
        good = client.post(
            "/api/v1/agent-profiles",
            content=body,
            headers={
                "X-API-Token": token,
                "Content-Type": "application/json; charset=utf-8",
            },
        )
        assert good.status_code == 201, good.text


def test_valid_local_host_token_json_origin_passes(data_dir):
    app = create_app(data_dir)
    token = app.state.api_token
    with _client(app) as client:
        response = client.post(
            "/api/v1/agent-profiles",
            json=_profile_payload("valid-local"),
            headers={
                "X-API-Token": token,
                "Origin": "http://127.0.0.1:5173",
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["data"]["id"] == "valid-local"


def test_frontend_index_injects_token_and_no_store(tmp_path):
    app = create_app(tmp_path / "static-data")
    index_path = app.state.config.frontend_dist / "index.html"
    if not index_path.exists():
        pytest.skip("frontend/dist 尚未构建")
    with _client(app) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert 'name="ai-dev-flow-token"' in response.text
        assert app.state.api_token in response.text
        assert response.headers.get("cache-control") == "no-store"
