import asyncio
import base64
import json

import httpx
import pytest

from app.adapters.inputs.jira import (
    JiraNotFoundError,
    JiraProvider,
    JiraUpstreamError,
)


def test_jira_provider_get_only_and_mapping(monkeypatch):
    monkeypatch.setenv("JIRA_USERNAME", "alice")
    monkeypatch.setenv("JIRA_PASSWORD", "s3cret")
    recorded = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(request)
        return httpx.Response(
            200,
            json={
                "fields": {
                    "summary": "订单查询接口新增渠道过滤参数",
                    "description": {
                        "type": "doc",
                        "content": [
                            {"type": "paragraph", "content": [{"type": "text", "text": "支持按 channelId 过滤"}]}
                        ],
                    },
                    "comment": {
                        "comments": [
                            {"body": "请兼容旧版调用方，channelId 为空时不限制"},
                            {"body": {"type": "doc", "content": [{"type": "text", "text": "第二条评论"}]}},
                        ]
                    },
                    "issuetype": {"name": "故事"},
                    "status": {"name": "开发中"},
                    "priority": {"name": "Medium"},
                    "assignee": {"displayName": "alice", "name": "alice"},
                    "fixVersions": [{"name": "2026-12"}, {"name": "2027-01"}],
                }
            },
        )

    config = {
        "base_url": "http://jira.example.com",
        "no_proxy_hosts": ["jira.example.com"],
        "credential_source": "env",
        "rbw_entry": "unused",
    }
    provider = JiraProvider(config=config, transport=httpx.MockTransport(handler))
    spec = __import__("asyncio").run(provider.fetch_issue("PROJ-1234"))

    assert len(recorded) == 1
    request = recorded[0]
    assert request.method == "GET"
    assert str(request.url).endswith("/rest/api/2/issue/PROJ-1234")
    expected_auth = "Basic " + base64.b64encode(b"alice:s3cret").decode()
    assert request.headers.get("authorization") == expected_auth

    assert spec["source_type"] == "jira"
    assert spec["source_key"] == "PROJ-1234"
    assert spec["title"] == "订单查询接口新增渠道过滤参数"
    assert "支持按 channelId 过滤" in spec["description"]
    assert spec["comments"] == ["请兼容旧版调用方，channelId 为空时不限制", "第二条评论"]
    metadata = spec["metadata"]
    assert metadata["issue_type"] == "故事"
    assert metadata["status"] == "开发中"
    assert metadata["priority"] == "Medium"
    assert metadata["assignee"] == "alice"
    assert metadata["fix_versions"] == ["2026-12", "2027-01"]


def test_jira_provider_error_mapping(monkeypatch):
    monkeypatch.setenv("JIRA_TOKEN", "tok-123")
    monkeypatch.delenv("JIRA_USERNAME", raising=False)
    monkeypatch.delenv("JIRA_PASSWORD", raising=False)
    config = {
        "base_url": "http://jira.example.com",
        "no_proxy_hosts": ["jira.example.com"],
        "credential_source": "env",
    }

    def handler_404(request):
        return httpx.Response(404, json={"errorMessages": ["not found"]})

    provider_404 = JiraProvider(config=config, transport=httpx.MockTransport(handler_404))
    with pytest.raises(JiraNotFoundError):
        __import__("asyncio").run(provider_404.fetch_issue("PROJ-9999"))

    def handler_401(request):
        assert request.headers.get("authorization") == "Bearer tok-123"
        return httpx.Response(401, json={"errorMessages": ["unauthorized"]})

    provider_401 = JiraProvider(config=config, transport=httpx.MockTransport(handler_401))
    with pytest.raises(JiraUpstreamError):
        __import__("asyncio").run(provider_401.fetch_issue("PROJ-1234"))

    def handler_error(request):
        raise httpx.ConnectError("connection refused", request=request)

    provider_err = JiraProvider(config=config, transport=httpx.MockTransport(handler_error))
    with pytest.raises(JiraUpstreamError):
        __import__("asyncio").run(provider_err.fetch_issue("PROJ-1234"))


def test_jira_provider_missing_credentials(monkeypatch):
    for name in ("JIRA_USERNAME", "JIRA_PASSWORD", "JIRA_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    config = {
        "base_url": "http://jira.example.com",
        "credential_source": "env",
        "rbw_entry": "",
    }

    def handler(request):
        raise AssertionError("should not be called without credentials")

    provider = JiraProvider(config=config, transport=httpx.MockTransport(handler))
    with pytest.raises(JiraUpstreamError):
        __import__("asyncio").run(provider.fetch_issue("PROJ-1234"))


def test_jira_rbw_full_multiline_credential_format():
    provider = JiraProvider(config={"username_env": "JIRA_USERNAME"})
    parsed = provider._parse_credential_text(
        "p@ssw0rd:withcolon\nUsername: alice\nURI: https://jira.example.com/rest/api/2/issue/PROJ-1\n"
    )
    assert parsed == {"username": "alice", "password": "p@ssw0rd:withcolon"}

    parsed_user_key = provider._parse_credential_text(
        "secret123\nUser: alice\nURI: http://jira.example.com\n"
    )
    assert parsed_user_key == {"username": "alice", "password": "secret123"}

    parsed_login_key = provider._parse_credential_text(
        "tokenpass\nLogin: bob\n"
    )
    assert parsed_login_key == {"username": "bob", "password": "tokenpass"}

    # 兼容原有 JSON 与单行 user:pass 格式
    assert provider._parse_credential_text('{"username": "u", "password": "p"}') == {
        "username": "u",
        "password": "p",
    }
    assert provider._parse_credential_text("user:pass") == {
        "username": "user",
        "password": "pass",
    }
    assert provider._parse_credential_text("only-password") == {
        "username": provider.config.get("username") or None,
        "password": "only-password",
    }


class _FakeProcess:
    def __init__(self, returncode, stdout=b""):
        self.returncode = returncode
        self._stdout = stdout

    async def communicate(self):
        return self._stdout, b""


def _clear_jira_env(monkeypatch):
    for name in ("JIRA_USER", "JIRA_PASS", "JIRA_USERNAME", "JIRA_PASSWORD", "JIRA_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_rbw_locked_preflight_skips_get_and_raises_unlock_hint(monkeypatch):
    _clear_jira_env(monkeypatch)
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        if len(args) >= 2 and args[1] == "unlocked":
            return _FakeProcess(1)
        raise AssertionError("rbw get must not run before rbw unlock")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    def handler(request):
        raise AssertionError("HTTP must not be requested when rbw is locked")

    config = {
        "base_url": "http://jira.example.com",
        "credential_source": "rbw",
        "rbw_entry": "jira-login",
    }
    provider = JiraProvider(config=config, transport=httpx.MockTransport(handler))
    with pytest.raises(JiraUpstreamError) as exc_info:
        asyncio.run(provider.fetch_issue("PROJ-1234"))
    message = str(exc_info.value)
    assert "rbw unlock" in message
    assert message == "rbw 未解锁（agent 未运行或已锁定），请先在终端执行 rbw unlock 后重试"
    assert len(calls) == 1
    assert calls[0][1] == "unlocked"


def test_rbw_locked_falls_back_to_user_pass_env_vars(monkeypatch):
    _clear_jira_env(monkeypatch)
    monkeypatch.setenv("JIRA_USER", "env-user")
    monkeypatch.setenv("JIRA_PASS", "env-pass")
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        if len(args) >= 2 and args[1] == "unlocked":
            return _FakeProcess(1)
        raise AssertionError("rbw get must not be called when locked")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    expected_auth = "Basic " + base64.b64encode(b"env-user:env-pass").decode()

    def handler(request):
        assert request.headers.get("authorization") == expected_auth
        return httpx.Response(
            200,
            json={"fields": {"summary": "fallback", "issuetype": {"name": "故事"}, "status": {"name": "开发中"}}},
        )

    config = {
        "base_url": "http://jira.example.com",
        "credential_source": "rbw",
        "rbw_entry": "jira-login",
    }
    provider = JiraProvider(config=config, transport=httpx.MockTransport(handler))
    spec = asyncio.run(provider.fetch_issue("PROJ-1234"))
    assert spec["title"] == "fallback"
    assert len(calls) == 1 and calls[0][1] == "unlocked"


def test_rbw_raw_nested_json_parsing_and_command_order(monkeypatch):
    provider = JiraProvider(config={})
    nested = json.dumps(
        {
            "id": "entry-id",
            "name": "jira-login",
            "data": {"username": "alice", "password": "s3cret"},
        }
    )
    assert provider._parse_credential_text(nested) == {
        "username": "alice",
        "password": "s3cret",
    }

    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(tuple(args))
        if args[1] == "unlocked":
            return _FakeProcess(0)
        if args[1] == "get" and args[2] == "--raw":
            return _FakeProcess(0, nested.encode("utf-8"))
        raise AssertionError("should return after --raw succeeds: %r" % (args,))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    creds = asyncio.run(provider._rbw_lookup("jira-login"))
    assert creds == {"username": "alice", "password": "s3cret"}
    assert calls[0][1] == "unlocked"
    assert calls[1][1:] == ("get", "--raw", "jira-login")
    assert len(calls) == 2


def test_jira_html_login_redirect_detection(monkeypatch):
    _clear_jira_env(monkeypatch)
    monkeypatch.setenv("JIRA_USERNAME", "alice")
    monkeypatch.setenv("JIRA_PASSWORD", "pw")

    def handler(request):
        return httpx.Response(200, text="<html><body>login required</body></html>")

    config = {"base_url": "http://jira.example.com", "credential_source": "env"}
    provider = JiraProvider(config=config, transport=httpx.MockTransport(handler))
    with pytest.raises(JiraUpstreamError) as exc_info:
        asyncio.run(provider.fetch_issue("PROJ-1234"))
    assert str(exc_info.value) == "Jira 凭据无效或被重定向到登录页"

    def handler_xml(request):
        return httpx.Response(200, text="<?xml version='1.0'?><login/>")

    provider_xml = JiraProvider(config=config, transport=httpx.MockTransport(handler_xml))
    with pytest.raises(JiraUpstreamError):
        asyncio.run(provider_xml.fetch_issue("PROJ-1234"))


def _fake_issue(key, summary, issue_type, status, fix_versions=None, updated="2026-12-29T10:00:00.000+0800"):
    return {
        "key": key,
        "fields": {
            "summary": summary,
            "issuetype": {"name": issue_type},
            "status": {"name": status},
            "priority": {"name": "Medium"},
            "assignee": {"name": "alice"},
            "fixVersions": [{"name": item} for item in (fix_versions or [])],
            "updated": updated,
            "project": {"key": key.split("-")[0]},
        },
    }


def test_jira_mine_api_expansion_fallback_keyword_and_route_order(client, monkeypatch):
    from app.adapters.inputs import jira as jira_module
    from app.api import inputs as inputs_api

    jira_module._ISSUE_TYPE_CACHE.clear()
    requests_seen = []
    search_jqls = []
    issue_type_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        requests_seen.append(request)
        path = request.url.path
        if path == "/rest/api/2/myself":
            return httpx.Response(200, json={"name": "alice"})
        if path == "/rest/api/2/issuetype":
            issue_type_calls.append(request)
            return httpx.Response(
                200,
                json=[
                    {"id": "10001", "name": "故事"},
                    {"id": "10201", "name": "任务"},
                    {"id": "10302", "name": "故事"},
                    {"id": "10002", "name": "任务"},
                    {"id": "10400", "name": "事务"},
                    {"id": "10500", "name": "缺陷"},
                ],
            )
        if path == "/rest/api/2/search":
            jql = request.url.params.get("jql", "")
            search_jqls.append(jql)
            if "cf[10513]" in jql:
                return httpx.Response(400, json={"errorMessages": ["custom field not available"]})
            return httpx.Response(
                200,
                json={
                    "total": 3,
                    "issues": [
                        _fake_issue(
                            "PROJ-1234",
                            "订单查询接口新增渠道过滤参数",
                            "故事",
                            "开发中",
                            ["2026-12"],
                        ),
                        _fake_issue("PROJ-1235", "订单列表缺陷修复", "任务", "待办"),
                        _fake_issue("PROJ-1236", "渠道配置页面", "故事", "已关闭"),
                    ],
                },
            )
        return httpx.Response(404, json={"errorMessages": ["not found"]})

    transport = httpx.MockTransport(handler)
    original_provider = JiraProvider
    monkeypatch.setattr(
        inputs_api,
        "JiraProvider",
        lambda cfg=None: original_provider(config=cfg, transport=transport),
    )
    _clear_jira_env(monkeypatch)
    monkeypatch.setenv("JIRA_USERNAME", "alice")
    monkeypatch.setenv("JIRA_PASSWORD", "secret")

    settings_resp = client.put(
        "/api/v1/settings",
        json={
            "jira": {
                "base_url": "http://jira-mine.test",
                "no_proxy_hosts": ["jira-mine.test"],
                "credential_source": "env",
                "rbw_entry": "",
                "me": "",
            }
        },
    )
    assert settings_resp.status_code == 200, settings_resp.text

    response = client.get(
        "/api/v1/inputs/jira/mine",
        params={
            "project": "PROJ",
            "types": "故事",
            "include_done": "false",
            "include_dev_owner": "true",
            "keyword": "渠道过滤",
            "limit": 50,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["me"] == "alice"
    assert data["total"] == 1
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item == {
        "source_type": "jira",
        "source_key": "PROJ-1234",
        "project": "PROJ",
        "title": "订单查询接口新增渠道过滤参数",
        "issue_type": "故事",
        "status": "开发中",
        "priority": "Medium",
        "assignee": "alice",
        "fix_versions": ["2026-12"],
        "updated": "2026-12-29T10:00:00.000+0800",
    }

    # cf[10513] 首次返回 400 后自动回退到 assignee-only
    assert len(search_jqls) == 2
    assert 'project = "PROJ"' in search_jqls[0]
    assert 'assignee = "alice" OR cf[10513] = "alice"' in search_jqls[0]
    assert "issuetype in (10001, 10302)" in search_jqls[0]
    assert "statusCategory != Done" in search_jqls[0]
    assert "resolution" not in search_jqls[0]
    assert "cf[10513]" not in search_jqls[1]
    assert 'assignee = "alice"' in search_jqls[1]
    assert "statusCategory != Done" in search_jqls[1]
    assert data["jql"] == search_jqls[1]

    # 类型字典按 base_url 缓存
    assert len(issue_type_calls) == 1

    # include_done=true + types=任务（缓存复用，同名任务展开全部 ID）
    response2 = client.get(
        "/api/v1/inputs/jira/mine",
        params={"types": "任务", "include_done": "true"},
    )
    assert response2.status_code == 200, response2.text
    data2 = response2.json()["data"]
    assert data2["total"] == 3
    assert "issuetype in (10201, 10002)" in search_jqls[-1]
    assert "statusCategory != Done" not in search_jqls[-1]
    assert "project =" not in search_jqls[-1]
    assert "cf[10513]" not in search_jqls[-1]
    assert len(issue_type_calls) == 1
    assert all(req.method == "GET" for req in requests_seen)


def test_jira_mine_api_validation_errors(client):
    bad_project = client.get("/api/v1/inputs/jira/mine", params={"project": "bad-lower"})
    assert bad_project.status_code == 400
    assert bad_project.json()["code"] == "VALIDATION_ERROR"
    assert bad_project.json()["details"]["field"] == "project"

    bad_limit = client.get("/api/v1/inputs/jira/mine", params={"limit": 0})
    assert bad_limit.status_code == 400
    assert bad_limit.json()["details"]["field"] == "limit"

    too_large = client.get("/api/v1/inputs/jira/mine", params={"limit": 201})
    assert too_large.status_code == 400
