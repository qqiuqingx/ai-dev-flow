"""本地 API 安全防护：Host / Origin 校验、Content-Type 强制、启动随机 Token 鉴权。

判别顺序：Host -> Origin -> Content-Type -> Token。
- 仅允许本机 Host（可带端口），可通过 AI_DEV_FLOW_ALLOWED_HOSTS 扩展；
- 携带 Origin 的请求必须精确匹配本机来源，可通过 AI_DEV_FLOW_ALLOWED_ORIGINS 扩展；
- /api/v1/* 的 POST/PUT/PATCH 必须使用 application/json；
- 除 /api/v1/health 与静态资源外，/api/v1/* 必须携带有效 Token（恒定时间比较）。
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("ai_dev_flow")

LOCAL_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}
WRITE_METHODS = {"POST", "PUT", "PATCH"}
HEALTH_PATH = "/api/v1/health"
TOKEN_COOKIE_NAME = "ai_dev_flow_token"

_RESTRICTED_QUERY_TOKEN_RE = re.compile(
    r"^/api/v1/runs/[^/]+/steps/[^/]+/logs/stream$"
)
_REPORT_PATH_RE = re.compile(r"^/api/v1/runs/[^/]+/report$")


# ---------------------------------------------------------------------------
# Token 生成与落盘
# ---------------------------------------------------------------------------
def generate_api_token() -> str:
    env_token = os.environ.get("AI_DEV_FLOW_API_TOKEN")
    if env_token is not None and env_token.strip():
        return env_token.strip()
    return secrets.token_urlsafe(32)


def write_token_file(data_dir: Path, token: str) -> Path:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    token_path = data_dir / ".api_token"
    fd = os.open(str(token_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
    finally:
        try:
            os.chmod(str(token_path), 0o600)
        except OSError:
            pass
    return token_path


def tokens_match(provided: Optional[str], expected: Optional[str]) -> bool:
    if not provided or not expected:
        return False
    try:
        return secrets.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        )
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Host / Origin / Content-Type 判断
# ---------------------------------------------------------------------------
def _env_list(name: str) -> list:
    raw = os.environ.get(name) or ""
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


def _parse_host_header(value: str) -> Tuple[str, Optional[str]]:
    raw = (value or "").strip().lower()
    if not raw:
        return "", None
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return "", None
        host = raw[1:end]
        rest = raw[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return "", None
        return host, rest[1:]
    if raw.count(":") == 1:
        host, port = raw.split(":", 1)
        return host, port
    if raw.count(":") > 1:
        # 不带方括号的 IPv6，按完整 host 处理
        return raw, None
    return raw, None


def is_allowed_host(host_header: str, allow_test_host: bool = False) -> bool:
    host, port = _parse_host_header(host_header)
    if not host:
        return False
    if port is not None:
        if not port.isdigit():
            return False
        port_num = int(port)
        if port_num < 1 or port_num > 65535:
            return False
    if allow_test_host and host == "testserver":
        return True
    allowed = set(LOCAL_HOSTNAMES)
    for entry in _env_list("AI_DEV_FLOW_ALLOWED_HOSTS"):
        entry_host, _entry_port = _parse_host_header(entry)
        if entry_host:
            allowed.add(entry_host)
    return host in allowed


def is_allowed_origin(origin: Optional[str]) -> bool:
    if origin is None:
        return True
    raw = origin.strip()
    if not raw:
        # 空 Origin 按缺失处理？显式空字符串异常，按非法处理更安全
        return False
    if raw.lower() == "null":
        return False
    normalized = raw.rstrip("/").lower()
    allowed_env = {
        item.rstrip("/").lower()
        for item in _env_list("AI_DEV_FLOW_ALLOWED_ORIGINS")
    }
    if normalized in allowed_env:
        return True
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    try:
        parsed.port  # 校验端口合法性
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in LOCAL_HOSTNAMES


def is_json_content_type(content_type: Optional[str]) -> bool:
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


# ---------------------------------------------------------------------------
# 鉴权辅助
# ---------------------------------------------------------------------------
def _allows_query_or_cookie_token(method: str, path: str) -> bool:
    if method.upper() != "GET":
        return False
    return bool(_REPORT_PATH_RE.match(path) or _RESTRICTED_QUERY_TOKEN_RE.match(path))


def _extract_token(request: Request, allow_query_or_cookie: bool) -> Optional[str]:
    authorization = request.headers.get("authorization") or ""
    if authorization:
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    header_token = request.headers.get("x-api-token")
    if header_token and header_token.strip():
        return header_token.strip()
    if allow_query_or_cookie:
        query_token = request.query_params.get("token")
        if query_token:
            return query_token
        cookie_token = request.cookies.get(TOKEN_COOKIE_NAME)
        if cookie_token:
            return cookie_token
    return None


def _is_api_v1(path: str) -> bool:
    return path == "/api/v1" or path.startswith("/api/v1/")


def _error_response(status_code: int, code: str, message: str, headers: Optional[Dict[str, str]] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message},
        headers=headers,
    )


def install_security_middleware(app: FastAPI, allow_test_host: bool = False) -> None:
    @app.middleware("http")
    async def security_middleware(request: Request, call_next: Any):
        path = request.url.path
        method = request.method.upper()

        # 1. Host 校验（防 DNS rebinding）
        host_header = request.headers.get("host") or ""
        if not is_allowed_host(host_header, allow_test_host=allow_test_host):
            return _error_response(
                403, "FORBIDDEN", f"Host 不被允许: {host_header or '(missing)'}"
            )

        # 2. Origin 校验（防跨站请求）
        origin = request.headers.get("origin")
        if origin is not None and not is_allowed_origin(origin):
            return _error_response(403, "FORBIDDEN", f"Origin 不被允许: {origin}")

        is_api = _is_api_v1(path)

        # 3. Content-Type 强制（写方法必须 application/json）
        if is_api and method in WRITE_METHODS:
            if not is_json_content_type(request.headers.get("content-type")):
                return _error_response(
                    415,
                    "UNSUPPORTED_MEDIA_TYPE",
                    "写请求必须使用 Content-Type: application/json",
                )

        # 4. Token 鉴权
        if is_api and path != HEALTH_PATH and method != "OPTIONS":
            expected_token = getattr(request.app.state, "api_token", None)
            allow_query = _allows_query_or_cookie_token(method, path)
            provided = _extract_token(request, allow_query)
            if not tokens_match(provided, expected_token):
                return _error_response(
                    401,
                    "UNAUTHORIZED",
                    "缺少或无效的 API Token（请使用 X-API-Token 或 Authorization: Bearer）",
                    headers={"WWW-Authenticate": "Bearer"},
                )

        return await call_next(request)
