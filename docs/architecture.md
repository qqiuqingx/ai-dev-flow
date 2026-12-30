# ai-dev-flow 架构设计文档

> **版本**：v0.1（MVP 设计稿）  
> **定位**：面向 AI 辅助研发的轻量级流程编排与日志可观测平台  
> **当前范围**：Jira / 手动输入 → 需求拆解 → 本地独立分支实现与验证 → Diff 审查与风险评估 → 门禁判定与人工介入（暂不含远程 PR，预留扩展点）

---

## 1. 背景与核心目标

### 1.1 核心诉求

1. **流程可记录**：完整记录每个需求从输入到拆解、实现、验证、审查、门禁判定及人工决策的全过程，每一步输入输出可追溯、可重试、可打回。
2. **日志可观测**：实时查看每个 Agent 节点的完整执行日志，历史日志持久化落盘，页面刷新或服务重启后仍可回看。
3. **Agent 可插拔**：不绑定某一家模型或 CLI 工具；拆解、编码、审查三个环节均通过统一适配层配置任意 CLI Agent（如 `codex`、`claude`、`agy`）或 HTTP API 模型（如 DeepSeek、Qwen、Gemini 等），运行前或单步重试时均可自由切换。
4. **本地隔离与可控合并**：每个任务在独立的 Git Worktree 与独立分支内完成编码与提交，不污染主工作区；v1 仅做到本地独立分支提交与 Diff 审查，按规则自动或人工决定是否合并到本地目标分支。
5. **平滑演进**：本机单进程即可零中间件启动，后续无需重写即可迁移至内网 Linux 服务器，并平滑接入 Bitbucket Server（`git.example.com`）PR/合并与团队通知。

### 1.2 v1 范围边界

| 能力域 | v1（当前设计） | v2（预留扩展） |
| --- | --- | --- |
| 需求入口 | Jira 只读拉取 + 手动描述 | Confluence / Webhook 自动触发 |
| Agent 执行 | CLI Adapter + OpenAI 兼容 API Adapter + Orca Adapter | 多 Worker 远程调度 / Orca 远端节点 |
| Git 操作 | 独立 Worktree、自动建分支、本地 commit、Diff 采集、本地 merge | 推送远程 + Bitbucket Server 自动建 PR / 评论 / 自动合并 |
| 质量门禁 | 硬门禁（构建/测试/改动规模/敏感路径）+ 软风险分 | 静态扫描（Sonar/Checkstyle）接入 |
| 通知渠道 | Web 状态高亮 + macOS 桌面通知（预留 SMTP/Webhook） | 邮件审批链接 + 企微/钉钉群通知 |
| 发布联动 | 无 | 合并后触发 Spug 测试环境发布 / Jira 状态流转 |

---

## 2. 系统总体架构

采用 **单体模块化架构（FastAPI + SQLite + 本地文件日志 + 单页 Web 看板）**，兼顾个人本机极简启动与未来服务器化部署。

```mermaid
flowchart TB
    subgraph UI["Web 看板 (单端口托管)"]
        U1["任务列表 / 新建任务"]
        U2["流水线时间轴 & 人工决策栏"]
        U3["实时日志终端 (SSE)"]
        U4["拆解清单 / Diff / 疑问点视图"]
        U5["Agent / 仓库 / 门禁配置"]
    end

    subgraph Core["FastAPI 核心服务"]
        API["REST API & SSE Router"]
        ORC["Workflow Orchestrator (状态机/调度器)"]
        GATE["Gate Engine (硬门禁 + 软评分)"]
        NOTIF["Notifier (macOS / SMTP / Webhook)"]
    end

    subgraph Adapters["可插拔适配层"]
        IN["Input Provider\n(Jira 只读 / Manual)"]
        AGT["Agent Adapter Registry\n(CLI: codex/claude/agy | HTTP: OpenAI-compat)"]
        GIT["Git Worktree Manager\n(worktree / branch / commit / diff / local merge)"]
        VER["Verifier Runner\n(Maven / npm / pytest 等自定义验证命令)"]
    end

    subgraph Storage["持久化层"]
        DB[("SQLite\n(runs / steps / artifacts / configs)")]
        LOGS["File Log Store\n(data/logs/<run_id>/*.log)"]
        WT["Isolated Worktrees\n(data/worktrees/<run_id>/)"]
    end

    UI <-->|HTTP / SSE| API
    API --> ORC
    ORC --> IN
    ORC --> AGT
    ORC --> GIT
    ORC --> VER
    ORC --> GATE
    GATE --> NOTIF
    ORC --> DB
    AGT --> LOGS
    VER --> LOGS
    GIT --> WT
    API --> DB
    API --> LOGS
```

### 2.1 技术栈选型

| 层级 | 选型 | 说明 |
| --- | --- | --- |
| 后端框架 | Python 3.9+ / FastAPI / Uvicorn | 与本机环境兼容，异步支持良好，天然适合 SSE 推流与子进程管理 |
| 数据库 | SQLite（SQLAlchemy / 原生 `sqlite3` + 迁移脚本） | 零依赖单文件，后续迁服务器可无缝切 MySQL/PostgreSQL |
| 日志存储 | 本地文件系统（按 Run/Step/Attempt 拆分） | 避免大日志撑爆数据库，支持按字节偏移量增量读取与 SSE 续传 |
| 前端看板 | React + TypeScript + Vite（构建静态产物由 FastAPI 同端口托管） | 开发体验好，部署时只需启动一个后端进程，不引入额外 Nginx/Node 进程 |
| 后台调度 | 进程内 `asyncio` Task + 并发度信号量（默认并发 2） | 单机足够轻量；重启时将未完成的 `RUNNING` 任务恢复为 `INTERRUPTED` 供人工续跑 |

---

## 3. 端到端流程与状态机

### 3.1 流水线阶段定义

每条流水线（`Run`）由 6 个标准阶段（`Step`）组成，支持**单步重试**、**切换 Agent 重跑**以及**审查打回后回到实现阶段增量迭代**。

| 序号 | Stage Key | 阶段名称 | 执行者 | 核心输出产物 |
| --- | --- | --- | --- | --- |
| 1 | `fetch_input` | 获取需求与准备工作区 | 系统内置 | `RequirementSpec` JSON + 独立 Git Worktree & 分支 |
| 2 | `decompose` | 需求拆解 | 拆解 Agent | `DecomposeResult` JSON（子任务、涉及文件、风险初判、验收点） |
| 3 | `implement` | 编码实现 | 实现 Agent | Worktree 内代码修改 + 本地 `git commit` + `ImplementSummary` |
| 4 | `verify_diff` | 构建验证与 Diff 采集 | 系统内置（Verifier + Git） | 验证命令退出码/摘要 + `git diff` + 变更统计 |
| 5 | `review` | 审查与测试提问 | 审查 Agent | `ReviewReport` JSON（疑问清单、缺陷分级、风险分 `0~100`） |
| 6 | `gate_eval` | 门禁评估与处置 | Gate Engine | `GateDecision`（自动通过 / 待人工介入）+ 通知触发 |

### 3.2 Run 级状态机

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RUNNING: 调度器领取任务

    RUNNING --> WAITING_DECOMPOSE_CONFIRM: 开启"拆解后确认"且拆解完成
    WAITING_DECOMPOSE_CONFIRM --> RUNNING: 人工确认/编辑拆解后继续
    WAITING_DECOMPOSE_CONFIRM --> CANCELLED: 人工中止

    RUNNING --> AUTO_PASSED: 门禁通过且 auto_merge=false
    RUNNING --> MERGED: 门禁通过且 auto_merge=true (本地合并成功)
    RUNNING --> WAITING_HUMAN: 硬门禁失败或风险分超阈值
    RUNNING --> FAILED: 节点执行异常且重试耗尽

    AUTO_PASSED --> MERGED: 人工确认合并到本地目标分支
    AUTO_PASSED --> RUNNING: 人工附意见打回实现

    WAITING_HUMAN --> MERGED: 人工审批通过并合并
    WAITING_HUMAN --> RUNNING: 人工附意见打回实现(进入下一轮迭代)
    WAITING_HUMAN --> REJECTED: 人工拒绝/关闭

    FAILED --> RUNNING: 人工单步重试或切换 Agent 重跑
    RUNNING --> CANCELLED: 人工中止

    MERGED --> [*]
    REJECTED --> [*]
    CANCELLED --> [*]
```

### 3.3 迭代（Attempt / Iteration）机制

当审查发现问题，人工点击「附意见打回重做」时：
- 不新建 Run，而是当前 Run 的 `iteration` 递增（如从 `1` 变为 `2`）。
- 保留同一个 Git Worktree 与 feature 分支，将本轮「审查疑问点 + 人工补充意见」作为上下文注入下一轮 `implement` Step，实现**增量修复**。
- 每一轮的 `implement → verify_diff → review → gate_eval` 都作为独立 Step 记录保留，看板可按轮次切换对比历史日志与风险分变化。

---

## 4. 核心模块详细设计

### 4.1 需求输入模块（Input Provider）

支持两种入口，最终标准化为统一的 `RequirementSpec` 结构传入下游：

```json
{
  "source_type": "jira",
  "source_key": "PROJ-1234",
  "title": "需求标题",
  "description": "完整需求正文（Markdown/纯文本）",
  "acceptance_criteria": ["验收点1", "验收点2"],
  "comments": ["关键讨论评论"],
  "metadata": {
    "issue_type": "故事",
    "priority": "High",
    "fix_versions": ["2026-Q4"],
    "assignee": "alice"
  }
}
```

- **Jira Provider（只读）**：
  - 目标系统：内网 `http://jira.example.com`（Jira Server 8.13.16）。
  - 复用方式：优先支持调用现有本地只读查询脚本或内置轻量 REST Client；凭证优先通过 `rbw`（Bitwarden CLI）读取，不要求在仓库中明文存放密码。
  - **代理绕过**：请求 `jira.example.com` 时强制在子进程/HTTP 客户端级别绕过本地代理（等效于追加 `NO_PROXY=jira.example.com`），避免 `RemoteDisconnected`。
  - **只读原则**：v1 严格只执行 `GET` 拉取，不发起任何 Jira 状态流转或评论写操作。
- **Manual Provider**：
  - 用户在 Web 表单直接填写标题、需求描述与可选补充说明，立即生成 `RequirementSpec`。

### 4.2 可插拔 Agent 适配层（Agent Adapter）

为实现「接入的具体 Agent 不一定，可随时替换」，定义统一抽象接口：

```python
class BaseAgentAdapter(ABC):
    async def run(
        self,
        *,
        prompt: str,
        workspace_dir: Path,
        output_schema: Optional[dict],
        log_sink: LogSink,
        timeout_sec: int,
        cancel_event: asyncio.Event,
    ) -> AgentRunResult:
        """执行一次 Agent 调用，实时写入 log_sink，返回结构化结果与元数据。"""
```

#### 三类内置实现

1. **CLIAdapter（命令模板驱动，覆盖所有本地 CLI Agent）**
   - 通过配置模板驱动，无需为每个新 CLI 改核心代码，例如：
     - `codex`：`codex exec --cd {workspace} ...`
     - `claude`：`claude -p --output-format stream-json ...`
     - `agy` / 自定义脚本：通过配置 `command_template`、`stdin_mode`、`env`、`extra_args` 适配。
   - **日志采集**：以独立进程组启动子进程，异步合并采集 `stdout`/`stderr`，每行附带时间戳和流类型（`stdout`/`stderr`）实时写入日志文件并广播到 SSE 订阅者。
   - **取消与超时**：收到取消信号或超时后，向整个进程组发送 `SIGTERM`（宽限后 `SIGKILL`），防止僵尸子进程残留。

2. **OpenAICompatibleAdapter（HTTP API 驱动）**
   - 兼容所有 OpenAI Chat Completions 接口（DeepSeek、Qwen、Gemini 网关、公司内网模型服务等）。
   - 支持流式输出（`stream=true`），将思考过程/生成文本实时写入 `log_sink`，实现与 CLI 一致的实时看日志体验。
   - 适合用于**纯分析型节点**（`decompose` 拆解、`review` 审查打分），不直接操作文件系统。

3. **OrcaAdapter（orca CLI 受监督 Worker 驱动）**
   - 通过 `orca orchestration worker-start` 在当前 Orca 工作树或已配对远端环境启动受监督 Worker，`config.agent` 指定 `claude` / `codex` / `antigravity` / `opencode2` 等 Orca agent。
   - 未显式配置 `config.worktree` 时，先执行 `orca worktree ps --environment <env> --json`，按 `workspace_dir.resolve()` 的最长祖先目录匹配工作树，优先使用 `address.worktree`，否则回退为 `path:<entry.path>`。
   - 将严格限定工作目录的 preamble 与完整提示词写入 `<workspace>/.ai-dev-flow/orca_spec.md`，并保留 `ORCA_AGENT_SESSION_ID`、`ORCA_TERMINAL_HANDLE` 等 Orca 调用者身份环境变量，由 orca CLI 自动识别当前终端/结构化会话；`config.caller_handle` 非空时显式传 `--from <caller_handle>` 覆盖。
   - 通过 `worker-read` 游标增量读取 transcript，将 assistant 文本实时写入 `stdout`、思考内容写入 `stderr`（`[thinking]`）、工具调用写入 `system`，并使用 `worker-show` 判断等待人工交互与收敛状态；取消或超时时 best-effort 执行 `worker-stop`。
   - 结构化结果同样由 Schema Guard 从 `.ai-dev-flow/step_output.json` 或输出文本提取。

#### 结构化输出保障（Schema Guard）

- 对于 `decompose` 和 `review` 两个需要机器消费结果的节点：
  1. 在 Prompt 中明确要求输出符合 JSON Schema 的结果块（或写入约定临时结果文件 `.ai-dev-flow/step_output.json`）。
  2. 执行结束后由后端进行 JSON 提取 + Pydantic/JSON Schema 校验。
  3. 若 Agent 输出格式不规范，自动触发最多 1 次“格式修正重试”（把原始输出与校验报错发给 Agent 或轻量 API 修正为合法 JSON），避免整条流水线因格式问题白跑。

### 4.3 Git Worktree 隔离与本地提交（Git Manager）

v1 聚焦本地仓库与独立分支，不涉及远端 push 和 PR 创建：

1. **工作区隔离**：
   - 每个 Run 基于目标仓库的 `base_branch`（如 `dev`、`test` 或当前分支）创建独立 Worktree：
     - 路径：`<ai-dev-flow>/data/worktrees/<run_id>/`
     - 分支名：`ai/<source_key_or_run_id>`（例如 `ai/PROJ-1234-r01`）
   - 彻底隔离主仓库目录，用户在主仓库的日常开发不受影响，多条 Run 也可并行执行。
2. **分支提交规范**：
   - 编码 Agent 完成后，若工作区存在未提交改动，由系统检查 `git status` 并按规范生成本地 commit（`feat(<source_key>): <title>`，附带 `Run-ID` 与迭代轮次）；若 Agent 已自行 commit，则保留并记录 commit hash 列表。
3. **Diff 与变更统计采集**：
   - 基于 `git merge-base <base_branch> HEAD` 计算完整 `git diff`、`git diff --numstat`（新增/删除行数、文件列表），确保审查 Agent 和前端 Diff 视图看到的是相对基准分支的完整增量。
4. **本地合并（Local Merge）**：
   - 仅在「自动通过且开启 `auto_merge`」或「人工点击批准合并」时执行：
     - 校验目标分支无未提交脏文件冲突；
     - 在目标分支执行 `--no-ff`（或配置 `squash`）本地合并；
     - 若发生合并冲突，不强行覆盖，立即中止合并并将状态转为 `WAITING_HUMAN`，附上冲突文件清单通知人工处理。
5. **Worktree 清理策略**：
   - 合并/拒绝/取消后默认保留可配置天数（如 7 天）方便复查，看板提供「一键清理 Worktree」按钮。

### 4.4 验证执行器（Verifier Runner）

按目标仓库配置构建与测试命令（兼容多 JDK / 多 Maven 版本场景）：

- 仓库配置项示例：
  - `verify_commands`: 例如 `["./scripts/build-check.sh"]` 或 `["mvn test-compile -DskipTests=false"]`
  - `env`: 可针对具体仓库指定 `JAVA_HOME`、`MAVEN_HOME` 等环境变量
  - `timeout_sec`: 单命令超时时间（默认 600s）
- 验证命令的完整输出同样实时落入 `verify_diff` 节点的日志文件，退出码与失败摘要直接喂给下游的 `review` Agent 和 `gate_eval` 硬门禁。

### 4.5 审查报告与门禁规则引擎（Gate Engine）

#### 审查 Agent 统一输出结构（`ReviewReport`）

```json
{
  "summary": "整体变更评价",
  "risk_score": 18,
  "requirement_coverage": "complete",
  "questions": [
    {
      "id": "Q1",
      "severity": "medium",
      "category": "logic",
      "file": "src/main/java/.../OrderService.java",
      "line": 142,
      "title": "空指针边界条件未明确",
      "detail": "当 channelCode 为空时...",
      "suggestion": "建议补充空值校验或确认上游保证非空"
    }
  ],
  "test_gaps": ["缺少异常重试分支单测"],
  "recommendation": "approve_or_human"
}
```

#### 双层门禁判定（硬门禁 + 软指标）

只要命中任意一条 **硬门禁**，无论审查 Agent 给多少分，一律判为 `WAITING_HUMAN`：

| 门禁类型 | 规则项 | 默认阈值/配置 | 命中效果 |
| --- | --- | --- | --- |
| 硬门禁 | 验证命令失败 | `verify_exit_code != 0` | 强制转人工 |
| 硬门禁 | 无任何代码改动 | `changed_files == 0` | 强制转人工 |
| 硬门禁 | 变更规模超限 | `changed_files > 15` 或 `changed_lines > 500` | 强制转人工 |
| 硬门禁 | 敏感路径命中 | 仓库正则清单（如 `*DataSource*`、`*.sql`、`*jdbc*`、`*LogContext*`、`pom.xml` 等） | 强制转人工 |
| 硬门禁 | 阻塞级疑问 | 存在 `severity == "blocker"` 或 `"high"` 的疑问点 | 强制转人工 |
| 软指标 | 综合风险分 | `risk_score > 25`（可在配置页或单次任务调整） | 转人工 |
| 软指标 | 疑问总数 | `len(questions) > 3` | 转人工 |

> **安全默认策略**：全局默认 `auto_merge_enabled = false`。满足全部门禁时，任务先进入 `AUTO_PASSED`（绿灯就绪状态），等实际跑过 5~10 个需求确认打分与门禁足够稳妥后，再按仓库开启本地自动合并。

### 4.6 流程记录与实时日志架构

- **日志文件组织**：
  ```text
  data/logs/
    └── run_20261229_001/
          ├── 01_fetch_input_a1.log
          ├── 02_decompose_a1.log
          ├── 03_implement_i1_a1.log
          ├── 04_verify_diff_i1_a1.log
          ├── 05_review_i1_a1.log
          └── 06_gate_eval_i1_a1.log
  ```
- **日志行格式（JSONL）**：
  每行一条 JSON：`{"seq": 42, "ts": "2026-12-29T23:55:01.123+08:00", "stream": "stdout", "level": "info", "text": "..."}`。
- **实时推流与断线续传**：
  - 写入日志时同步追加到文件并推送给内存中的 `asyncio.Queue` 订阅者。
  - 前端通过 SSE 携带 `from_seq` 订阅：后端先读取文件中 `seq > from_seq` 的历史行，再无缝切换到实时队列推流；Step 结束时推送 `done` 事件。
  - 这样即使刷新浏览器或切页回来，日志也不会丢行或重复。

### 4.7 通知模块（Notifier）

采用插件式 `BaseNotifier`，触发时机包括：`WAITING_DECOMPOSE_CONFIRM`、`WAITING_HUMAN`、`AUTO_PASSED`、`MERGED`、`FAILED`。

- **v1 默认启用**：
  - **Web 看板状态提示**（浏览器标签页角标 + 列表置顶高亮）。
  - **macOS 本地桌面通知**（通过 `osascript display notification`，附带任务编号、触发原因和风险分）。
- **v1 预留配置（填参数即用）**：
  - **SMTP 邮件通知**：支持发送 HTML 摘要（含疑问点列表、命中门禁项与看板直达链接）。
  - **Webhook 通知**：通用 JSON POST，方便后续接企微/钉钉机器人。

---

## 5. 核心数据模型（SQLite）

```sql
-- 1. 流水线主表
CREATE TABLE runs (
    id              TEXT PRIMARY KEY,          -- 如 run_20261229_001
    source_type     TEXT NOT NULL,             -- jira | manual
    source_key      TEXT,                      -- 如 PROJ-1234
    title           TEXT NOT NULL,
    repo_id         TEXT NOT NULL,
    base_branch     TEXT NOT NULL,
    feature_branch  TEXT,
    worktree_path   TEXT,
    status          TEXT NOT NULL,             -- QUEUED | RUNNING | WAITING_DECOMPOSE_CONFIRM | WAITING_HUMAN | AUTO_PASSED | MERGED | REJECTED | FAILED | CANCELLED
    current_stage   TEXT,
    iteration       INTEGER NOT NULL DEFAULT 1,
    risk_score      INTEGER,
    auto_merge      INTEGER NOT NULL DEFAULT 0,
    pause_after_decompose INTEGER NOT NULL DEFAULT 0,
    stage_agents_json TEXT NOT NULL,           -- {"decompose": "profile_a", "implement": "profile_b", "review": "profile_c"}
    input_spec_json TEXT,
    error_message   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    finished_at     TEXT
);

-- 2. 节点执行记录表（每轮每次重试一条记录）
CREATE TABLE run_steps (
    id              TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL REFERENCES runs(id),
    stage           TEXT NOT NULL,             -- fetch_input | decompose | implement | verify_diff | review | gate_eval
    iteration       INTEGER NOT NULL DEFAULT 1,
    attempt         INTEGER NOT NULL DEFAULT 1,
    agent_profile_id TEXT,
    status          TEXT NOT NULL,             -- PENDING | RUNNING | SUCCEEDED | FAILED | CANCELLED | SKIPPED
    log_path        TEXT,
    output_json     TEXT,                      -- 阶段结构化产物
    metrics_json    TEXT,                      -- {"duration_ms": ..., "exit_code": ..., "tokens": ...}
    error_message   TEXT,
    started_at      TEXT,
    finished_at     TEXT
);

-- 3. 人工介入动作记录表
CREATE TABLE human_actions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL REFERENCES runs(id),
    iteration       INTEGER NOT NULL,
    action          TEXT NOT NULL,             -- approve_decompose | approve_merge | request_changes | reject
    comment         TEXT,
    payload_json    TEXT,                      -- 如修改后的拆解内容或指定重跑的 Agent
    created_at      TEXT NOT NULL
);

-- 4. Agent 配置表
CREATE TABLE agent_profiles (
    id              TEXT PRIMARY KEY,          -- 如 codex-default / claude-code / deepseek-api
    name            TEXT NOT NULL,
    adapter_type    TEXT NOT NULL,             -- cli | openai_api | orca
    supported_stages_json TEXT NOT NULL,       -- ["decompose", "implement", "review"]
    config_json     TEXT NOT NULL,             -- 命令模板 / base_url / model / api_key_env / timeout 等
    enabled         INTEGER NOT NULL DEFAULT 1,
    updated_at      TEXT NOT NULL
);

-- 5. 仓库配置表
CREATE TABLE repos (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    local_path      TEXT NOT NULL,
    default_base_branch TEXT NOT NULL,
    verify_commands_json TEXT NOT NULL,        -- 验证命令数组
    sensitive_paths_json TEXT NOT NULL,        -- 敏感路径正则数组
    env_json        TEXT NOT NULL,             -- 仓库级环境变量（如 JAVA_HOME）
    updated_at      TEXT NOT NULL
);

-- 6. 全局设置表（门禁阈值、通知配置、Jira 读取配置）
CREATE TABLE settings (
    key             TEXT PRIMARY KEY,
    value_json      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
```

---

## 6. Web 看板界面规划

聚焦「看流程 + 看日志 + 做决策」，精简为 4 个视图：

1. **任务列表页（`/`）**
   - 顶部状态统计卡片（运行中 / 待我介入 / 自动通过 / 已合并 / 失败）。
   - 列表字段：Run ID、来源（Jira 单号/手动）、标题、仓库与分支、当前节点、迭代轮次、风险分徽章、Agent 组合、耗时、操作。
   - 支持按状态、仓库、关键字筛选。
2. **新建任务抽屉/页面**
   - 入口切换：**Jira 单号**（输入后点「拉取预览」自动回填标题与正文） / **手动描述**。
   - 选择目标仓库、基准分支，按环节选择本次使用的 Agent Profile（带默认组合）。
   - 开关项：`拆解后暂停确认`、`门禁通过后自动本地合并`。
3. **任务详情页（`/runs/:run_id`）—— 核心页面**
   - **顶部横向流水线进度条**：展示 6 个节点的状态、耗时、Agent 名称；支持切换历史轮次（`Iteration 1 / 2 ...`）；失败或已完成节点支持「单步重试 / 换 Agent 重跑」。
   - **主体标签页**：
     - `实时日志`：按节点切换，黑底等宽终端视图，支持自动滚底、关键字高亮过滤、只看 stderr、下载原始日志。
     - `需求与拆解`：原始 PRD / Jira 内容 + 结构化拆解子任务与验收清单（暂停确认时可编辑后放行）。
     - `代码 Diff & 验证`：文件变更树 + 统一 Diff 展示 + 构建/测试验证结果。
     - `审查与门禁`：风险分仪表盘、硬门禁逐项通过/命中明细、审查疑问点卡片列表（按严重度排序，标明文件与行号）。
   - **底部/右上角人工操作栏**（待人工介入或自动通过时激活）：
     - `批准并本地合并` / `附意见打回继续改`（可顺手切换实现 Agent）/ `拒绝关闭`。
4. **系统配置页（`/settings`）**
   - Agent Profiles 增删改与一键连通性测试。
   - 仓库注册（本地路径、验证命令、敏感路径规则、JDK/Maven 环境变量）。
   - 门禁阈值与通知渠道设置（桌面通知 / SMTP / Webhook）。

---

## 7. 项目目录结构规划

目标位置：`/path/to/ai-dev-flow`

```text
ai-dev-flow/
├── docs/
│   ├── architecture.md          # 本文档：架构与详细设计
│   └── api-contract.md          # REST & SSE 接口契约文档
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI 入口 & 静态前端托管
│   │   ├── config.py            # 基础路径与环境配置
│   │   ├── db/
│   │   │   ├── database.py      # SQLite 连接与初始化迁移
│   │   │   └── models.py        # Pydantic / 数据实体模型
│   │   ├── engine/
│   │   │   ├── orchestrator.py  # 流水线状态机与任务调度
│   │   │   ├── gate.py          # 硬门禁 + 软评分引擎
│   │   │   └── log_store.py     # 文件日志落盘 & SSE 广播器
│   │   ├── adapters/
│   │   │   ├── agents/          # BaseAgentAdapter / CLIAdapter / OpenAIAdapter / OrcaAdapter
│   │   │   ├── inputs/          # JiraProvider / ManualProvider
│   │   │   ├── git_manager.py   # Git Worktree / Commit / Diff / Local Merge
│   │   │   ├── verifier.py      # 构建与测试命令执行器
│   │   │   └── notifiers/       # MacOS / SMTP / Webhook
│   │   ├── prompts/             # decompose / implement / review 提示词模板
│   │   └── api/                 # REST & SSE 路由模块
│   └── requirements.txt
├── frontend/                    # React + Vite + TypeScript 看板源码
├── data/                        # 运行期数据（加入 .gitignore）
│   ├── app.db
│   ├── logs/
│   └── worktrees/
├── config.example.yaml          # 默认 Agent / 门禁示例配置
└── scripts/
    └── dev.sh                   # 一键启动脚本
```

---

## 8. 后续扩展点（v2 预留设计）

1. **接入远程 PR（Bitbucket Server `git.example.com`）**：
   - 在 `git_manager.py` 同级新增 `VcsRemoteAdapter` 接口；`implement` 之后增加可选 `create_pr` Step，`gate_eval` 通过后由「本地 merge」切换为「调 Bitbucket REST API Merge」，审查疑问点同步回写为 PR 评论。
2. **迁至内网服务器给团队使用**：
   - SQLite 替换为 MySQL/PostgreSQL（仅改连接层）；
   - 桌面通知切换为 SMTP 邮件 / 企微 Webhook；
   - 增加轻量登录认证（如接入公司 LDAP / Token）。
3. **联动测试发布与 Jira**：
   - 在 `MERGED` 后新增可选 Hook 阶段，对接 `发布平台（如 Spug / Jenkins）` 自动部署测试环境，或对允许项目回写 Jira 评论。
