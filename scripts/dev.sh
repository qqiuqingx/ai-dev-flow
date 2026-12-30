#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
PYTHON_BIN="$BACKEND_DIR/.venv/bin/python"

if [ ! -x "$PYTHON_BIN" ]; then
  echo "未找到后端虚拟环境：$BACKEND_DIR/.venv，请先执行："
  echo "  python3 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt"
  exit 1
fi

MODE="${1:-full}"
HOST="${AI_DEV_FLOW_HOST:-127.0.0.1}"
PORT="${AI_DEV_FLOW_PORT:-8000}"

build_frontend() {
  if [ ! -d "$FRONTEND_DIR/node_modules" ]; then
    echo "安装前端依赖…"
    (cd "$FRONTEND_DIR" && npm install --no-audit --no-fund)
  fi
  echo "构建前端到 frontend/dist…"
  (cd "$FRONTEND_DIR" && npm run build)
}

case "$MODE" in
  full|"")
    if [ "${AI_DEV_FLOW_SKIP_FRONTEND_BUILD:-0}" != "1" ]; then
      build_frontend
    fi
    echo "启动 ai-dev-flow（后端 + 已构建前端，单端口）：http://$HOST:$PORT"
    cd "$BACKEND_DIR"
    exec "$PYTHON_BIN" -m uvicorn app.main:app --host "$HOST" --port "$PORT" "${@:2}"
    ;;
  dev|hot)
    # 后端 API 端口固定 8000（与 vite.config.ts 代理目标一致），前端 Vite 热更新在 5173
    if [ ! -d "$FRONTEND_DIR/node_modules" ]; then
      (cd "$FRONTEND_DIR" && npm install --no-audit --no-fund)
    fi
    if [ -z "${AI_DEV_FLOW_API_TOKEN:-}" ]; then
      AI_DEV_FLOW_API_TOKEN="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(32))')"
      export AI_DEV_FLOW_API_TOKEN
    fi
    export VITE_API_TOKEN="$AI_DEV_FLOW_API_TOKEN"
    echo "启动后端 API: http://127.0.0.1:8000"
    echo "启动 Vite 热更新前端: http://127.0.0.1:5173 (代理 /api -> 127.0.0.1:8000)"
    echo "已为本机开发模式配置 API Token（AI_DEV_FLOW_API_TOKEN / VITE_API_TOKEN）"
    cd "$BACKEND_DIR"
    "$PYTHON_BIN" -m uvicorn app.main:app --host 127.0.0.1 --port "${AI_DEV_FLOW_DEV_API_PORT:-8000}" &
    BACKEND_PID=$!
    cleanup() {
      kill "$BACKEND_PID" 2>/dev/null || true
    }
    trap cleanup EXIT INT TERM
    cd "$FRONTEND_DIR"
    npm run dev -- --host 127.0.0.1
    ;;
  build)
    build_frontend
    ;;
  test)
    cd "$BACKEND_DIR"
    exec .venv/bin/pytest -q
    ;;
  *)
    echo "用法: $0 [full|dev|build|test]"
    echo "  full  (默认) 构建前端并由 FastAPI 单端口托管（默认 http://127.0.0.1:8000）"
    echo "  dev          并行启动后端 8000 与 Vite 热更新开发服务 5173"
    echo "  build        仅构建前端到 frontend/dist"
    echo "  test         运行后端 pytest 测试"
    echo "环境变量: AI_DEV_FLOW_HOST / AI_DEV_FLOW_PORT / AI_DEV_FLOW_DATA_DIR / AI_DEV_FLOW_SKIP_FRONTEND_BUILD / AI_DEV_FLOW_API_TOKEN"
    exit 1
    ;;
esac
