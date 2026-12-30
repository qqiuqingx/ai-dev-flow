"""统一 API 错误类型与错误码。"""
from __future__ import annotations

from typing import Any, Dict, Optional


class ApiError(Exception):
    def __init__(
        self,
        http_status: int,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.message = message
        self.details = details


def validation_error(message: str, field: Optional[str] = None, **extra: Any) -> ApiError:
    details: Dict[str, Any] = {}
    if field is not None:
        details["field"] = field
    details.update(extra)
    return ApiError(400, "VALIDATION_ERROR", message, details or None)


def not_found(message: str, **extra: Any) -> ApiError:
    return ApiError(404, "NOT_FOUND", message, extra or None)


def conflict(message: str, **extra: Any) -> ApiError:
    return ApiError(409, "CONFLICT", message, extra or None)


def precondition_failed(message: str, **extra: Any) -> ApiError:
    return ApiError(412, "PRECONDITION_FAILED", message, extra or None)


def upstream_error(message: str, **extra: Any) -> ApiError:
    return ApiError(502, "UPSTREAM_ERROR", message, extra or None)
