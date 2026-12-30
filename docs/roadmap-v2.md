# ai-dev-flow 后续演进规划（v2 Roadmap）

> **当前基线**：v1 已完成本地完整闭环（Jira 只读/我的故事拉取 + 手动输入 → 6 阶段流水线 → CLI / OpenAI API / Orca 三类可插拔执行器 → 本地独立 Worktree / 分支提交 / Diff 审查 / 双层门禁 / 本地安全合并 → 单端口 Web 看板与 SSE 实时日志）。  
> **本文目标**：规划 v1 试跑稳定后的分阶段演进路线、关键扩展接口与风险护栏，方便按实际需求逐步落地，避免一次性过度建设。

---

## 1. 演进总览与优先级

| 阶段 | 主题 | 核心价值 | 依赖前置 | 建议优先级 |
| --- | --- | --- | --- | --- |
| **Phase 2.1** | 实跑调优与工程体验增强 | 补齐 CLI Agent 实时过程日志、逐步手动推进控制、提升拆解/审查准确率 | v1 跑过 3~5 个真实需求 | P0（最高） |
| **Phase 2.2** | 远程 PR 与自动合并（Bitbucket Server） | 从“本地分支合并”升级为完整的内网 PR 协同与门禁合入 | Bitbucket HTTP Access Token + 目标集成分支策略 | P1 |
| **Phase 2.3** | Orca 深度联动与插件化 | 看板与 Orca 桌面/移动端双向无缝衔接 | `OrcaAdapter` 真机实跑稳定 | P1 |
| **Phase 2.4** | 下游发布/Jira 闭环与团队化部署 | 合并后自动部署测试环境、多成员共用与邮件审批 | 内网 Linux 部署机、SMTP/企微凭证 | P2 |

---

## 2. Phase 2.1：实跑调优与工程体验增强

基于真实业务仓库（如 `demo-service`、`order-service`、`web-portal` 等）试跑后，优先打磨“准度”和“顺手度”：

### 2.1 CLI Agent 实时过程日志与流式事件解析
- **现状痛点**：
  - `agy -p` / `claude -p` 默认 `--output-format text` 在读文件、搜索、执行命令等过程中完全静默，只有执行结束才会一次性吐出最终文本，`codex exec` 默认也未输出结构化事件流，导致看板“实时日志”在运行期间长时间无进展；
  - `CLIAdapter` 启动日志直接打印 `args[:6]`，当 `{prompt}` 作为命令行参数传入时，整段长 Prompt 会刷满终端；
  - `asyncio.create_subprocess_exec` 默认 64KB `StreamReader` 行上限无法承接包含大段文件/命令输出的单个 JSON 事件行，直接开启流式 JSON 存在 `LimitOverrunError` 风险，且原始 NDJSON 会干扰 `schema_guard` 从 `output_text` 兜底提取结构化结果。
- **改造方案**：
  - **CLI 命令模板开启原生事件流**：
    - `agy-cli`：增加 `--output-format stream-json`（实时输出 `init`、`step_update[tool/agent_response]`、`result`）
    - `claude-cli`：增加 `--output-format stream-json --verbose`（可选 `--include-partial-messages`，实时输出 `assistant`、`user`、`result`）
    - `codex-cli`：增加 `--json`（实时输出 JSONL 事件流）
  - **`CLIAdapter`（`backend/app/adapters/agents/cli.py`）新增流式解析器**：
    - 配置新增 `stream_format`（支持 `auto` / `raw` / `agy-stream-json` / `claude-stream-json` / `codex-jsonl`，默认 `auto` 自动识别）；
    - 调大子进程管道 `limit`（如 `16 * 1024 * 1024`）或改为安全分块读行，避免工具大输出导致断流崩溃；
    - 实时将事件归一化写入 `log_sink`（与 `OrcaAdapter` 保持一致的可读格式）：
      - 工具调用开始/完成 → `system` 流（`[tool] <name> <摘要>`、`[tool done] <name> (0.5s)`）
      - 思考内容/工具错误 → `stderr` 流（`[thinking] ...`、`[tool error] ...`）
      - `text_delta` 流式文本 → 按换行聚合成行写入 `stdout` 流，避免逐 token 刷行
    - 从 `result` 终态事件（或聚合后的最终文本）提取纯净的 `AgentRunResult.output_text` 供 `schema_guard` 校验，并将事件中的 `usage.total_tokens` 回填到 `AgentRunResult.tokens` 补齐 CLI 耗时与 Token 指标。
  - **启动命令日志精简**：打印启动日志时将 `{prompt}` 替换为 `<prompt: N chars>`，避免需求全文占满日志窗口。
  - **配置同步**：同步更新 `backend/app/db/database.py` 默认种子、`config.example.yaml` 与配置页预设，同时兼容已有 SQLite `agent_profiles`（未显式开启流式参数时仍走 `raw` 透传）。

### 2.2 逐步手动推进模式（Step-by-Step）
- **现状痛点**：
  - 当前新建任务后，`01 获取需求` 结束会立刻无确认地连续启动 `02 需求拆解`、`03 编码实现`、`04 构建验证`、`05 审查打分`，仅能通过 `pause_after_decompose` 在拆解后停一次；
  - 无法在核对完需求/Worktree、看完拆解或看完代码 Diff 后再决定是否执行下一步，容易在需求理解偏差或配置有误时白耗 Token 或误改代码。
- **执行模式与断点策略**：
  - 在 Run 级别引入 `execution_mode`（`settings` 新增全局默认 `workflow.default_execution_mode`，新建任务可覆盖，兼容旧字段 `pause_after_decompose`）：
    - `step_by_step`（逐步手动推进，建议默认）：**创建任务后自动先跑完 `01 获取需求`（拉取 Jira + 创建 Worktree），随后停在 `02 需求拆解` 之前**；此后每完成一个阶段（`decompose` / `implement` / `verify_diff` / `review`）均自动暂停，等待人工确认后点击开始下一步，直至 `06 门禁判定` 进入原有终态；
    - `pause_after_decompose`（仅拆解后暂停）：兼容 v1，仅在 `decompose` 完成后暂停；
    - `auto`（全程自动）：从 `01` 连续执行至 `06`。
  - 在 `step_by_step` 模式下，单步重跑（`retry_step`）与打回重做进入下一轮（`request_changes`）完成后同样会在本步结束处暂停，避免自动连跑后续节点。
- **状态机与后端设计**：
  - `RUN_STATUSES` 新增 `WAITING_NEXT_STEP`（`current_stage` 记录刚完成的阶段，API 序列化层返回计算字段 `next_stage`）；`02 需求拆解` 完成后继续复用 `WAITING_DECOMPOSE_CONFIRM`，保留在线编辑拆解 JSON 能力。
  - `orchestrator._run_pipeline` 在每阶段结束后触发暂停时直接更新状态、发桌面/Web 通知并 `return`，释放并发信号量；`recover_interrupted()` 不回收 `WAITING_NEXT_STEP`，重启后断点不丢失。
  - `runs` 表新增 `execution_mode TEXT NOT NULL DEFAULT 'auto'`（启动时 `ALTER TABLE` 自动兼容旧库）。
  - 复用 `POST /api/v1/runs/{run_id}/actions`，新增 `proceed_next` 动作（同时允许 `reject` 在 `WAITING_NEXT_STEP` 下直接关闭），支持携带可选参数：
    - `override_agent`：启动下一步前临时切换该阶段 Agent；
    - `extra_instruction`：向即将启动的下一步注入临时补充指令；
    - `run_remaining_auto: bool`：中途放心后可一键切回 `auto` 跑完剩余阶段。
- **前端交互**：
  - 新建任务抽屉（`NewRunDrawer`）将原「拆解后暂停确认」开关升级为三选一执行模式。
  - 任务详情页在流水线进度下方新增「下一步推进栏」（对标 `HumanDecisionBar`）：展示刚完成阶段与待启动下一阶段、内联 Agent 切换与可选补充指令框，并提供「开始下一步」「后续自动跑完」「拒绝关闭」三个操作按钮。
  - 流水线卡片（`StageTimeline`）对待启动节点高亮提示并提供快捷「开始此步」按钮；`StatusBadge` 与任务列表筛选补充 `WAITING_NEXT_STEP`（等待下一步）。

### 2.3 Prompt 模板可配置化（仓库级 / 全局级）
- **现状**：`decompose` / `implement` / `review` 提示词固化在 `backend/app/prompts/templates.py`。
- **演进**：
  - 支持在仓库配置中补充 `repo_guidelines`（如“本项目遵循 AGENTS.md”、“多库数据源路由核对清单”、“异步任务日志隔离核对项”），自动注入拆解与审查 Prompt。
  - 审查 Agent 可按仓库挂载自定义 Checklist，针对高危规则（数据源路由、DDL、ThreadLocal/MDC 日志上下文）强制输出显式核对项。

### 2.4 审查质量与门禁校准
- **评分趋势统计页**：统计历史 Run 的 `risk_score` 分布、人工打回率、自动通过后人工返工率，用来校准 `risk_score_threshold`（当前默认 25）。
- **验证命令模板库**：针对本地多 JDK / 多 Maven 版本项目，在仓库配置页提供常用验证模板一键填充（如 `JDK8 + Maven 3.6 test-compile`、`Node/Vite build`）。
- **结构化日志增强**：支持按日志级别/关键字高亮跳转、导出整条 Run 的归档报告（Markdown 汇总：需求 + 拆解 + Diff 统计 + 审查疑问 + 门禁结论）。

### 2.5 多仓库联动任务（跨仓需求）
- 部分业务需求会同时改动多个关联仓库（如 `common-lib` + `order-service`）。
- 预留 `RunGroup`（父任务组）概念：由一条 Jira 故事拆出多个子 Run，分别指向不同仓库，看板上聚合展示整体进度。

---

## 3. Phase 2.2：对接内网 Git（Bitbucket Server）远程 PR 与自动合并

当前团队内网仓库（`git.example.com`，URL 形如 `/git/scm/<projectKey>/<repoSlug>.git`）为 **Bitbucket Server / Data Center**，具备完整 REST API（`/rest/api/1.0/projects/{projectKey}/repos/{repoSlug}/pull-requests`）。

### 3.1 架构扩展点
在 `backend/app/adapters/` 下新增 `vcs/` 抽象层，不破坏 v1 本地模式：

```python
class BaseVcsRemoteAdapter(ABC):
    async def push_branch(self, workdir: Path, branch: str) -> None: ...
    async def create_pull_request(self, req: CreatePrRequest) -> PrInfo: ...
    async def post_review_comments(self, pr_id: str, report: ReviewReport) -> None: ...
    async def merge_pull_request(self, pr_id: str, version: int, strategy: str) -> MergeResult: ...
```

- **实现类**：`BitbucketServerAdapter`（内置 `NO_PROXY` 绕过与 HTTP Access Token 认证，凭证仅通过环境变量或 `rbw` 读取）。
- **仓库配置扩展**：
  - `remote_mode`: `"local_only"`（默认，兼容 v1）| `"pr_dry_run"`（推分支/预览 PR 不合并）| `"pr_full"`（建 PR + 回写评论 + 按门禁自动/人工合并）
  - `auto_merge_target_branches`: 白名单数组（如 `["dev", "test", "feature/*"]`），**禁止对 `master` / `main` / `release/*` 开启自动合并**。

### 3.2 流水线阶段演进
```text
fetch_input → decompose → implement → verify_diff → [create_pr (可选)] → review → gate_eval
```

- `create_pr`：将特性分支推送到远端并创建 PR（标题带 Jira 单号，正文附拆解摘要与验证结果）；已有 PR（迭代打回重做第 2 轮）时直接增量 push 更新同一 PR，不重复建单。
- `review`：审查完成后，可选将 `questions` 自动同步为 PR 评论（含文件路径与行号锚点）。
- `gate_eval`：
  - 全部门禁通过且 `auto_merge=true` 且目标分支在 `auto_merge_target_branches` 白名单内 → 调 Bitbucket Merge API 自动合并。
  - 否则进入 `WAITING_HUMAN`，发邮件/桌面通知，人工在看板或 Bitbucket 页面审查后点击合并。

---

## 4. Phase 2.3：Orca 深度联动与插件化

v1 已通过 `OrcaAdapter`（`adapter_type = "orca"`）接入 Orca 编排执行，后续可进一步增强交互体验：

1. **详情页一键在 Orca 打开**：
   - 后端提供 `POST /api/v1/runs/{run_id}/open-in-orca`：调用 `orca` CLI 打开该 Run 的 Worktree 目录或以 Diff 模式打开变更文件（`orca file open-changed --mode diff`），人工需要接管改代码时一步直达。
2. **Orca 实时会话跳转与中继**：
   - 在 `run_steps.metrics` 中持久化 `orca_dispatch_id` / `orca_run_id`，看板上展示 Orca 会话标识；当 `worker-show` 检测到 `waitingOnHuman` 时，看板支持直接向该 Orca worker 回复指令（`orca orchestration send`）或一键跳转到 Orca 对话。
3. **Orca 侧边栏插件（`orca plugin`）**：
   - 将现有 `frontend` 封装为轻量 Orca Panel 插件，直接在 Orca 客户端内查看流水线列表、日志终端和待我介入的红点，减少窗口切换。

---

## 5. Phase 2.4：研发下游闭环与团队化部署

### 5.1 下游自动化钩子（Post-Merge Hooks）
在 Run 进入 `MERGED` 终态后，支持按仓库配置可选后置动作（均默认关闭，显式开启）：
- **Spug 测试环境发布**：对接内部发布平台（如 Spug / Jenkins），在集成分支合并后自动触发对应测试环境应用发布并轮询部署结果写入 Run 日志。
- **Jira 评论/状态联动**：严格遵守项目白名单守卫（默认仅允许配置的项目白名单，其他项目严禁写操作），在合并/验收后自动追加开发摘要评论（含分支/Commit/风险分）。

### 5.2 从本机单人升级为内网团队平台
当需要迁移到内网 Linux 服务器供多人共用时，只需替换以下 4 个可插拔组件，核心业务与前端零重写：

| 组件 | 本机 v1 | 团队服务器 v2 |
| --- | --- | --- |
| 数据库 | SQLite（`data/app.db`） | MySQL / PostgreSQL（替换连接层） |
| 通知 | macOS 桌面通知 + Web 高亮 | SMTP 内网邮件（含看板直达链接与疑问摘要）+ 企微/钉钉 Webhook |
| 凭证与鉴权 | 本机 `rbw` / 环境变量，无登录 | 服务端独立服务账号 Token + 轻量登录/LDAP 鉴权 + 操作审计人记录 |
| 执行调度 | 进程内 `asyncio` 信号量 | 独立 Worker 进程池 / 多机 Runner（或通过 Orca `--on <server>` 跨机派发） |

---

## 6. 建议的推进节奏

1. **先用 v1 跑通 1 周真实需求**：收集 5~10 条真实 Run 的拆解质量、风险分分布与耗时数据。
2. **根据痛点选下一块**：
   - 若经常要手动推分支提 PR → 优先做 **Phase 2.2（Bitbucket Server PR）**；
   - 若 CLI Agent 执行期间看不到过程日志、希望每步手动确认推进或审查漏掉团队特定坑 → 优先做 **Phase 2.1（CLI 流式事件日志、逐步手动推进 & 仓库级 Prompt/Checklist）**；
   - 若习惯在 Orca 里随时看进度和接管 → 优先做 **Phase 2.3（Orca 一键打开 & 会话交互）**。
