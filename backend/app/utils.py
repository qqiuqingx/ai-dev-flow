"""通用工具函数：时间、JSON、敏感信息脱敏、分支名清洗等。"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

SECRET_KEY_PATTERNS = (
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret",
    "token",
    "authorization",
    "credential",
)

SECRET_VALUE_RE = re.compile(r"^(sk-[A-Za-z0-9_\-]{4,}|Bearer\s+.{4,})$")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def json_loads(text: Optional[str], default: Any = None) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def _is_secret_config_key(key: str) -> bool:
    low = key.lower()
    if low.endswith("_env") or low == "password_env":
        return False
    return any(pattern in low for pattern in SECRET_KEY_PATTERNS)


def mask_secrets(value: Any) -> Any:
    """递归掩码响应配置中的疑似密钥字段，避免把明文凭据返回给前端。"""
    if isinstance(value, dict):
        masked: Dict[str, Any] = {}
        for key, val in value.items():
            if isinstance(key, str) and _is_secret_config_key(key) and val not in (None, ""):
                masked[key] = "***"
            else:
                masked[key] = mask_secrets(val)
        return masked
    if isinstance(value, list):
        return [mask_secrets(item) for item in value]
    if isinstance(value, str) and SECRET_VALUE_RE.match(value.strip()):
        return "***"
    return value


def sanitize_branch_key(raw: Optional[str], fallback: str) -> str:
    text = raw if raw else fallback
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-._")
    return cleaned or fallback


def short_run_id(run_id: str) -> str:
    parts = run_id.split("_")
    return parts[-1] if parts else run_id[-6:]


def truncate(text: Optional[str], limit: int) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + "...(truncated)"


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def parse_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_list_str(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if item is not None]
    return [str(value)]
