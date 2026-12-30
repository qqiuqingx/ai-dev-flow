# ai-dev-flow 日常使用与排障手册

本手册面向日常使用 `ai-dev-flow` 跑真实需求的场景，覆盖启动方式、Agent 与仓库配置、完整操作流程及常见故障速查。

---

## 1. 启动与重启

### 1.1 常用启动命令

```bash
cd /path/to/ai-dev-flow

# 方式一：标准单端口启动（会自动构建前端，默认 http://127.0.0.1:8000）
./scripts/dev.sh

# 方式二：跳过前端构建秒启（前端代码未改时推荐）
AI_DEV_FLOW_SKIP_FRONTEND_BUILD=1 ./scripts/dev.sh

# 方式三：指定自定义端口
AI_DEV_FLOW_PORT=18765 AI_DEV_FLOW_SKIP_FRONTEND_BUILD=1 ./scripts/dev.sh

# 方式四：前后端热更新开发模式（后端 8000 + Vite 前端 5173）
./scripts/dev.sh dev
```

### 1.2 常用环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AI_DEV_FLOW_HOST` | `127.0.0.1` | 监听地址（迁内网服务器时可设为 `0.0.0.0`） |
| `AI_DEV_FLOW_PORT` | `8000` | 监听端口 |
| `AI_DEV_FLOW_DATA_DIR` | `<repo>/data` | SQLite、日志、Worktree 存储根目录 |
| `AI_DEV_FLOW_MAX_CONCURRENCY` | `2` | 同时运行的流水线最大并发数 |
| `DEEPSEEK_API_KEY` | 无 | 使用 `deepseek-api` 时的环境变量密钥 |
| `JIRA_USER` / `JIRA_PASS` | 无 | `rbw` 不可用时的 Jira 临时回退凭证 |

---

## 2. 首次使用配置清单

打开 `http://127.0.0.1:8000`，进入右上角 **系统配置**：

### 2.1 Jira 凭证准备（使用「我的任务 / 归属我的故事」前必做）
本机 Jira 读取默认通过 `rbw`（Bitwarden 本地 agent）取凭证，不落明文密码。每次重启电脑或 vault 锁定后，在终端执行一次：

```bash
rbw unlock
```

然后在网页 **系统配置 → 门禁与通知 → Jira 配置** 核对：
- `base_url`: `http://jira.example.com`
- `no_proxy_hosts`: `["jira.example.com"]`（用于绕过本机 HTTP 代理）
- `credential_source`: `rbw`，`rbw_entry`: `jira-login`
- `me`（可选）：留空会自动调 `/rest/api/2/myself` 识别当前账号，也可手动填你的 Jira 用户名。

### 2.2 Agent 执行器选型与搭配建议

系统支持三类可插拔执行器，在 **系统配置 → Agent 配置** 中都可以点 **测试连通性** 验证：

| 类型 | 预置 Profile | 适用阶段 | 特点与建议 |
| --- | --- | --- | --- |
| **CLI 命令行** | `codex-cli`、`claude-cli`、`agy-cli` | 拆解 / 实现 / 审查 | 直接在独立 Worktree 内读写代码，速度快、零额外中介；默认已配置无头自动权限参数 |
| **OpenAI 兼容 API** | `deepseek-api` | 拆解 / 审查 | 纯文本分析成本低、响应快，不直接改本地文件；使用前需在启动终端里 `export DEEPSEEK_API_KEY=...` |
| **Orca 编排执行器** | `orca-claude`、`orca-codex`、`orca-antigravity` | 拆解 / 实现 / 审查 | 复用 Orca 账号、模型/推理强度（`model`/`effort`）与远程主机（`--on`），运行期间可在 Orca 客户端实时查看对话卡片 |

**推荐组合（异构交叉审查，避免“自己审自己”）**：
- **纯本地极速组合**：拆解 `claude-cli` / `deepseek-api` → 实现 `codex-cli` → 审查 `claude-cli` / `agy-cli`
- **Orca 可视化组合**：拆解 `orca-claude` → 实现 `orca-codex` → 审查 `orca-antigravity`（勾选 `keep_open` 便于在 Orca 里回看）

### 2.3 仓库验证命令与敏感路径配置

在 **系统配置 → 仓库配置** 中，本机 `/path/to/workspace` 下的仓库已批量导入。对常用仓库建议补充 `verify_commands` 和 `env`：

- **Java / Maven 项目示例**（多 JDK 环境可按仓库独立指定 `env`）：
  - `verify_commands`: `["mvn test-compile"]`（或 `["mvn test -Dtest=*ServiceTest"]`）
  - `env`: `{"JAVA_HOME": "/Library/Java/JavaVirtualMachines/jdk1.8.0.jdk/Contents/Home"}`
  - `sensitive_paths`:
    ```text
    (?i).*datasource.*
    (?i).*\.sql$
    (?i).*jdbc.*
    (?i).*log.*context.*
    pom\.xml$
    ```
- **前端项目示例**：
  - `verify_commands`: `["npm run build"]`

> 若 `verify_commands` 留空，验证阶段会直接跳过编译测试并仅采集 Git Diff。

---

## 3. 日常跑一条需求的标准步骤

1. **新建任务**：点击右上角 **+ 新建任务**。
   - **Jira 模式**：抽屉会自动加载「我的未完成任务 / 归属我的故事」，可按 **故事 / 任务 / 事务 / 缺陷**、项目（如 `PROJ`）和关键字筛选；点击目标单据自动回填标题、正文和评论。
   - **手动模式**：直接粘贴需求描述。
   - 选择目标仓库、基准分支（默认回填仓库当前分支）以及拆解/实现/审查三个阶段的 Agent。
   - 初期建议：开启 **拆解后暂停确认**，关闭 **自动本地合并**（观察几轮打分准度后再按需打开）。
2. **观察进度与实时日志**：
   - 顶部 **6 阶段时间轴** 展示当前进度与耗时，点击任意节点即可在下方 **实时日志** 终端查看流式输出（支持按 `stdout`/`stderr`/`system` 与关键字过滤、下载原始 `.log`）。
3. **确认拆解（如开启暂停）**：
   - 切到 **需求与拆解** 标签页，核对子任务清单与涉及文件；可直接编辑修订后点 **确认拆解并继续**。
4. **审查 Diff 与门禁结论**：
   - 流水线到达 `AUTO_PASSED`（绿灯就绪）或 `WAITING_HUMAN`（待人工介入）后：
     - 在 **代码 Diff & 验证** 查看变更文件（敏感路径会有醒目标记）、构建退出码与彩色 Diff；
     - 在 **审查与门禁** 查看风险分、硬门禁逐项命中原因，以及按严重度排序的疑问点卡片。
5. **人工决策**：
   - **满意直接合入**：点 **批准并本地合并**（可选 `no_ff` 或 `squash`），代码会合并到你指定的本地基准分支。
   - **有疑问要继续改**：点 **附意见打回重做**，填清楚要修的疑问点（还可顺手切换实现 Agent），系统会在同一 Worktree 内进入 **第 2 轮迭代** 增量修复并重新验证审查。
   - **单步异常重试**：某个节点偶发失败时，直接在时间轴上对该节点点 **重跑 / 换 Agent**，无需从头跑整条流水线。
6. **清理工作区**：
   - 任务合并或关闭后，可在详情页右上角点 **清理 Worktree** 释放磁盘目录（日志和审查历史会永久保留）。

---

## 4. 门禁调参建议

在 **系统配置 → 门禁与通知** 中调整默认阈值：

- **观察期（前 5~10 个需求）**：保持 `default_auto_merge = false`、`risk_score_threshold = 25`、`block_severities = ["blocker", "high"]`，先核对审查 Agent 的打分和你的主观判断一致度。
- **稳定期**：对小改动（如单测补充、简单字段透传、文档类）且目标分支为 `dev` / `feature/*` 的任务，可在新建任务时单独勾选 **自动本地合并**；涉及数据库/数据源/并发日志的核心仓库继续依赖 `sensitive_paths` 硬门禁兜底。

---

## 5. 常见问题与排障速查

| 现象 / 报错 | 原因 | 解决方法 |
| --- | --- | --- |
| `rbw 未解锁（agent 未运行或已锁定）` | 本机 Bitwarden agent 未启动或已锁 | 在终端执行 `rbw unlock`，然后回到页面点「刷新」 |
| Jira 预览报 `RemoteDisconnected` 或超时 | 本机代理拦截了内网域名 `jira.example.com` | 检查系统配置中 `jira.no_proxy_hosts` 是否包含 `jira.example.com` |
| `CLI` 节点无输出且 `stderr` 提示 `permission ... auto-denied` | 无头子进程缺少工具权限参数 | 在 Agent 配置中确认 `agy-cli` / `claude-cli` 带 `--dangerously-skip-permissions`，`codex-cli` 带 `--full-auto` |
| `OrcaAdapter` 提示找不到匹配的工作区 | Worktree 的父目录未在 Orca 中注册 | 在 Orca 中打开/添加父目录（如 `/path/to/workspace`），或在 Agent 配置中显式填写 `worktree` 选择器 |
| `OrcaAdapter` 连通性测试失败 | Orca 桌面端未运行 | 启动 Orca 应用后重新点「测试连通性」 |
| 批准合并返回 `409`：`目标仓库存在未提交改动` | 你主工作区里有未暂存/未提交的本地修改 | 先在主仓库 `git stash` 或 `git commit`，再点「批准并本地合并」 |
| 批准合并返回 `409`：`本地合并发生冲突` | 基准分支在任务期间有冲突提交 | 系统已自动 `merge --abort` 保证主仓库干净；按返回的 `conflict_files` 手动解决，或在看板点「附意见打回重做」让 Agent 处理 |
| 重启服务后正在跑的任务变成 `FAILED (Interrupted by server restart)` | 服务重启时自动回收孤儿运行态 | 进入任务详情页，对中断的那个节点直接点 **重跑** 即可接着往下跑，Worktree 和之前节点产物都在 |
| 找不到历史日志或想直接 grep 原始日志 | 日志按节点落盘在本地文件 | 直接查看 `data/logs/<run_id>/<step_id>.log`（JSONL 格式，每行含 `seq`/`ts`/`stream`/`text`） |
