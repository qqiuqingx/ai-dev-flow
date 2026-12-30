"""Jira 只读 Provider：严格仅发起 GET 请求，支持 rbw 凭证与环境变量回退。"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

RBW_LOCKED_HINT = "rbw 未解锁（agent 未运行或已锁定），请先在终端执行 rbw unlock 后重试"
JIRA_REDIRECT_HINT = "Jira 凭据无效或被重定向到登录页"

# 按 base_url 缓存 issue type 列表，避免重复查询（同一 Jira 实例类型字典基本不变）
_ISSUE_TYPE_CACHE: Dict[str, List[Dict[str, Any]]] = {}


class JiraNotFoundError(Exception):
    pass


class JiraUpstreamError(Exception):
    pass


def _flatten_document(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_flatten_document(item) for item in value)
    if isinstance(value, dict):
        if value.get("type") == "text" and "text" in value:
            return str(value.get("text") or "")
        parts: List[str] = []
        for key in ("content", "text", "value"):
            if key in value:
                parts.append(_flatten_document(value[key]))
        return "".join(parts)
    return str(value)


def _host_in_no_proxy(host: str, no_proxy_hosts: List[str]) -> bool:
    if not host:
        return False
    host_low = host.lower()
    for entry in no_proxy_hosts or []:
        item = str(entry).strip().lower()
        if not item:
            continue
        if host_low == item or host_low.endswith("." + item):
            return True
    return False


def _quote_jql(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class JiraProvider:
    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config or {}
        self.transport = transport
        self._rbw_error: Optional[str] = None

    # ------------------------------------------------------------------
    # rbw 凭证读取
    # ------------------------------------------------------------------
    def _rbw_bin(self) -> str:
        return shutil.which("rbw") or "/opt/homebrew/bin/rbw"

    async def _run_rbw(self, args: List[str], timeout: float = 10.0) -> Optional[Tuple[int, str]]:
        try:
            proc = await asyncio.create_subprocess_exec(
                self._rbw_bin(),
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                stdin=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode, stdout.decode("utf-8", errors="replace").strip()
        except FileNotFoundError:
            self._rbw_error = "未找到 rbw 可执行文件"
            return None
        except (OSError, asyncio.TimeoutError):
            return None

    async def _rbw_is_unlocked(self) -> bool:
        result = await self._run_rbw(["unlocked"], timeout=10.0)
        if result is None:
            return False
        returncode, _ = result
        return returncode == 0

    async def _rbw_lookup(self, entry: str) -> Optional[Dict[str, Optional[str]]]:
        self._rbw_error = None
        if not await self._rbw_is_unlocked():
            if not self._rbw_error:
                self._rbw_error = RBW_LOCKED_HINT
            return None
        candidates = [
            ["get", "--raw", entry],
            ["get", "--full", entry],
            ["get", entry],
        ]
        for args in candidates:
            result = await self._run_rbw(args, timeout=10.0)
            if result is None:
                continue
            returncode, text = result
            if returncode != 0 or not text:
                continue
            parsed = self._parse_credential_text(text)
            if parsed:
                return parsed
        return None

    def _parse_credential_text(self, text: str) -> Optional[Dict[str, Optional[str]]]:
        stripped = text.strip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                data_obj = obj.get("data") if isinstance(obj.get("data"), dict) else {}

                def _pick(keys: Tuple[str, ...]) -> Any:
                    for source in (data_obj, obj):
                        for key in keys:
                            value = source.get(key)
                            if value not in (None, ""):
                                return value
                    return None

                token = _pick(("token",))
                if token:
                    return {"token": str(token)}
                username = _pick(("username", "login", "user", "email"))
                password = _pick(("password", "value", "secret"))
                if password is not None:
                    return {
                        "username": str(username) if username else None,
                        "password": str(password),
                    }
        lines = [line.strip() for line in stripped.splitlines() if line.strip()]
        if len(lines) > 1:
            # rbw get --full 输出：第一行是密码，后续为 "Key: value" 元数据行
            first_line = lines[0]
            metadata: Dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    metadata[key.strip().lower()] = value.strip()
            password: Optional[str] = first_line
            first_key, separator, first_value = first_line.partition(":")
            first_key_low = first_key.strip().lower()
            if separator:
                if first_key_low in ("password", "passwd", "secret"):
                    password = first_value.strip()
                elif first_key_low in ("username", "user", "login", "email"):
                    metadata.setdefault(first_key_low, first_value.strip())
                    password = None
            if password is None:
                password = (
                    metadata.get("password")
                    or metadata.get("passwd")
                    or metadata.get("secret")
                )
            username = (
                metadata.get("username")
                or metadata.get("user")
                or metadata.get("login")
                or metadata.get("email")
                or self.config.get("username")
                or self._env_lookup("username_env", ("JIRA_USERNAME", "JIRA_USER"))
            )
            if password:
                return {"username": username, "password": password}
            return None
        if ":" in stripped:
            username, password = stripped.split(":", 1)
            return {"username": username.strip() or None, "password": password}
        return {
            "username": self.config.get("username")
            or self._env_lookup("username_env", ("JIRA_USERNAME", "JIRA_USER")),
            "password": stripped,
        }

    def _env_lookup(self, config_key: Optional[str], defaults: Tuple[str, ...]) -> Optional[str]:
        names: List[str] = []
        if config_key:
            specific = self.config.get(config_key)
            if specific:
                names.append(str(specific))
        names.extend(defaults)
        for name in names:
            value = os.environ.get(name)
            if value:
                return value
        return None

    def _env_credentials(self) -> Optional[Dict[str, Optional[str]]]:
        token = self._env_lookup("token_env", ("JIRA_TOKEN",))
        if token:
            return {"token": token}
        username = self._env_lookup("username_env", ("JIRA_USERNAME", "JIRA_USER")) or self.config.get(
            "username"
        )
        password = self._env_lookup("password_env", ("JIRA_PASSWORD", "JIRA_PASS"))
        if username and password:
            return {"username": str(username), "password": str(password)}
        return None

    async def _resolve_credentials(self) -> Dict[str, Optional[str]]:
        self._rbw_error = None
        source = str(self.config.get("credential_source") or "rbw")
        rbw_entry = str(self.config.get("rbw_entry") or "")
        if source == "rbw" and rbw_entry:
            creds = await self._rbw_lookup(rbw_entry)
            if creds and (creds.get("password") or creds.get("token")):
                return creds
        env_creds = self._env_credentials()
        if env_creds:
            return env_creds
        if self._rbw_error:
            raise JiraUpstreamError(self._rbw_error)
        raise JiraUpstreamError("未找到可用的 Jira 凭证（rbw 或环境变量均不可用）")

    # ------------------------------------------------------------------
    # HTTP GET 与响应处理
    # ------------------------------------------------------------------
    def _base_url(self) -> str:
        return str(self.config.get("base_url") or "http://jira.example.com").rstrip("/")

    def _client_kwargs(self) -> Dict[str, Any]:
        base_url = self._base_url()
        parsed = urlparse(base_url)
        host = parsed.hostname or ""
        no_proxy_hosts = list(self.config.get("no_proxy_hosts") or [])
        bypass_proxy = _host_in_no_proxy(host, no_proxy_hosts)
        kwargs: Dict[str, Any] = {
            "timeout": httpx.Timeout(20.0),
            "trust_env": not bypass_proxy,
            "follow_redirects": True,
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return kwargs

    def _auth_headers(self, credentials: Dict[str, Optional[str]]) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if credentials.get("token"):
            headers["Authorization"] = f"Bearer {credentials['token']}"
        elif credentials.get("username") and credentials.get("password") is not None:
            raw = f"{credentials['username']}:{credentials['password']}".encode("utf-8")
            headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        else:
            raise JiraUpstreamError("Jira 凭证格式不完整")
        return headers

    async def _http_get(
        self,
        credentials: Dict[str, Optional[str]],
        path: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        url = f"{self._base_url()}{path}"
        headers = self._auth_headers(credentials)
        try:
            async with httpx.AsyncClient(**self._client_kwargs()) as client:
                return await client.get(url, headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise JiraUpstreamError(f"Jira 接口访问失败: {exc.__class__.__name__}") from exc

    def _ensure_json_payload(
        self, response: httpx.Response, not_found_message: Optional[str] = None
    ) -> Any:
        if response.status_code == 404:
            if not_found_message:
                raise JiraNotFoundError(not_found_message)
            raise JiraUpstreamError("Jira 接口返回 HTTP 404")
        if response.status_code in (401, 403):
            raise JiraUpstreamError(f"Jira 认证失败（HTTP {response.status_code}）")
        if response.status_code >= 400:
            raise JiraUpstreamError(f"Jira 接口返回 HTTP {response.status_code}")
        text = response.text or ""
        text_low = text.lstrip().lower()
        if text_low.startswith("<?xml") or text_low.startswith("<html"):
            raise JiraUpstreamError(JIRA_REDIRECT_HINT)
        try:
            return response.json()
        except ValueError as exc:
            raise JiraUpstreamError("Jira 返回内容不是合法 JSON") from exc

    # ------------------------------------------------------------------
    # 单据详情
    # ------------------------------------------------------------------
    async def fetch_issue(self, issue_key: str) -> Dict[str, Any]:
        credentials = await self._resolve_credentials()
        response = await self._http_get(
            credentials, f"/rest/api/2/issue/{issue_key}"
        )
        payload = self._ensure_json_payload(
            response, not_found_message=f"Jira 单据不存在: {issue_key}"
        )
        fields = payload.get("fields") if isinstance(payload, dict) else {}
        fields = fields if isinstance(fields, dict) else {}
        comments_raw = ((fields.get("comment") or {}).get("comments")) or []
        comments = [
            _flatten_document(item.get("body"))
            for item in comments_raw
            if isinstance(item, dict)
        ]
        issue_type = fields.get("issuetype") or {}
        status = fields.get("status") or {}
        priority = fields.get("priority") or {}
        assignee = fields.get("assignee") or {}
        fix_versions = fields.get("fixVersions") or []
        assignee_name = (
            assignee.get("name")
            or assignee.get("displayName")
            or assignee.get("emailAddress")
            if isinstance(assignee, dict)
            else None
        )
        metadata = {
            "issue_type": issue_type.get("name") if isinstance(issue_type, dict) else None,
            "status": status.get("name") if isinstance(status, dict) else None,
            "priority": priority.get("name") if isinstance(priority, dict) else None,
            "assignee": assignee_name,
            "fix_versions": [
                item.get("name")
                for item in fix_versions
                if isinstance(item, dict) and item.get("name")
            ],
        }
        return {
            "source_type": "jira",
            "source_key": issue_key,
            "title": str(fields.get("summary") or ""),
            "description": _flatten_document(fields.get("description")),
            "acceptance_criteria": [],
            "comments": comments,
            "metadata": metadata,
        }

    # ------------------------------------------------------------------
    # 我的 Jira 任务 / 归属我的故事
    # ------------------------------------------------------------------
    async def _fetch_myself(self, credentials: Dict[str, Optional[str]]) -> Optional[str]:
        response = await self._http_get(credentials, "/rest/api/2/myself")
        payload = self._ensure_json_payload(response)
        if isinstance(payload, dict):
            name = payload.get("name") or payload.get("key")
            if name:
                return str(name)
        return None

    async def _fetch_issue_types(
        self, credentials: Dict[str, Optional[str]]
    ) -> List[Dict[str, Any]]:
        base_url = self._base_url()
        cached = _ISSUE_TYPE_CACHE.get(base_url)
        if cached is not None:
            return cached
        response = await self._http_get(credentials, "/rest/api/2/issuetype")
        payload = self._ensure_json_payload(response)
        issue_types = (
            [item for item in payload if isinstance(item, dict)]
            if isinstance(payload, list)
            else []
        )
        _ISSUE_TYPE_CACHE[base_url] = issue_types
        return issue_types

    async def _resolve_me(self, credentials: Dict[str, Optional[str]]) -> str:
        configured = str(self.config.get("me") or "").strip()
        if configured:
            return configured
        try:
            name = await self._fetch_myself(credentials)
            if name:
                return name
        except JiraUpstreamError:
            if credentials.get("username"):
                return str(credentials["username"])
            raise
        if credentials.get("username"):
            return str(credentials["username"])
        raise JiraUpstreamError("无法解析当前 Jira 用户（myself 未返回 name 且未配置 me）")

    async def _resolve_type_filter(
        self,
        credentials: Dict[str, Optional[str]],
        types: Optional[Any],
    ) -> Optional[str]:
        if not types:
            return None
        if isinstance(types, str):
            tokens = [item.strip() for item in types.split(",") if item.strip()]
        else:
            tokens = [str(item).strip() for item in types if str(item).strip()]
        if not tokens:
            return None
        issue_types = await self._fetch_issue_types(credentials)
        by_id: Dict[str, Dict[str, Any]] = {}
        by_name: Dict[str, List[str]] = {}
        for item in issue_types:
            type_id = item.get("id")
            type_name = item.get("name")
            if type_id is not None:
                by_id[str(type_id)] = item
            if type_name and type_id is not None:
                by_name.setdefault(str(type_name).strip().lower(), []).append(str(type_id))
        resolved_ids: List[str] = []
        unresolved_names: List[str] = []

        def _add_id(value: str) -> None:
            if value not in resolved_ids:
                resolved_ids.append(value)

        for token in tokens:
            if token in by_id:
                _add_id(token)
                continue
            matched_ids = by_name.get(token.lower())
            if matched_ids:
                for matched in matched_ids:
                    _add_id(matched)
                continue
            if token.isdigit():
                _add_id(token)
                continue
            unresolved_names.append(token)
        if resolved_ids:
            return "issuetype in (" + ", ".join(resolved_ids) + ")"
        if unresolved_names:
            quoted = ", ".join(f'"{_quote_jql(name)}"' for name in unresolved_names)
            return f"issuetype in ({quoted})"
        return None

    @staticmethod
    def _build_mine_jql(
        *,
        me: str,
        project: Optional[str],
        type_clause: Optional[str],
        include_done: bool,
        include_dev_owner: bool,
    ) -> str:
        clauses: List[str] = []
        if project:
            clauses.append(f'project = "{_quote_jql(project)}"')
        me_quoted = _quote_jql(me)
        if include_dev_owner:
            clauses.append(f'(assignee = "{me_quoted}" OR cf[10513] = "{me_quoted}")')
        else:
            clauses.append(f'assignee = "{me_quoted}"')
        if type_clause:
            clauses.append(type_clause)
        if not include_done:
            clauses.append("statusCategory != Done")
        return " AND ".join(clauses)

    async def fetch_my_issues(
        self,
        *,
        project: Optional[str] = None,
        types: Optional[Any] = None,
        include_done: bool = False,
        include_dev_owner: bool = True,
        keyword: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        credentials = await self._resolve_credentials()
        me = await self._resolve_me(credentials)
        type_clause = await self._resolve_type_filter(credentials, types)
        jql = self._build_mine_jql(
            me=me,
            project=project,
            type_clause=type_clause,
            include_done=include_done,
            include_dev_owner=include_dev_owner,
        )
        search_params: Dict[str, Any] = {
            "jql": jql,
            "startAt": 0,
            "maxResults": limit,
            "fields": "summary,issuetype,status,priority,assignee,fixVersions,updated,project",
        }
        response = await self._http_get(credentials, "/rest/api/2/search", params=search_params)
        if include_dev_owner and response.status_code == 400:
            # 自定义字段 cf[10513] 在当前 Jira 不可用时自动回退到仅 assignee
            jql = self._build_mine_jql(
                me=me,
                project=project,
                type_clause=type_clause,
                include_done=include_done,
                include_dev_owner=False,
            )
            search_params["jql"] = jql
            response = await self._http_get(
                credentials, "/rest/api/2/search", params=search_params
            )
        payload = self._ensure_json_payload(response)
        issues = payload.get("issues") if isinstance(payload, dict) else []
        issues = issues if isinstance(issues, list) else []

        items: List[Dict[str, Any]] = []
        for raw_issue in issues:
            if not isinstance(raw_issue, dict):
                continue
            key = str(raw_issue.get("key") or "")
            fields = raw_issue.get("fields") if isinstance(raw_issue.get("fields"), dict) else {}
            issue_type = fields.get("issuetype") if isinstance(fields.get("issuetype"), dict) else {}
            status = fields.get("status") if isinstance(fields.get("status"), dict) else {}
            priority = fields.get("priority") if isinstance(fields.get("priority"), dict) else {}
            assignee = fields.get("assignee") if isinstance(fields.get("assignee"), dict) else {}
            project_obj = fields.get("project") if isinstance(fields.get("project"), dict) else {}
            fix_versions = fields.get("fixVersions") if isinstance(fields.get("fixVersions"), list) else []
            project_key = (
                project_obj.get("key")
                or (key.split("-")[0] if "-" in key else "")
            )
            assignee_name = (
                assignee.get("name")
                or assignee.get("displayName")
                or assignee.get("emailAddress")
                or ""
            )
            items.append(
                {
                    "source_type": "jira",
                    "source_key": key,
                    "project": str(project_key or ""),
                    "title": str(fields.get("summary") or ""),
                    "issue_type": str(issue_type.get("name") or ""),
                    "status": str(status.get("name") or ""),
                    "priority": str(priority.get("name") or ""),
                    "assignee": str(assignee_name),
                    "fix_versions": [
                        str(item.get("name"))
                        for item in fix_versions
                        if isinstance(item, dict) and item.get("name")
                    ],
                    "updated": str(fields.get("updated") or ""),
                }
            )
        keyword_text = (keyword or "").strip().lower()
        if keyword_text:
            items = [
                item
                for item in items
                if keyword_text in item["source_key"].lower()
                or keyword_text in item["title"].lower()
            ]
        items = items[:limit]
        return {
            "me": me,
            "total": len(items),
            "jql": jql,
            "items": items,
        }
