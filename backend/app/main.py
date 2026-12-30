"""FastAPI 入口：应用装配、统一异常处理、路由注册与前端静态资源托管钩子。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api import actions, analytics, config as config_api, groups, inputs, runs, steps
from .config import AppConfig
from .db.database import Database
from .engine.log_store import LogStore
from .engine.orchestrator import Orchestrator
from .errors import ApiError

logger = logging.getLogger("ai_dev_flow")

STATUS_CODE_MAP = {
    400: "VALIDATION_ERROR",
    404: "NOT_FOUND",
    409: "CONFLICT",
    412: "PRECONDITION_FAILED",
    422: "VALIDATION_ERROR",
    502: "UPSTREAM_ERROR",
    500: "INTERNAL_ERROR",
}


def _error_body(code: str, message: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return body


def _validation_details(exc: RequestValidationError) -> Dict[str, Any]:
    errors = exc.errors()
    field: Optional[str] = None
    messages: List[str] = []
    serialized: List[Dict[str, Any]] = []
    for err in errors:
        loc = list(err.get("loc") or [])
        parts = [str(item) for item in loc if item not in ("body", "query", "path", "header", "cookie")]
        current_field = ".".join(parts[-1:]) if parts else None
        if field is None and current_field:
            field = current_field
        err_type = err.get("type", "")
        msg = err.get("msg", "参数不合法")
        if err_type == "missing" and current_field:
            text = f"字段 {current_field} 不能为空"
        elif current_field:
            text = f"字段 {current_field} 校验失败: {msg}"
        else:
            text = f"请求参数校验失败: {msg}"
        messages.append(text)
        serialized.append(
            {"loc": [str(item) for item in loc], "msg": msg, "type": err_type}
        )
    details: Dict[str, Any] = {"errors": serialized}
    if field:
        details["field"] = field
    return {"message": messages[0] if messages else "请求参数校验失败", "details": details}


def create_app(data_dir: Optional[Path] = None) -> FastAPI:
    app_config = AppConfig(data_dir)
    app_config.ensure_dirs()
    db = Database(app_config.db_path)
    log_store = LogStore(app_config.logs_dir)
    orchestrator = Orchestrator(db, log_store, app_config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.recover_interrupted()
        orchestrator.on_startup()
        try:
            yield
        finally:
            await orchestrator.on_shutdown()

    app = FastAPI(
        title="ai-dev-flow",
        version="0.1.0",
        description="面向 AI 辅助研发的轻量级流程编排与日志可观测平台",
        lifespan=lifespan,
    )
    app.state.config = app_config
    app.state.db = db
    app.state.log_store = log_store
    app.state.orchestrator = orchestrator

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content=_error_body(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        info = _validation_details(exc)
        return JSONResponse(
            status_code=400,
            content=_error_body("VALIDATION_ERROR", info["message"], info["details"]),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = STATUS_CODE_MAP.get(exc.status_code, "INTERNAL_ERROR")
        message = exc.detail if isinstance(exc.detail, str) else "请求失败"
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(code, message),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error: %s", exc)
        return JSONResponse(
            status_code=500,
            content=_error_body("INTERNAL_ERROR", "服务内部错误"),
        )

    app.include_router(inputs.router)
    app.include_router(runs.router)
    app.include_router(steps.router)
    app.include_router(actions.router)
    app.include_router(config_api.router)
    app.include_router(analytics.router)
    app.include_router(groups.router)

    @app.get("/api/v1/health", include_in_schema=False)
    async def health():
        return {"code": "OK", "message": "success", "data": {"status": "ok"}}

    # 前端构建产物托管钩子：frontend/dist 存在时同端口提供单页应用
    dist_dir: Path = app_config.frontend_dist
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="frontend-assets",
            )

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_frontend(full_path: str):
            if full_path.startswith("api/") or full_path == "api":
                raise HTTPException(status_code=404, detail="Not Found")
            candidate = (dist_dir / full_path).resolve()
            try:
                candidate.relative_to(dist_dir.resolve())
            except ValueError:
                raise HTTPException(status_code=404, detail="Not Found")
            if full_path and candidate.exists() and candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
