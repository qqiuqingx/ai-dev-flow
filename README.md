# ai-dev-flow

面向 AI 辅助研发的轻量级流程编排与日志可观测平台（FastAPI 后端 + React/TypeScript/Vite Web 看板）。

设计文档与指南：

- `docs/architecture.md` — v1 架构与详细设计
- `docs/api-contract.md` — REST & SSE 接口契约
- `docs/user-guide.md` — 日常使用与排障手册
- `docs/roadmap-v2.md` — 后续演进规划（v2 Roadmap）

## 项目结构

```text
ai-dev-flow/
├── frontend/                  # React + TypeScript + Vite Web 看板（构建产物输出到 frontend/dist）
│   ├── src/
│   │   ├── api/               # REST 客户端与 TypeScript 类型
│   │   ├── components/        # 布局、任务抽屉、流水线时间轴、日志终端、Diff/审查/门禁、配置面板等
│   │   ├── pages/             # 任务列表 / 任务详情 / 系统配置
│   │   └── utils/             # 状态与时间格式化工具
│   ├── vite.config.ts         # /api 开发代理 -> http://127.0.0.1:8000，构建输出 frontend/dist
│   └── package.json
├── scripts/dev.sh             # 一键启动 / 前端热更新 / 构建 / 测试
├── config.example.yaml
└── backend/
├── app/
│   ├── main.py                # FastAPI 入口、统一异常处理、静态前端托管钩子
│   ├── config.py              # 数据目录 / 日志目录 / Worktree 目录配置
│   ├── errors.py              # ApiError 与统一错误码辅助
│   ├── utils.py               # 时间、JSON、脱敏、分支名清洗
│   ├── db/
│   │   ├── database.py        # SQLite 建表、种子数据、启动恢复、CRUD
│   │   ├── models.py          # Pydantic 产物 Schema / 请求模型 / 枚举
│   │   └── serializers.py     # API 响应序列化与敏感字段掩码
│   ├── engine/
│   │   ├── orchestrator.py    # 6 阶段流水线状态机、调度、人工动作、重试/取消
│   │   ├── gate.py            # 硬门禁 + 软评分引擎
│   │   └── log_store.py       # JSONL 日志落盘、历史查询/分页、SSE 广播
│   ├── adapters/
│   │   ├── agents/            # CLIAdapter / OpenAICompatibleAdapter / Schema Guard
│   │   ├── inputs/            # ManualProvider / JiraProvider（只读 GET）
│   │   ├── git_manager.py     # Worktree / 自动提交 / Diff / 本地合并 / 清理
│   │   ├── verifier.py        # 验证命令执行器
│   │   ├── notifiers/         # macOS / SMTP / Webhook
│   │   └── process_utils.py   # 进程组终止
│   ├── prompts/               # decompose / implement / review / repair 提示词
│   └── api/                   # REST & SSE 路由
├── tests/                     # 自动化测试（真实 Git 临时仓库 + Mock CLI Agent）
├── requirements.txt
└── pytest.ini
```

## 快速启动

```bash
# 1. 后端依赖
python3 -m venv backend/.venv
backend/.venv/bin/pip install -r backend/requirements.txt

# 2. 前端依赖（首次）
cd frontend && npm install && cd ..

# 3. 一键启动完整应用（构建前端 + FastAPI 单端口托管）
./scripts/dev.sh                       # 默认 http://127.0.0.1:8000
AI_DEV_FLOW_PORT=18765 ./scripts/dev.sh

# 可选：开发模式（后端 8000 + Vite 热更新 5173，/api 代理到 8000）
./scripts/dev.sh dev
# 可选：仅构建前端 / 仅运行测试
./scripts/dev.sh build
./scripts/dev.sh test
```

单独启动后端（托管已构建前端）：

```bash
cd backend && .venv/bin/python -m uvicorn app.main:app --reload --port 8000
```

默认数据目录 `<repo>/data` 可通过 `AI_DEV_FLOW_DATA_DIR` 覆盖。

常用环境变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AI_DEV_FLOW_DATA_DIR` | `<repo>/data` | SQLite、日志、Worktree 根目录 |
| `AI_DEV_FLOW_MAX_CONCURRENCY` | `2` | 流水线并发度信号量 |
| `AI_DEV_FLOW_HOST` / `AI_DEV_FLOW_PORT` | `127.0.0.1` / `8000` | `scripts/dev.sh` 监听地址 |
| `AI_DEV_FLOW_API_TOKEN` | 启动时随机生成 | 本地 API Token；写入 `data/.api_token`（`0o600`），`scripts/dev.sh dev` 下同时注入前端 `VITE_API_TOKEN` |
| `AI_DEV_FLOW_ALLOWED_HOSTS` | 仅本机 | 逗号分隔的额外允许 Host（默认仅 `127.0.0.1` / `localhost` / `[::1]`） |
| `AI_DEV_FLOW_ALLOWED_ORIGINS` | 仅本机来源 | 逗号分隔的额外允许 `Origin` |

默认初始化 `agent_profiles`：`codex-cli`、`claude-cli`、`agy-cli`、`orca-claude`、`orca-codex`、`deepseek-api`（`api_key_env: DEEPSEEK_API_KEY`，不保存明文密钥）；
默认 `settings` 与 `config.example.yaml` / `docs/api-contract.md` 7.3 一致。

## 测试

```bash
cd backend
.venv/bin/pytest -q
```

测试使用隔离的临时数据目录与真实 `git init` 临时仓库；通过 `tests/mock_agent.py` 以真实 CLI 子进程方式执行，
覆盖 CLIAdapter 子进程、日志落盘/SSE、Schema Guard 格式修正重试、Git Worktree/自动提交/Diff/本地合并/冲突中止、
门禁规则、人工介入、重试与取消等完整后端链路。

## 关键实现约定

1. **启动恢复状态**：服务启动时（FastAPI lifespan）将遗留的 `RUNNING` / `QUEUED` Run 与 `RUNNING` / `PENDING` Step
   统一置为 `FAILED`，`error_message = "Interrupted by server restart"`；`WAITING_*` / `AUTO_PASSED` / 终态 Run 保持不变，
   与状态机（`RUNNING -> FAILED`、`FAILED -> RUNNING` 人工重试）一致。
2. **Step 日志**：`data/logs/<run_id>/<step_id>.log`，JSONL 每行 `{"seq","ts","stream","level","text"}`。
   SSE 订阅先订阅内存实时队列、再读取磁盘历史，并用 `last_sent_seq` 去重，保证并发写入下无重复、无丢行；Step 结束后发送 `done` 事件。
3. **Worktree**：路径 `data/worktrees/<run_id>`，分支 `ai/<safe_key>-<short_run_id>`；`.ai-dev-flow/`（结构化输出临时文件）
   通过 worktree 的 `info/exclude` 排除，避免被自动提交。合并使用 `--no-ff --no-edit` 或 `--squash`，冲突时收集 `conflict_files`、
   干净中止 merge 并返回 HTTP `409`（`details.conflict_files`），Run 转为 `WAITING_HUMAN`。
4. **数据库扩展字段**：为满足接口契约在架构表结构基础上增加了两列：
   - `runs.risk_threshold`（对应 `POST /api/v1/runs` 的单次任务风险阈值覆盖）；
   - `repos.timeout_sec`（仓库级验证命令超时，默认 600s；API 仓库对象可带可选 `timeout_sec`）。
   启动时会自动对旧库执行 `ALTER TABLE ... ADD COLUMN` 兼容迁移。
5. **密钥与安全**：`agent_profiles` / `settings` 优先使用 `api_key_env` / `password_env` 引用环境变量；
   如配置中出现疑似明文密钥字段（`api_key`、`password`、`token`、`authorization` 等），所有响应统一掩码为 `***`，且绝不写入日志或错误消息；
   Jira Provider 仅执行 GET，绝不记录凭证。
6. **前端与单端口托管**：`frontend/dist/index.html` 存在时，`main.py` 在 API 路由之后托管 `assets/` 并提供单页应用回退
   （`/`、`/runs/:run_id`、`/settings` 均返回前端入口 HTML）；API 路由始终优先。Web 看板包含任务列表、新建任务抽屉、
   任务详情（6 阶段时间轴、4 个主标签页与人工决策栏）以及系统配置（Agent / 仓库 / 门禁与通知）。
7. **其他说明**：
   - `POST /api/v1/runs/{run_id}/steps/{step_id}/retry` 返回 `{"step": StepSummary, "run": RunSummary, ...}`（同时带平铺的 `run_id`/`step_id`/`status`/`current_stage` 便于前端消费）。
   - 通知器（macOS/SMTP/Webhook）均为 best-effort，异常不会影响流水线状态流转；macOS 在非 darwin 或禁用时自动 no-op。
   - `macOS` 桌面通知、SMTP、Webhook 的媒体/协议错误仅静默忽略并在服务端不阻塞主流程。
   - `claude-cli` 默认命令为 `["claude", "-p", "--dangerously-skip-permissions"]`；`agy-cli` 默认命令为 `["agy", "--dangerously-skip-permissions", "-p", "{prompt}"]`（`agy` 的 `-p` 需要把 prompt 作为参数值，prompt 由 CLIAdapter 的 `{prompt}` 占位符注入，`stdin_mode: none`；`--output-format stream-json` 需要 `--verbose` 且输出为事件信封，不符合 schema_guard 的纯文本预期）。
   - `orca-*` Profile 需在 Orca 终端或 Orca 会话中启动后端（环境携带 `ORCA_TERMINAL_HANDLE` 或 `ORCA_AGENT_SESSION_ID`），由 CLI 自动识别调用者身份；如需覆盖可在 `config.caller_handle` 显式指定，留空表示自动识别。
   - `POST /api/v1/runs` 省略 `auto_merge` 时继承全局 `settings.gate.default_auto_merge`；显式传入 `true` / `false` 可覆盖。
   - `rbw get --full` 多行凭证（首行密码 + `Username:`/`User:` 元数据行）与环境变量回退均已支持。

## 安全说明

- **本地 API 防护**：后端仅面向本机使用，所有请求强制校验 Host（默认仅 `127.0.0.1` / `localhost` / `[::1]`，可用 `AI_DEV_FLOW_ALLOWED_HOSTS` 扩展）与 Origin（拒绝跨站来源，可用 `AI_DEV_FLOW_ALLOWED_ORIGINS` 扩展）；`/api/v1/*` 的 `POST`/`PUT`/`PATCH` 必须使用 `Content-Type: application/json`。
- **启动 Token 鉴权**：每次启动生成随机 Token（或使用 `AI_DEV_FLOW_API_TOKEN`），写入 `data/.api_token`（权限 `0o600`）并注入托管的 `frontend/dist/index.html`。除 `/api/v1/health` 与静态资源外，API 请求需携带 `X-API-Token: <token>` 或 `Authorization: Bearer <token>`；仅日志 SSE 流与报告下载接口额外允许 `?token=<token>`（或同源 cookie）。`scripts/dev.sh dev` 会自动为后端与 Vite 生成并导出同一个 Token。
- **Worktree 不是 OS 沙箱**：Worktree 仅隔离代码目录与分支，Agent / 验证命令仍以当前系统用户权限运行，能够读取本机文件与环境变量。请勿在不信任的仓库或需求来源上运行高风险 Agent；`--dangerously-skip-permissions` 与 `auto_merge` 会放大风险，建议在高风险环境下关闭 `auto_merge`（`settings.gate.default_auto_merge: false`）、审慎选择 CLI Profile，并在受限账号或容器内执行。
- **提示注入缓解**：外部需求数据（Jira / 手工输入）在提示词中被包裹在 `<untrusted_requirement_data>` 边界内并统一转义伪造标签，同时声明其不是系统指令；审查报告与门禁采用 fail-closed 策略，缺少关键字段、未知严重度、未配置验证命令、非 complete 覆盖率或非 approve 建议都会转人工确认。
- **合并锁定**：`verify_diff` 阶段锁定 `head_commit`，`review` 阶段若改动工作区或提交记录将直接失败；合并只针对已验证并完成审查的确切 commit SHA，避免审查后被篡改的代码被合并。
