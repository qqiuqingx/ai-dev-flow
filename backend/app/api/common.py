"""API 公共响应与请求上下文辅助。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Request
from fastapi.responses import JSONResponse

from ..config import AppConfig
from ..db.database import Database
from ..engine.log_store import LogStore
from ..engine.orchestrator import Orchestrator
from ..utils import json_dumps


def ok(
    data: Any,
    message: str = "success",
    status_code: int = 200,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": "OK", "message": message, "data": data},
    )


class AppContext:
    def __init__(self, request: Request) -> None:
        state = request.app.state
        self.config: AppConfig = state.config
        self.db: Database = state.db
        self.log_store: LogStore = state.log_store
        self.orchestrator: Orchestrator = state.orchestrator


__all__ = ["ok", "AppContext", "json_dumps"]
