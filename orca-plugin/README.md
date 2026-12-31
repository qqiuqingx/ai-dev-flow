# ai-dev-flow Orca 侧边栏插件

`orca-plugin/` 是 ai-dev-flow 的 Orca 右侧边栏 Panel 插件（`trusted-worker` + `components` 面板，源码即 TSX/TS，无需构建步骤），用于在 Orca 内查看流水线列表、待我介入红点计数、阶段进度、最近日志预览并一键打开完整 Web 看板。

## 功能

- **流水线列表与状态筛选**：调用 `GET /api/v1/runs` 拉取最近 100 条流水线，支持按状态（全部 / 待我介入 / 运行中 / 等待确认 / 待确认拆解 / 等待下一步 / 待人工介入 / 自动通过 / 已合并 / 失败等）和关键字（标题 / Run ID / 仓库 / Jira 单号）筛选。
- **「待我介入」红点计数**：头部 Badge 与警示条汇总以下状态：
  - `WAITING_HUMAN`
  - `WAITING_DECOMPOSE_CONFIRM`
  - `WAITING_NEXT_STEP`
  - 任一 Step 的 `metrics.orca_waiting_on_human === true`（Orca Worker 等待人工回复）
- **任务详情**：点击流水线后调用 `GET /api/v1/runs/{run_id}` 展示当前状态、当前/下一阶段、迭代、风险分、耗时、Orca 会话信息（Dispatch ID / Orca Run ID / Worker 状态 / 等待原因与待确认问题）、阶段状态表，以及最新 Step 的最近日志预览（`GET /api/v1/runs/{run_id}/steps/{step_id}/logs`，取末尾 25 行）。
- **打开完整 Web 看板**：通过 `shell.openExternal` 在默认浏览器打开 `http://127.0.0.1:8000/runs/<run_id>`（后端地址可在面板中配置）。
- **连接设置**：可在面板内配置后端地址（默认 `http://127.0.0.1:8000`）与 API Token；后端地址同时声明在 Orca Settings → Plugins → ai-dev-flow 中（`contributes.settings.backendUrl`）。

## 目录结构

```text
orca-plugin/
├── orca-plugin.json      # Orca 插件 Manifest（manifestVersion 2 / trusted-worker / components 面板）
├── tsconfig.json         # 继承 .orca/types/tsconfig.json（由 orca plugin types 生成）
├── src/
│   ├── protocol.ts       # Panel <-> Worker 请求/响应契约（类型声明）
│   ├── worker.ts         # Node Worker：用 fetch + X-API-Token 访问本地后端，配置校验与 Secrets 存取
│   ├── panel.tsx         # components 面板 UI（Orca 组件库，无 DOM/React 依赖）
│   ├── panel.check.ts    # orca plugin check 场景（empty / busy / no_token）
│   ├── panel.test.tsx    # 面板测试（orca/testing）
│   └── worker.test.ts    # Worker 测试（mockHost + stub fetch）
└── .orca/                # orca plugin types 生成的类型，已被 .gitignore 忽略
```

## 安装与开发加载

> 本插件为 `trusted-worker`，会在 Orca 主机的独立 Node.js 进程中执行代码（可访问本机网络与文件），首次加载需要用户确认授权（`--approve <fingerprint>`）。请只加载你信任的代码，不要替用户自动批准。

```bash
# 1. 校验 Manifest 与文件（离线，不执行插件代码）
orca plugin validate ./orca-plugin

# 2. 生成编辑器类型（可选，也可由 dev load 自动刷新）
orca plugin types ./orca-plugin

# 3. 单元测试与面板渲染检查
orca plugin test ./orca-plugin
orca plugin check ./orca-plugin

# 4. 以开发模式加载到 Orca（首次会提示 approval_required 与 fingerprint）
orca plugin dev load ./orca-plugin
# 按上一条输出给出的命令批准：orca plugin dev load ./orca-plugin --approve <fingerprint>
# 或持续监听改动与日志：
orca plugin dev watch ./orca-plugin

# 5. 在右侧边栏打开面板
orca plugin open local.ai-dev-flow --panel ai-dev-flow
```

卸载开发目录：

```bash
orca plugin dev unload ./orca-plugin
```

## 配置后端地址与 API Token

后端启动时会在 `data/.api_token` 写入随机 Token（权限 `0o600`），并可通过 `AI_DEV_FLOW_API_TOKEN` 固定。插件请求必须携带 `X-API-Token` 头。

1. 打开 Orca 右侧边栏的 **ai-dev-flow** 面板，点击右上角齿轮图标「连接设置」。
2. **后端地址**：默认 `http://127.0.0.1:8000`；如后端运行在其它端口，修改后保存（也可在 Orca Settings → Plugins → ai-dev-flow 修改）。
3. **API Token**：
   - 读取当前后端 Token：`cat <repo>/data/.api_token`（或查看启动日志）。
   - 粘贴到面板「API Token」输入框并点击「保存连接设置」，Token 会保存到插件自己的 Orca 加密 Secrets（`secrets:own`）中，而不是明文设置。
   - 也可不保存 Token，改用环境变量 `AI_DEV_FLOW_API_TOKEN`（插件 Worker 进程可读取）。
4. 保存后会立即刷新流水线列表；后端重启导致 Token 轮换时，会提示 `UNAUTHORIZED`，重新粘贴新 Token 即可。

## 安全说明（与后端安全策略的关系）

- 插件 Worker 运行在 Orca 的 Node.js 进程里，直接通过 `fetch` 访问 `http://127.0.0.1:8000`，请求带 `X-API-Token`，**不携带浏览器 `Origin`**，`Host` 为 `127.0.0.1` / `localhost`，与现有 `backend/app/security.py` 的 Host / Origin / Content-Type / Token 校验完全兼容。
- 因此**无需放宽后端 CORS/Origin 策略**，也没有为插件新增任何白名单或绕过逻辑；请求仍受本地 Host 校验、Token 鉴权与本地访问限制保护。
- 后端地址仅允许 `http://` / `https://`，拒绝包含用户名/密码、查询参数或片段的 URL；API Token 只存于 Orca Secrets 或环境变量，不写入插件日志或设置文件。
- 插件只调用只读接口（流水线列表、详情、日志）与 `shell.openExternal`，不会自动执行流水线动作或改写后端数据。

## 常见问题

- **提示「未配置 API Token」**：在面板「连接设置」粘贴 `data/.api_token` 内容，或设置 `AI_DEV_FLOW_API_TOKEN` 后重启/重载插件（`orca plugin restart local.ai-dev-flow`）。
- **提示 `UNAUTHORIZED`**：后端重启后 Token 会重新生成（除非设置了 `AI_DEV_FLOW_API_TOKEN`），请重新复制 `data/.api_token`。
- **无法连接后端**：确认 ai-dev-flow 后端已启动（`./scripts/dev.sh` 或 `uvicorn app.main:app --port 8000`），且后端地址与端口一致。
- **`orca plugin check` 或 `test` 失败**：先运行 `orca plugin validate ./orca-plugin`，再查看 `orca plugin logs local.ai-dev-flow`（已加载开发插件时）。
