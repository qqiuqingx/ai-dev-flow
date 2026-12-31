# ai-dev-flow 接口契约文档

> **版本**：v1 + Phase 2.1/2.3 增量（保持完全向后兼容）  
> **协议**：HTTP/1.1 + JSON（实时日志流使用 Server-Sent Events `text/event-stream`）  
> **默认前缀**：`/api/v1`

---

## 1. 通用约定

### 1.1 响应格式

所有非流式 JSON 接口统一返回以下结构：

```json
{
  "code": "OK",
  "message": "success",
  "data": {}
}
```

失败时返回对应 HTTP 状态码及错误体：

```json
{
  "code": "VALIDATION_ERROR",
  "message": "字段 repo_id 不能为空",
  "details": {
    "field": "repo_id"
  }
}
```

### 1.2 通用分页参数与响应

- **查询参数**：`page`（默认 `1`，`>= 1`）、`page_size`（默认 `20`，`1~100`）
- **响应 `data` 结构**：

```json
{
  "items": [],
  "total": 42,
  "page": 1,
  "page_size": 20
}
```

### 1.3 通用错误码

| 错误码 | HTTP 状态码 | 说明 |
| --- | --- | --- |
| `OK` | 200 / 201 | 请求成功 |
| `VALIDATION_ERROR` | 400 | 请求参数缺失、格式错误或值越界 |
| `NOT_FOUND` | 404 | 指定资源（Run / Step / Repo / Agent Profile / Jira 单）不存在 |
| `CONFLICT` | 409 | 资源状态冲突（如当前状态不允许该操作、重名 ID、合并冲突） |
| `PRECONDITION_FAILED` | 412 | 前置条件不满足（如目标仓库路径不存在或分支不存在） |
| `UPSTREAM_ERROR` | 502 | 外部依赖调用失败（如 Jira 服务不可达、模型 API 错误） |
| `INTERNAL_ERROR` | 500 | 服务内部未知错误 |

---

## 2. 需求输入预览接口

### 2.1 拉取 Jira 单据预览

- **接口路径**：`GET /api/v1/inputs/jira/{issue_key}`
- **说明**：只读拉取指定 Jira 单据信息，用于新建任务表单回填预览。

#### 路径参数

| 参数 | 类型 | 必填 | 校验规则 | 说明 |
| --- | --- | --- | --- | --- |
| `issue_key` | string | 是 | 正则 `^[A-Z][A-Z0-9_]+-\d+$` | Jira 单号，如 `PROJ-1234` |

#### 响应参数（`data`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source_type` | string | 固定为 `"jira"` |
| `source_key` | string | Jira 单号 |
| `title` | string | 单据标题（Summary） |
| `description` | string | 单据描述正文 |
| `comments` | string[] | 评论列表 |
| `metadata` | object | 扩展元信息（`issue_type`、`status`、`priority`、`assignee`、`fix_versions`） |

#### 调用示例

```http
GET /api/v1/inputs/jira/PROJ-1234
```

```json
{
  "code": "OK",
  "message": "success",
  "data": {
    "source_type": "jira",
    "source_key": "PROJ-1234",
    "title": "订单查询接口新增渠道过滤参数",
    "description": "支持按 channelId 过滤...",
    "comments": ["请兼容旧版调用方，channelId 为空时不限制"],
    "metadata": {
      "issue_type": "故事",
      "status": "开发中",
      "priority": "Medium",
      "assignee": "alice",
      "fix_versions": ["2026-12"]
    }
  }
}
```

#### 错误码

- `400 VALIDATION_ERROR`：`issue_key` 格式非法
- `404 NOT_FOUND`：Jira 中不存在该单号
- `502 UPSTREAM_ERROR`：Jira 接口访问失败或认证失效

---

### 2.2 查询我的 Jira 任务与故事

- **接口路径**：`GET /api/v1/inputs/jira/mine`
- **说明**：只读查询当前用户负责（`assignee`）或作为开发负责人（`cf[10513]`）的 Jira 任务 / 故事，用于新建任务时快速选择 Jira 单号。
- **只读原则**：严格仅发起 `GET` 请求，不执行任何 Jira 写操作。

#### 查询参数

| 参数 | 类型 | 必填 | 默认值 | 校验/说明 |
| --- | --- | --- | --- | --- |
| `project` | string | 否 | 全部项目 | 项目 Key，正则 `^[A-Z][A-Z0-9_]*$`；留空表示全部项目 |
| `types` | string | 否 | 全部类型 | 逗号分隔的问题类型名称或 ID，如 `故事`、`故事,任务,事务,缺陷`、`10001`；服务端通过 `GET /rest/api/2/issuetype` 将名称展开为全部匹配 ID（同名类型全部包含），构造 `issuetype in (...)` |
| `include_done` | boolean | 否 | `false` | `false` 时追加 `statusCategory != Done`；`true` 时包含已完成单据 |
| `include_dev_owner` | boolean | 否 | `true` | `true` 时优先使用 `(assignee = "<me>" OR cf[10513] = "<me>")`；若 Jira 返回 HTTP 400（如自定义字段不可用）自动回退为 `assignee = "<me>"` |
| `keyword` | string | 否 | — | 按 `key` 或 `title` 做不区分大小写的子串过滤 |
| `limit` | integer | 否 | `50` | 返回最大条数，范围 `1~200` |

> `<me>` 取值顺序：设置 `jira.me` 配置值 → `GET /rest/api/2/myself` 返回的 `name` → 当前 Jira 凭证用户名。

#### 响应参数（`data`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `me` | string | 当前解析出的 Jira 用户名 |
| `total` | integer | 返回的条目数（经过 keyword 过滤与 limit 后） |
| `jql` | string | 实际执行的 JQL（包含 cf[10513] 回退后的最终 JQL） |
| `items` | object[] | 任务列表 |

`items[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source_type` | string | 固定为 `"jira"` |
| `source_key` | string | Jira 单号，如 `PROJ-1234` |
| `project` | string | 项目 Key |
| `title` | string | 单据标题（Summary） |
| `issue_type` | string | 问题类型名称 |
| `status` | string | 状态名称 |
| `priority` | string | 优先级名称 |
| `assignee` | string | 经办人 |
| `fix_versions` | string[] | 修复版本名称列表 |
| `updated` | string | 最近更新时间（Jira 原始格式） |

#### 调用示例

```http
GET /api/v1/inputs/jira/mine?project=PROJ&types=故事&include_done=false&include_dev_owner=true&keyword=渠道&limit=50
```

```json
{
  "code": "OK",
  "message": "success",
  "data": {
    "me": "alice",
    "total": 1,
    "jql": "project = \"PROJ\" AND (assignee = \"alice\" OR cf[10513] = \"alice\") AND issuetype in (10001, 10302) AND statusCategory != Done",
    "items": [
      {
        "source_type": "jira",
        "source_key": "PROJ-1234",
        "project": "PROJ",
        "title": "订单查询接口新增渠道过滤参数",
        "issue_type": "故事",
        "status": "开发中",
        "priority": "Medium",
        "assignee": "alice",
        "fix_versions": ["2026-12"],
        "updated": "2026-12-29T10:00:00.000+0800"
      }
    ]
  }
}
```

#### 错误码

- `400 VALIDATION_ERROR`：`project` 格式非法、`limit` 超出 `1~200`
- `502 UPSTREAM_ERROR`：Jira 接口访问失败、认证失效或被重定向到登录页；rbw 未解锁时提示先执行 `rbw unlock`

---

## 3. 流水线（Run）管理接口

### 3.1 创建并启动流水线

- **接口路径**：`POST /api/v1/runs`
- **说明**：创建一个新的需求研发流水线并进入调度队列。

#### 请求参数（JSON Body）

| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| --- | --- | --- | --- | --- |
| `source_type` | string | 是 | 枚举：`jira` \| `manual` | 需求来源 |
| `source_key` | string | 条件必填 | `source_type=jira` 时必填，格式同 Jira 单号 | Jira 单号 |
| `title` | string | 条件必填 | `source_type=manual` 时必填，长度 `1~200` | 需求标题（Jira 模式可覆盖原标题） |
| `description` | string | 条件必填 | `source_type=manual` 时必填，长度 `1~50000` | 需求正文（Jira 模式可覆盖原正文） |
| `repo_id` | string | 是 | 必须为已注册的仓库 ID | 目标仓库 ID |
| `base_branch` | string | 否 | 长度 `1~120`；缺省取仓库默认分支 | 基准分支名 |
| `stage_agents` | object | 否 | key 限定为 `decompose`、`implement`、`review`，value 为已启用的 Agent Profile ID | 本次运行各环节使用的 Agent（缺省取系统默认） |
| `pause_after_decompose` | boolean | 否 | 默认 `false` | 拆解完成后是否暂停等待人工确认 |
| `auto_merge` | boolean | 否 | 默认 `false` | 门禁全通过时是否自动合并到本地目标分支 |
| `risk_threshold` | integer | 否 | `0~100`；缺省取全局阈值 | 本次任务覆盖的风险分上限 |

#### 响应参数（`data`）

返回新建的 Run 摘要对象（HTTP `201`），核心字段见 3.2。

#### 调用示例

```http
POST /api/v1/runs
Content-Type: application/json

{
  "source_type": "jira",
  "source_key": "PROJ-1234",
  "repo_id": "channel",
  "base_branch": "dev",
  "stage_agents": {
    "decompose": "deepseek-r1",
    "implement": "codex-cli",
    "review": "claude-cli"
  },
  "pause_after_decompose": true,
  "auto_merge": false
}
```

```json
{
  "code": "OK",
  "message": "created",
  "data": {
    "id": "run_20261229_001",
    "source_type": "jira",
    "source_key": "PROJ-1234",
    "title": "订单查询接口新增渠道过滤参数",
    "repo_id": "channel",
    "base_branch": "dev",
    "feature_branch": "ai/PROJ-1234-r01",
    "status": "QUEUED",
    "current_stage": "fetch_input",
    "iteration": 1,
    "risk_score": null,
    "created_at": "2026-12-29T23:50:00+08:00"
  }
}
```

#### 错误码

- `400 VALIDATION_ERROR`：必填参数缺失或 Agent Profile 不支持目标阶段
- `404 NOT_FOUND`：`repo_id` 或指定的 `agent_profile_id` 不存在
- `412 PRECONDITION_FAILED`：目标仓库目录无效或基准分支不存在

---

### 3.2 查询流水线列表

- **接口路径**：`GET /api/v1/runs`

#### 查询参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `status` | string | 否 | 按状态过滤，多个用逗号分隔，如 `WAITING_HUMAN,AUTO_PASSED` |
| `repo_id` | string | 否 | 按仓库 ID 过滤 |
| `keyword` | string | 否 | 按 Run ID / `source_key` / `title` 模糊搜索 |
| `page` | integer | 否 | 页码，默认 `1` |
| `page_size` | integer | 否 | 每页条数，默认 `20`，最大 `100` |

#### 响应参数（`data.items[]`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | 流水线 ID |
| `source_type` | string | `jira` \| `manual` |
| `source_key` | string \| null | Jira 单号 |
| `title` | string | 任务标题 |
| `repo_id` | string | 仓库 ID |
| `base_branch` | string | 基准分支 |
| `feature_branch` | string \| null | 本地特性分支 |
| `status` | string | `QUEUED` \| `RUNNING` \| `WAITING_DECOMPOSE_CONFIRM` \| `WAITING_HUMAN` \| `AUTO_PASSED` \| `MERGED` \| `REJECTED` \| `FAILED` \| `CANCELLED` |
| `current_stage` | string \| null | 当前所处阶段 |
| `execution_mode` | string | `step_by_step` \| `pause_after_decompose` \| `auto` |
| `next_stage` | string \| null | `WAITING_NEXT_STEP` / `WAITING_DECOMPOSE_CONFIRM` 时的下一阶段 |
| `iteration` | integer | 当前迭代轮次 |
| `risk_score` | integer \| null | 最新一轮风险分（`0~100`） |
| `stage_agents` | object | 各阶段 Agent Profile 映射 |
| `duration_ms` | integer \| null | 总耗时（毫秒） |
| `created_at` | string | ISO-8601 创建时间 |
| `updated_at` | string | ISO-8601 更新时间 |
| `finished_at` | string \| null | 结束时间 |
| `orca_session` | object \| null | Phase 2.3：当前/最新含 `orca_dispatch_id` 的 Step 的 Orca 会话摘要（见 3.3.1） |
| `orca_waiting_on_human` | boolean | Phase 2.3：该 Run 是否存在 Orca Worker 等待人工回复的 Step |

---

### 3.3 获取流水线详情

- **接口路径**：`GET /api/v1/runs/{run_id}`

#### 响应参数（`data`）

包含 3.2 中单条 Run 的全部字段，并附加：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `worktree_path` | string \| null | 独立 Worktree 路径 |
| `auto_merge` | boolean | 自动合并开关 |
| `pause_after_decompose` | boolean | 拆解后暂停开关 |
| `input_spec` | object \| null | 标准化需求输入 |
| `steps` | StepSummary[] | 所有历史与当前轮次的节点执行记录 |
| `human_actions` | HumanAction[] | 人工决策历史记录 |
| `latest_gate` | object \| null | 最新一轮门禁判定结果（含命中规则列表） |
| `error_message` | string \| null | 失败原因摘要 |
| `decompose_qa` | object \| null | 拆解待确认 Q&A 视图 |
| `group` | object \| null | 所属跨仓任务组摘要（Phase 2.1） |
| `orca_session` | object \| null | Phase 2.3：当前 Orca 会话摘要（见 3.3.1） |
| `orca_waiting_on_human` | boolean | Phase 2.3：是否存在 Orca Worker 等待人工回复 |

其中 `StepSummary` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | 节点记录 ID |
| `stage` | string | `fetch_input` \| `decompose` \| `implement` \| `verify_diff` \| `review` \| `gate_eval` |
| `iteration` | integer | 所属迭代轮次 |
| `attempt` | integer | 该阶段重试序号 |
| `agent_profile_id` | string \| null | 执行该节点的 Agent Profile ID |
| `status` | string | `PENDING` \| `RUNNING` \| `SUCCEEDED` \| `FAILED` \| `CANCELLED` \| `SKIPPED` |
| `metrics` | object \| null | `duration_ms`、`exit_code`、`tokens` 等统计；Orca 阶段同时实时包含 `orca_*` 会话字段（见 3.3.1） |
| `error_message` | string \| null | 节点失败信息 |
| `started_at` | string \| null | 开始时间 |
| `finished_at` | string \| null | 结束时间 |

#### 3.3.1 Phase 2.3 Orca 会话字段说明

`StepSummary.metrics` 在 `adapter_type=orca` 的 Stage 执行期间由 `OrcaAdapter.on_metadata_update` 实时写入（`worker-start` 成功后立即落库，`worker-show` 状态变化时更新，Step 结束时保留完整终态；仅变化时写库）。字段向后兼容：旧键与 `orca_*` 键同时存在。

| `metrics` 字段 | 类型 | 说明 |
| --- | --- | --- |
| `orca_dispatch_id`（兼容 `dispatch_id`） | string | Orca Worker Dispatch ID |
| `orca_task_id`（兼容 `task_id`） | string | Orca Task ID |
| `orca_run_id`（兼容 `run_id`） | string | Orca Orchestration Run ID |
| `orca_workspace`（兼容 `workspace`） | string | Orca 工作区标识 |
| `orca_environment` | string | Orca 环境（默认 `local`） |
| `orca_worker_state`（兼容 `state`） | string | Worker 状态（如 `ready` / `running` / `succeeded` / `failed`） |
| `orca_worker_stage`（兼容 `stage`） | string | Worker 阶段（如 `running` / `settled`） |
| `orca_waiting_on_human` | boolean | `worker-show` 检测到 `waitingOnHuman` 时为 `true`（未知/未检测统一视为 `false`） |
| `orca_wait_reason` | string \| null | 等待人工原因（如 `interactive prompt (via hook)`） |
| `orca_wait_question` | string \| null | 等待中的问题/提示摘要（若 Orca 返回） |
| `orca_wait_message_id` | string \| null | 等待中问题的 Orca 消息 ID（若 Orca 返回，可用于 `reply`） |
| `orca_terminal_handle` | string \| null | Worker 终端句柄（供 `orca terminal switch` 聚焦） |
| `exit_code` / `tokens` / `duration_ms` | 兼容原有 | 退出码 / Token / 耗时 |

`orca_session` 对象（Run 列表与详情聚合返回，保持向后兼容的增量字段）：

```json
{
  "step_id": "step_0003",
  "stage": "implement",
  "step_status": "RUNNING",
  "dispatch_id": "disp-123",
  "task_id": "task-123",
  "run_id": "run-123",
  "workspace": "ws-123",
  "environment": "local",
  "worker_state": "running",
  "worker_stage": "running",
  "waiting_on_human": true,
  "wait_reason": "interactive prompt (via hook)",
  "wait_question": "是否允许执行？",
  "wait_message_id": "msg-1",
  "terminal_handle": "term_abc"
}
```

> 规范化规则：`serialize_step` 会在旧键存在时补齐 `orca_*` 别名；`orca_waiting_on_human` 统一为布尔值；等待原因/问题/消息 ID/终端句柄的空字符串规范化为 `null`。

---

### 3.4 中止流水线

- **接口路径**：`POST /api/v1/runs/{run_id}/cancel`

#### 请求参数

无请求体（或可选 `{"reason": "string"}`）。

#### 响应参数（`data`）

```json
{
  "run_id": "run_20261229_001",
  "status": "CANCELLED"
}
```

#### 错误码

- `404 NOT_FOUND`：Run 不存在
- `409 CONFLICT`：Run 已处于终态（`MERGED` / `REJECTED` / `CANCELLED`）

---

### 3.5 清理流水线 Worktree

- **接口路径**：`DELETE /api/v1/runs/{run_id}/worktree`
- **说明**：清理已结束任务的本地 Worktree 目录（不影响已保留的日志与历史记录）。

#### 响应参数（`data`）

```json
{
  "run_id": "run_20261229_001",
  "cleaned": true
}
```

#### 错误码

- `409 CONFLICT`：Run 仍处于 `RUNNING` 或 `QUEUED` 状态，不允许清理

---

### 3.6 Phase 2.3：在 Orca 中打开 Run（Worktree / Diff）

- **接口路径**：`POST /api/v1/runs/{run_id}/open-in-orca`
- **说明**：调用本机 `orca` CLI 打开该 Run 的 Worktree 目录，或以 Diff 模式打开变更文件。所有子进程使用参数列表（`asyncio.create_subprocess_exec`），禁止 shell 拼接，默认 25s 超时。

#### 请求参数（JSON Body，可选；空 `{}` 合法）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `mode` | string | 否 | `worktree` | `worktree`（打开 Worktree 目录）\| `diff`（以 Diff 模式打开变更文件） |
| `file` | string | 否 | — | 可选相对文件路径，必须位于该 Run 的 `worktree_path` 内（拒绝绝对路径、`..` 穿越与符号链接逃逸） |
| `environment` | string | 否 | `local` | Orca 环境选择器 |

#### 实际执行的 `orca` 命令

- `mode=worktree` 且无 `file`：`orca worktree activate --worktree path:<worktree_path> --environment <env> --json`；若返回 `selector_not_found`，自动执行 `orca repo add --path <worktree_path> --kind git --environment <env> --json` 后重试，仍失败则回退 `orca file open-changed --mode edit --worktree path:<...> --focus --json`（结果 `degraded=true`）。
- `mode=worktree` 且指定 `file`：`orca file open <file> --worktree path:<worktree_path> --focus --environment <env> --json`。
- `mode=diff` 且无 `file`：`orca file open-changed --mode diff --worktree path:<worktree_path> --focus --environment <env> --json`。
- `mode=diff` 且指定 `file`：`orca file diff <file> --worktree path:<worktree_path> --focus --environment <env> --json`。

#### 响应参数（`data`）

```json
{
  "run_id": "run_20261230_001",
  "ok": true,
  "mode": "diff",
  "environment": "local",
  "worktree_path": "/abs/path/data/worktrees/run_20261230_001",
  "file": "src/feature.py",
  "degraded": false,
  "attempts": [
    {
      "argv": ["orca", "file", "diff", "src/feature.py", "--worktree", "path:/abs/...", "--focus", "--environment", "local", "--json"],
      "returncode": 0,
      "timed_out": false,
      "ok": true,
      "error": null,
      "stdout": "...",
      "stderr": "",
      "payload": { "ok": true, "result": {} }
    }
  ],
  "result": { "...": "最后一次成功执行的命令记录" },
  "command": ["orca", "..."]
}
```

#### 错误码

- `400 VALIDATION_ERROR`：`mode` 非法、`file` 越界/绝对路径/符号链接逃逸、`environment` 含控制字符
- `404 NOT_FOUND`：Run 不存在
- `412 PRECONDITION_FAILED`：Run 尚未创建 Worktree 或目录不存在
- `502 UPSTREAM_ERROR`：未找到 `orca` 可执行文件、CLI 超时或执行失败（`details.attempts` 返回每次真实执行的命令、退出码、stdout/stderr 与解析后的 JSON）

---

## 4. 节点（Step）重试与日志接口

### 4.1 重试或切换 Agent 重跑指定节点

- **接口路径**：`POST /api/v1/runs/{run_id}/steps/{step_id}/retry`

#### 请求参数（JSON Body）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `agent_profile_id` | string | 否 | 切换为新的 Agent Profile 重跑；缺省沿用原配置 |
| `extra_instruction` | string | 否 | 追加给该节点的补充说明（最大 `10000` 字符） |

#### 响应参数（`data`）

返回新生成的 `StepSummary` 与更新后的 Run 状态。

#### 错误码

- `404 NOT_FOUND`：Run 或 Step 不存在
- `409 CONFLICT`：Run 当前正在运行，无法并行触发重跑

---

### 4.2 查询节点历史日志

- **接口路径**：`GET /api/v1/runs/{run_id}/steps/{step_id}/logs`

#### 查询参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `from_seq` | integer | 否 | 起始行序号（不含），默认 `0` |
| `limit` | integer | 否 | 返回最大行数，默认 `500`，最大 `5000` |
| `stream` | string | 否 | 过滤流类型：`stdout` \| `stderr` \| `system` |
| `keyword` | string | 否 | 关键字过滤 |
| `tail` | boolean | 否 | 为 `true` 时忽略 `from_seq`，返回日志末尾 `limit` 行（Phase 2.3 插件最近日志预览使用） |

#### 响应参数（`data`）

```json
{
  "step_id": "step_03",
  "step_status": "SUCCEEDED",
  "next_seq": 128,
  "has_more": false,
  "lines": [
    {
      "seq": 1,
      "ts": "2026-12-29T23:51:02.110+08:00",
      "stream": "stdout",
      "level": "info",
      "text": "Starting codex exec..."
    }
  ]
}
```

---

### 4.3 订阅节点实时日志流（SSE）

- **接口路径**：`GET /api/v1/runs/{run_id}/steps/{step_id}/logs/stream`
- **响应头**：`Content-Type: text/event-stream`、`Cache-Control: no-cache`

#### 查询参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `from_seq` | integer | 否 | 断线重连起始序号（不含），默认 `0` |

#### SSE 事件格式

- **`log` 事件**（单条日志）：
  ```text
  id: 42
  event: log
  data: {"seq":42,"ts":"2026-12-29T23:51:10.300+08:00","stream":"stdout","level":"info","text":"Tests run: 12, Failures: 0"}
  ```
- **`heartbeat` 事件**（保活，每 15 秒）：
  ```text
  event: heartbeat
  data: {"ts":"2026-12-29T23:51:25.000+08:00"}
  ```
- **`done` 事件**（节点结束，服务端随后关闭连接）：
  ```text
  event: done
  data: {"step_id":"step_03","status":"SUCCEEDED","last_seq":128}
  ```

---

### 4.4 Phase 2.3：向 Orca Worker 发送人工指令 / 答复

- **接口路径**：`POST /api/v1/runs/{run_id}/steps/{step_id}/orca-send`
- **说明**：将人工指令或对等待中问题的答复中继给该 Step 对应的 Orca Worker。校验 Step 属于该 Run 且 `metrics` 中含 `orca_dispatch_id`（或存在待回复 `orca_wait_message_id`）；消息非空且不超过 10000 字符。调用 `orca orchestration` 时使用参数列表，禁止 shell 拼接。

#### 请求参数（JSON Body）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `message` | string | 是 | 非空指令/答复（1~10000 字符，纯空白会被拒绝） |
| `subject` | string | 否 | 发送主题（默认 `ai-dev-flow 人工指令 · <run_id>`，最长 200） |
| `message_id` | string | 否 | 指定回复的 Orca 消息 ID（优先使用 `orca orchestration reply --id <id>`） |
| `use_reply` | boolean | 否 | 设为 `false` 可忽略 Step 自动记录的 `orca_wait_message_id`，直接使用 `send` |
| `type` | string | 否 | 发送类型：`status` \| `dispatch` \| `question` \| `handoff` \| `escalation`，默认 `question` |
| `interrupt` | boolean | 否 | 是否附加 `--interrupt` |
| `delivery` | string | 否 | `queue` \| `immediate`（仅 `send` 生效） |
| `environment` | string | 否 | 覆盖 Step 记录的 `orca_environment` |

#### 中继行为

1. 若存在 `message_id`（请求体显式指定，或 `metrics.orca_wait_message_id` 且 `use_reply != false`）：执行 `orca orchestration reply --id <id> --body <message> --environment <env> --json`（配置了 `caller_handle` 时附带 `--from`）。
2. `reply` 失败或未提供消息 ID 时回退：`orca orchestration send --to dispatch:<orca_dispatch_id> --subject <subject> --body <message> --type <type> --task-id <id> --dispatch-id <id> [--interrupt] [--delivery ...] --json`；非 `local` 环境以 `--on <environment>` 指定远端已配对 Orca 服务器。
3. 无论成功或失败，都会向该 Step 日志写入 `system` 记录，并在 `human_actions` 写入 `action="orca_send"` 的审计记录（`comment=message`，`payload` 含 `step_id`、`dispatch_id`、`method`、`reply_id`、`subject`、`message_type`、`environment`、`ok`、`returncode`、`reply_fallback` 或 `error`）。

#### 响应参数（`data`）

```json
{
  "run_id": "run_20261230_001",
  "step_id": "step_0003",
  "human_action_id": 12,
  "ok": true,
  "method": "reply",
  "dispatch_id": "disp-123",
  "task_id": "task-123",
  "environment": "local",
  "subject": "ai-dev-flow 人工指令 · run_20261230_001",
  "message_type": "question",
  "reply_id": "msg-1",
  "reply_fallback": false,
  "degraded": false,
  "attempts": [{ "argv": ["orca", "orchestration", "reply", "..."], "returncode": 0, "ok": true }],
  "result": { "...": "最后一次执行的命令记录" },
  "command": ["orca", "orchestration", "reply", "..."]
}
```

#### 错误码

- `400 VALIDATION_ERROR`：`message` 为空/超长、`type` / `delivery` 非法、`environment` 非法
- `404 NOT_FOUND`：Run 或 Step 不存在（或 Step 不属于该 Run）
- `412 PRECONDITION_FAILED`：Step 未记录 Orca 会话（缺少 `orca_dispatch_id` 与待回复消息 ID）
- `502 UPSTREAM_ERROR`：未找到 `orca` 可执行文件、CLI 超时、`reply` 与 `send` 均失败（`details.attempts` 返回真实执行信息）

---

### 4.5 Phase 2.3：在 Orca 中查看 / 聚焦 Step 会话

- **接口路径**：`POST /api/v1/runs/{run_id}/steps/{step_id}/orca-open`
- **说明**：优先使用 `orca terminal switch --terminal <orca_terminal_handle> --environment <env> --json` 定位该 Step 的 Orca Worker 终端；若 Step 未记录终端句柄但有 `orca_dispatch_id`，先只读调用 `orca orchestration worker-show` 刷新终端句柄。终端聚焦失败或不存在时优雅降级为按 3.6 打开对应 Run 的 Worktree（或 `mode=diff` 时打开 Diff），并返回真实执行记录。

#### 请求参数（JSON Body，可选）

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `mode` | string | 否 | `auto` | `auto` \| `session`（优先聚焦 Worker 终端）\| `worktree` \| `diff` |
| `file` | string | 否 | — | 降级打开时使用的相对文件路径（受 `worktree_path` 边界校验） |
| `environment` | string | 否 | 取 Step 的 `orca_environment` | Orca 环境选择器 |

#### 响应参数（`data`）

```json
{
  "run_id": "run_20261230_001",
  "step_id": "step_0003",
  "dispatch_id": "disp-123",
  "worker_show": { "argv": ["orca", "orchestration", "worker-show", "..."], "ok": true },
  "ok": true,
  "degraded": false,
  "focused_terminal": true,
  "terminal_handle": "term_abc",
  "mode": "session",
  "environment": "local",
  "worktree_path": "/abs/path/data/worktrees/run_20261230_001",
  "file": null,
  "attempts": [{ "argv": ["orca", "terminal", "switch", "--terminal", "term_abc", "--environment", "local", "--json"], "returncode": 0, "ok": true }],
  "result": { "...": "最后一次成功执行的命令记录" },
  "command": ["orca", "terminal", "switch", "..."]
}
```

降级成功时 `degraded=true`、`focused_terminal=false`，`fallback_reason` 说明终端聚焦失败原因，`attempts` 同时包含失败的 `terminal switch` 与降级打开命令。

#### 错误码

- `400 VALIDATION_ERROR`：`mode`、`file`、`environment` 非法
- `404 NOT_FOUND`：Run 或 Step 不存在
- `412 PRECONDITION_FAILED`：无可用会话且 Worktree 不存在
- `502 UPSTREAM_ERROR`：未找到 `orca` 可执行文件、CLI 超时/执行失败（`details.attempts` 返回完整尝试记录）

---

## 5. 产物与 Diff 查询接口

### 5.1 获取结构化阶段产物

- **接口路径**：`GET /api/v1/runs/{run_id}/artifacts/{artifact_type}`

#### 路径参数与查询参数

| 参数 | 位置 | 类型 | 必填 | 校验规则 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `artifact_type` | path | string | 是 | 枚举：`decompose` \| `verify` \| `review` \| `gate` | 产物类型 |
| `iteration` | query | integer | 否 | `>= 1`；缺省取最新轮次 | 指定迭代轮次 |

#### 响应示例（`artifact_type=review`）

```json
{
  "code": "OK",
  "message": "success",
  "data": {
    "iteration": 1,
    "step_id": "step_05",
    "content": {
      "summary": "实现满足需求，存在 1 个空值边界疑问",
      "risk_score": 28,
      "requirement_coverage": "complete",
      "questions": [
        {
          "id": "Q1",
          "severity": "medium",
          "category": "logic",
          "file": "src/main/java/com/example/OrderService.java",
          "line": 142,
          "title": "channelId 为空字符串时未按空处理",
          "detail": "当前仅判断 != null，建议改为 StringUtils.isNotBlank",
          "suggestion": "使用 StringUtils.isNotBlank(req.getChannelId())"
        }
      ],
      "test_gaps": ["未覆盖 channelId 为空白字符串的单测"],
      "recommendation": "human_review"
    }
  }
}
```

---

### 5.2 获取代码 Diff 与变更统计

- **接口路径**：`GET /api/v1/runs/{run_id}/diff`

#### 查询参数

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `iteration` | integer | 否 | 缺省取最新轮次 |
| `file` | string | 否 | 仅返回指定文件的 Patch 内容 |

#### 响应参数（`data`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `base_branch` | string | 基准分支 |
| `feature_branch` | string | 特性分支 |
| `commits` | object[] | 提交记录列表（`hash`、`message`、`author`、`committed_at`） |
| `summary` | object | `files_changed`、`insertions`、`deletions`、`sensitive_hits` |
| `files` | object[] | 文件列表（`path`、`status`、`insertions`、`deletions`、`is_sensitive`、`patch`） |

---

## 6. 人工介入决策接口

### 6.1 提交人工决策动作

- **接口路径**：`POST /api/v1/runs/{run_id}/actions`

#### 请求参数（JSON Body）

| 字段 | 类型 | 必填 | 校验规则 | 说明 |
| --- | --- | --- | --- | --- |
| `action` | string | 是 | 枚举：`approve_decompose` \| `approve_merge` \| `request_changes` \| `reject` | 人工操作类型 |
| `comment` | string | 条件必填 | `request_changes` 时必填，长度 `1~10000` | 审核意见或打回修改要求 |
| `edited_decompose` | object | 否 | 仅 `approve_decompose` 时有效 | 人工修订后的拆解结果 |
| `override_implement_agent` | string | 否 | 仅 `request_changes` 时有效，须为合法 Agent Profile ID | 下一轮修复改用的实现 Agent |
| `merge_strategy` | string | 否 | 仅 `approve_merge` 时有效，枚举：`no_ff` \| `squash`，默认 `no_ff` | 本地合并策略 |

#### 状态前置校验

| `action` | 允许的当前 Run 状态 |
| --- | --- |
| `approve_decompose` | `WAITING_DECOMPOSE_CONFIRM` |
| `approve_merge` | `WAITING_HUMAN`、`AUTO_PASSED` |
| `request_changes` | `WAITING_HUMAN`、`AUTO_PASSED` |
| `reject` | `WAITING_DECOMPOSE_CONFIRM`、`WAITING_HUMAN`、`AUTO_PASSED`、`FAILED` |

> 注：`human_actions` 中还会出现 `action="orca_send"`（Phase 2.3 的 Orca 人工指令发送审计记录，由 `orca-send` 接口写入，不属于 `/actions` 可提交动作）。

#### 调用示例（打回修改）

```http
POST /api/v1/runs/run_20261229_001/actions
Content-Type: application/json

{
  "action": "request_changes",
  "comment": "请修复 Q1：使用 StringUtils.isNotBlank 判断 channelId，并补一条单测",
  "override_implement_agent": "codex-cli"
}
```

```json
{
  "code": "OK",
  "message": "accepted",
  "data": {
    "run_id": "run_20261229_001",
    "status": "RUNNING",
    "iteration": 2,
    "current_stage": "implement"
  }
}
```

#### 错误码

- `400 VALIDATION_ERROR`：缺少必填 `comment` 或非法枚举值
- `404 NOT_FOUND`：Run 不存在
- `409 CONFLICT`：当前 Run 状态不支持该动作，或本地合并发生 Git 冲突（`details.conflict_files` 返回冲突路径列表）

---

## 7. 配置管理接口

### 7.1 Agent Profiles 管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/v1/agent-profiles` | 列出所有已配置 Agent Profile |
| `POST` | `/api/v1/agent-profiles` | 新增 Agent Profile |
| `PUT` | `/api/v1/agent-profiles/{profile_id}` | 更新 Agent Profile |
| `DELETE` | `/api/v1/agent-profiles/{profile_id}` | 删除 Agent Profile |
| `POST` | `/api/v1/agent-profiles/{profile_id}/test` | 执行连通性 / 命令可用性检查 |

#### Agent Profile 请求/响应对象

```json
{
  "id": "codex-cli",
  "name": "Codex CLI (本机)",
  "adapter_type": "cli",
  "supported_stages": ["decompose", "implement", "review"],
  "config": {
    "command": ["codex", "exec", "--full-auto"],
    "timeout_sec": 900,
    "env": {}
  },
  "enabled": true
}
```

```json
{
  "id": "deepseek-api",
  "name": "DeepSeek Chat API",
  "adapter_type": "openai_api",
  "supported_stages": ["decompose", "review"],
  "config": {
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-reasoner",
    "api_key_env": "DEEPSEEK_API_KEY",
    "temperature": 0.1,
    "timeout_sec": 300
  },
  "enabled": true
}
```

```json
{
  "id": "orca-claude",
  "name": "Orca Worker · Claude",
  "adapter_type": "orca",
  "supported_stages": ["decompose", "implement", "review"],
  "config": {
    "agent": "claude",
    "model": "",
    "effort": "",
    "environment": "local",
    "on": "",
    "worktree": "",
    "keep_open": false,
    "poll_interval_sec": 2.0,
    "timeout_sec": 1800,
    "orca_bin": "",
    "caller_handle": ""
  },
  "enabled": true
}
```

> 校验规则：
> - `adapter_type` 支持 `cli`、`openai_api`、`orca`。
> - `adapter_type=orca`：`agent` 必填（如 `claude`、`codex`、`antigravity`、`opencode2`）；`model`、`effort` 可选，`effort` 仅支持 `none|minimal|low|medium|high|xhigh|max|default`；`environment` 默认 `local`；`on` 为远端已配对 Orca 服务器选择器；`worktree` 为空时按工作目录自动匹配 Orca 工作树；`keep_open` 默认 `false`；`poll_interval_sec` 范围 `0.2~30`（默认 `2.0`）；`timeout_sec` 默认 `1800`；`orca_bin`、`caller_handle`（默认空，表示由 orca CLI 从 `ORCA_TERMINAL_HANDLE` / `ORCA_AGENT_SESSION_ID` 自动识别调用者；非空时显式传 `--from`）可选。
> - `POST /api/v1/agent-profiles/{profile_id}/test` 对 `orca` Profile 执行 `orca status --environment <environment> --json`（超时 8s），退出码为 0 且返回 JSON 中 `ok=true`、`result.app.running != false` 时判定连通。
> - `adapter_type=openai_api` 禁止提交明文长期密钥写入日志，响应中如存在脱敏配置字段需掩码返回；优先使用 `api_key_env` 引用环境变量。
> - `id` 仅允许 `^[a-z0-9][a-z0-9_-]{1,63}$`。

---

### 7.2 仓库配置管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/v1/repos` | 列出已注册仓库 |
| `POST` | `/api/v1/repos` | 注册新仓库 |
| `PUT` | `/api/v1/repos/{repo_id}` | 更新仓库配置 |
| `DELETE` | `/api/v1/repos/{repo_id}` | 删除仓库配置 |

#### 仓库配置对象

```json
{
  "id": "channel",
  "name": "示例服务 (demo-service)",
  "local_path": "/path/to/workspace/demo-service",
  "default_base_branch": "dev",
  "verify_commands": [
    "mvn test-compile"
  ],
  "sensitive_paths": [
    "(?i).*datasource.*",
    "(?i).*\\.sql$",
    "(?i).*jdbc.*",
    "(?i).*log.*context.*",
    "pom\\.xml$"
  ],
  "env": {
    "JAVA_HOME": "/Library/Java/JavaVirtualMachines/jdk1.8.0.jdk/Contents/Home"
  }
}
```

> 校验规则：`local_path` 必须是存在的合法 Git 仓库根目录，否则返回 `412 PRECONDITION_FAILED`。

---

### 7.3 全局门禁与通知配置

- **查询**：`GET /api/v1/settings`
- **更新**：`PUT /api/v1/settings`

#### 配置对象示例

```json
{
  "default_stage_agents": {
    "decompose": "deepseek-api",
    "implement": "codex-cli",
    "review": "claude-cli"
  },
  "gate": {
    "risk_score_threshold": 25,
    "max_changed_files": 15,
    "max_changed_lines": 500,
    "max_questions": 3,
    "block_severities": ["blocker", "high"],
    "default_auto_merge": false
  },
  "notifications": {
    "macos_desktop": {
      "enabled": true
    },
    "smtp": {
      "enabled": false,
      "host": "",
      "port": 465,
      "username": "",
      "password_env": "SMTP_PASSWORD",
      "to": []
    },
    "webhook": {
      "enabled": false,
      "url": ""
    }
  },
  "jira": {
    "base_url": "http://jira.example.com",
    "no_proxy_hosts": ["jira.example.com"],
    "credential_source": "rbw",
    "rbw_entry": "jira-login"
  }
}
```
