# 需求拆解待确认点（Q&A）结构化闭环改造方案

## 1. 背景与痛点

当前 `ai-dev-flow` 在 `WAITING_DECOMPOSE_CONFIRM` 阶段仅支持：
- 只读展示 `open_questions: List[str]` 与 `risks: List[str]`；
- 通过单一 `comment` 文本框提交确认意见后直接进入 `implement` 阶段，或点击 `reject` 关闭任务。

面对复杂需求（例如 `CSP-1219` 产生 16 条 `open_questions`，涉及研发自查、外部契约和业务规则拍板），现有交互存在明显瓶颈：
1. 无法逐条答复并**分批保存草稿**（跨天对接外部确认时，刷新页面即丢失）；
2. 拆解产出缺少问题分类、是否阻塞和推荐方案，人工审阅负担重；
3. 无法在补充答复后**重新拆解收敛方案（Refine Decompose）**，只能硬进编码阶段；
4. 无法一键导出待外部确认清单（Markdown）发给产品、上下游或合作方。

---

## 2. 改造目标与原则

1. **严格向后兼容**：
   - 保留 `DecomposeResult.open_questions: List[str]` 字段语义不变，确保所有既有单测与存量数据库记录（如 `run_20261230_003`）无缝工作；
   - 数据库迁移仅做幂等 `CREATE TABLE IF NOT EXISTS`，不破坏既有表结构和数据。
2. **闭环能力落地**：
   - 结构化问题元数据（分类 / 阻塞标记 / 推荐方案 / 建议确认方）+ 兼容存量纯字符串自动映射；
   - 逐条 Q&A 草稿持久化接口与前端交互面板；
   - 新增 `refine_decompose` 动作，支持带着已确认结论多轮重跑拆解收敛方案；
   - `approve_decompose` 与 `implement` 阶段自动注入已确认的 Q&A 结论；
   - 支持导出外协确认清单（Markdown）并在归档报告中展示确认结果。

---

## 3. 数据模型与存储设计

### 3.1 `DecomposeQuestionItem` 与 `DecomposeResult`（`backend/app/db/models.py`）

新增枚举常量与模型：

```python
QUESTION_CATEGORIES = ("internal_tech", "external_contract", "business_rule", "general")
QUESTION_ANSWER_STATUSES = ("pending", "confirmed", "adopt_recommended", "deferred")
```

```python
class DecomposeQuestionItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = "Q1"
    question: str
    category: str = "general"
    blocking: bool = True
    recommended_answer: str = ""
    owner: str = ""

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, value: Any) -> str:
        text = str(value or "general").strip().lower()
        return text if text in QUESTION_CATEGORIES else "general"

    @field_validator("blocking", mode="before")
    @classmethod
    def _normalize_blocking(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() not in ("false", "0", "no")
        return True if value is None else bool(value)
```

在 `DecomposeResult` 中：
- 保留 `open_questions: List[str] = Field(default_factory=list)`（校验规则与现有行为完全一致，确保 `test_decompose_result_open_questions_and_risks_coercion` 等全部既有单测通过）；
- 新增 `question_items: List[DecomposeQuestionItem] = Field(default_factory=list)`；
- 在 `model_validator(mode="before")` 或 `model_validator(mode="after")` 中做双向兼容同步：
  - 若原始输入仅提供 `open_questions`（纯字符串或对象混合）：解析出 `open_questions: List[str]`（维持既有格式，如含 `suggestion` 则拼接 `（建议：...）`），同时若未显式提供 `question_items`，自动按顺序生成 `Q1..Qn` 的 `question_items`（如果原元素是 dict，保留其中的 `id` / `question` / `category` / `blocking` / `recommended_answer` or `suggestion` / `owner`）；
  - 若原始输入提供了 `question_items` 但未提供 `open_questions`：自动由 `question_items` 派生 `open_questions: List[str]`。

### 3.2 新增表 `decompose_question_answers`（`backend/app/db/database.py`）

在 `SCHEMA_STATEMENTS` 中新增：

```sql
CREATE TABLE IF NOT EXISTS decompose_question_answers (
    run_id TEXT NOT NULL REFERENCES runs(id),
    step_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    question_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    answer TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, step_id, question_id)
)
```

在 `Database` 类中提供 CRUD 方法：
- `list_decompose_qa(run_id: str, step_id: Optional[str] = None) -> List[Dict[str, Any]]`
- `upsert_decompose_qa(run_id: str, step_id: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]`

### 3.3 统一 Q&A 视图组装（`backend/app/db/serializers.py`）

新增辅助函数 `build_decompose_qa_view(db, run_id, decompose_step=None)`：
- 定位目标 `decompose` step（默认 `db.find_latest_step(run_id, "decompose")`）；
- 从 `output_json` 提取 `question_items`；若存量数据无 `question_items`，则从 `open_questions` 自动映射 `Q1..Qn`（`category="general"`, `blocking=True`, `recommended_answer=""`, `owner=""`）；
- 与 `decompose_question_answers` 中该 `(run_id, step_id)` 的已保存记录按 `question_id` 合并；
- 返回：
  ```json
  {
    "step_id": "step_0012",
    "items": [
      {
        "id": "Q1",
        "question": "...",
        "category": "external_contract",
        "blocking": true,
        "recommended_answer": "...",
        "owner": "音乐总线",
        "status": "pending",
        "answer": "",
        "updated_at": null
      }
    ],
    "stats": {
      "total": 16,
      "pending": 16,
      "confirmed": 0,
      "adopt_recommended": 0,
      "deferred": 0,
      "blocking_pending": 16
    }
  }
  ```
- 在 `serialize_run_detail` 中挂出 `"decompose_qa": build_decompose_qa_view(db, row["id"], decompose_step)`。

---

## 4. API 与编排器设计

### 4.1 API 请求模型（`backend/app/db/models.py`）

- `ACTION_TYPES` 新增 `"refine_decompose"`；
- 新增：
  ```python
  class QuestionAnswerInput(BaseModel):
      model_config = ConfigDict(extra="ignore")

      question_id: str = Field(min_length=1, max_length=64)
      status: str = "pending"
      answer: str = Field(default="", max_length=4000)

  class SaveDecomposeQARequest(BaseModel):
      model_config = ConfigDict(extra="ignore")

      step_id: Optional[str] = None
      answers: List[QuestionAnswerInput] = Field(default_factory=list)
  ```
- `ActionRequest` 新增可选字段：
  ```python
  qa_answers: Optional[List[QuestionAnswerInput]] = None
  ```

### 4.2 新增路由（`backend/app/api/runs.py` 或 `backend/app/api/actions.py`）

1. **`PUT /api/v1/runs/{run_id}/decompose-qa`**
   - 校验 Run 存在；校验状态为 `WAITING_DECOMPOSE_CONFIRM`（否则返回 `409 CONFLICT`）；
   - 校验 `step_id`（若未传则取最新 `decompose` step；若不存在返回 `404`）；
   - 校验每条 `status` 属于 `QUESTION_ANSWER_STATUSES`（否则返回 `422 VALIDATION_ERROR`）；
   - 校验 `question_id` 存在于当前拆解的 `question_items`（或允许更新已有问题并回填 `question_text`）；
   - 落库后更新 `runs.updated_at`，返回最新 `decompose_qa` 视图。

2. **`GET /api/v1/runs/{run_id}/decompose-qa/export`**
   - Query 参数：`only_pending: bool = True`，`category: Optional[str] = None`；
   - 生成结构化 Markdown 外协确认清单（包含需求标题、Jira 单号、Run ID、按分类分组的待确认项、建议确认方、AI 推荐方案及空白答复模板）；
   - 返回 `{"markdown": "...", "count": N, "step_id": "..."}`。

### 4.3 编排器逻辑（`backend/app/engine/orchestrator.py`）

1. **`apply_action` 扩展**：
   - `allowed_statuses["refine_decompose"] = ["WAITING_DECOMPOSE_CONFIRM"]`；
   - 接收 `qa_answers` 并传递给 `_action_approve_decompose` 与 `_action_refine_decompose`；
   - 封装公共方法 `_save_qa_answers(run_id, step_id, qa_answers)`（供 `PUT /decompose-qa` 与 action 复用）及 `_format_qa_resolutions(run_id)`（汇总本轮及历史 `refine_decompose` 已确认的 Q&A 结论，按 `confirmed` / `adopt_recommended` / `deferred` 清晰标注）。

2. **`_action_refine_decompose` 实现**：
   - 若传了 `qa_answers`，先保存至当前最新 `decompose` step；
   - 收集当前最新 `decompose` step 的所有非 `pending`（或 `answer` 非空）答复，结合 `comment` / `extra_instruction`；
   - 若没有任何有效答复且 `comment` 与 `extra_instruction` 均为空，返回 `422 VALIDATION_ERROR`（提示至少答复一个待确认点或填写补充说明）；
   - 若传了 `override_agent`，校验该 Agent Profile 启用且支持 `decompose` 阶段，更新 `stage_agents["decompose"]`；
   - 写入 `human_actions`：`action="refine_decompose"`，`comment=comment`，`payload={"from_step_id": ..., "qa_resolutions": [...], "override_agent": ..., "extra_instruction": ...}`；
   - 预创建下一个 `attempt` 的 `decompose` step（同 `iteration`，`status="PENDING"`），将 `run` 状态设为 `RUNNING`、`current_stage="decompose"`，调用 `self.submit(run_id, start_stage="decompose", iteration=iteration, extra_instruction=extra_instruction, agent_override=resolved_override, precreated_step_id=new_step_id)`；
   - 跑完后因无 `approve_decompose` 记录，自动再次停留在 `WAITING_DECOMPOSE_CONFIRM`。

3. **`_stage_decompose` 增强**：
   - 检查本轮是否已有历史 `refine_decompose` 动作（即本次是收敛重拆）：
     - 若存在，读取上一次已成功的 `decompose` step 产物作为 `previous_decompose`，并汇总本轮历次 `refine_decompose` 的已确认 Q&A 结论与人工补充意见作为 `qa_resolutions` 传给 `build_decompose_prompt`。

4. **`_action_approve_decompose` 与 `_stage_implement` 增强**：
   - `_action_approve_decompose` 若收到 `qa_answers`，先保存至当前最新 `decompose` step，并在 `human_actions.payload` 中记录已确认的 `qa_resolutions` 快照；
   - `_stage_implement` 在构造 `build_implement_prompt` 时，将已确认的 Q&A 结论（去重汇总历史 `refine_decompose` 与当前 `approve_decompose` 对应的非 `pending` 问答）合并传入 `decompose_comments`（或独立区块），确保编码 Agent 严格遵循所有拍板结论。

---

## 5. Prompt 与归档报告更新

### 5.1 `backend/app/prompts/templates.py`
- 更新 `DECOMPOSE_SCHEMA_HINT`：增加 `question_items` 字段说明（含 `id`, `question`, `category`, `blocking`, `recommended_answer`, `owner`），同时保留 `open_questions` 说明；
- `build_decompose_prompt` 新增可选参数 `previous_decompose: Optional[Dict[str, Any]] = None`、`qa_resolutions: Optional[List[str]] = None`：
  - 当传入时，追加「上一轮拆解结果」与「人工已确认的答复与收敛要求」区块，明确指示 Agent：
    1. 严格采纳已拍板（`confirmed`）、采纳推荐（`adopt_recommended`）和暂缓/Mock（`deferred`）结论，更新 `summary` / `subtasks` / `affected_files` / `acceptance_criteria`；
    2. 从新一轮 `open_questions` 和 `question_items` 中移除已解决的问题，仅保留仍需确认的剩余问题或新发现的关键疑问。

### 5.2 `backend/app/engine/report_builder.py`
- `build_run_markdown` 在展示「待人工确认点」时：
  - 若 `detail.get("decompose_qa")` 存在且任一条目已有非 `pending` 状态或非空 `answer`，则渲染为结构化 Markdown 表格（列：`ID | 分类 | 阻塞 | 问题 | 状态 | 确认结论`）；
  - 否则保留原有无序列表格式（保持既有报告测试完全兼容）。

---

## 6. 前端改造设计

### 6.1 类型与 API（`frontend/src/api/types.ts`, `frontend/src/api/client.ts`, `frontend/src/utils/format.ts`）
- 新增类型：`QuestionCategory`、`QuestionAnswerStatus`、`DecomposeQAItem`、`DecomposeQAStats`、`DecomposeQAView`、`QuestionAnswerInput`；
- `ActionType` 新增 `"refine_decompose"`；`ActionPayload` 新增 `qa_answers?: QuestionAnswerInput[]`；
- `RunDetail` 新增 `decompose_qa?: DecomposeQAView | null`；
- `client.ts` 新增 `saveDecomposeQA(runId, payload)` 与 `exportDecomposeQA(runId, params)`；
- `format.ts` 新增 `refine_decompose: "补充答复并重新拆解"`、分类中文标签、状态中文标签与颜色样式映射。

### 6.2 新增组件 `frontend/src/components/DecomposeQAPanel.tsx`
- 接收 `runId`、`qaView`、`readonly`、`value`（受控本地编辑态）、`onChange`、`onSaveDraft`、`savingDraft`、`lastSavedAt`、`dirty`；
- 功能点：
  1. **顶部工具条**：显示完成进度（`已处理 X/N`、`阻塞待确认 M`）、分类/状态筛选（全部 / 待确认 / 内部技术 / 外部契约 / 业务拍板）；
  2. **快捷按钮**（非只读态）：
     - 「一键采纳推荐」：将所有 `pending` 且含 `recommended_answer` 的项批量设为 `adopt_recommended` 并填入推荐内容；
     - 「复制待确认清单」：调用 `exportDecomposeQA` 复制 Markdown 到剪贴板并提示成功；
     - 「保存草稿」：调用 `PUT /decompose-qa` 落库，同时支持编辑后防抖自动保存（或在失焦/按钮点击保存，显示清晰状态：`有未保存修改` / `保存中…` / `已保存`）；
  3. **逐条问题卡片**：
     - 标题行：`Q编号` + 分类标签 + `阻塞`/`非阻塞` 标签 + `建议确认方`（如有）+ 问题正文；
     - 若存在 `recommended_answer`：展示「AI 推荐方案」提示条与「采纳」按钮；
     - 交互行：4 态按钮组（待确认 / 已拍板 / 采纳推荐 / 暂缓Mock）+ 答复输入框（切换到 `adopt_recommended` 且当前答复为空时自动填入推荐内容，仍可手动修改）。

### 6.3 升级 `frontend/src/components/DecomposeConfirmBar.tsx`
- 将 `openQuestions` 区域替换为全宽交互式 `DecomposeQAPanel`（当存在待确认点时）；`risks` 保留醒目提示区（可折叠，默认展开精简预览或完整展示，避免与长 Q&A 列表左右失衡）；
- 底部操作栏：
  - 新增「**带着答复重新拆解**」按钮（并支持选择 `decompose` Agent 下拉框，或与实现 Agent 选择并列清晰标注）；
  - 保留「**确认并开始 03 编码实现**」「**确认并后续自动跑完**」「**拒绝关闭**」；
  - 点击「确认并开始 03 编码实现」/「确认并后续自动跑完」时：
    - 若存在 `blocking` 且仍为 `pending` 的问题，通过 `window.confirm` 友好提示「仍有 N 条阻塞待确认点未答复，确认跳过并直接进入编码实现吗？」；
    - 提交时始终把当前最新 `qa_answers` 随 `approve_decompose` 一并发送，确保未点“保存草稿”也不会丢失修改。

### 6.4 同步更新 `frontend/src/components/DecomposeTab.tsx` 与 `frontend/src/styles.css`
- `DecomposeTab.tsx`：在已确认/历史状态下，使用只读模式的 `DecomposeQAPanel` 展示每条问题的分类、状态与最终确认结论；
- `styles.css`：新增 Q&A 面板、筛选标签、状态切换按钮、推荐方案提示条与草稿状态指示器的样式，保持与现有界面设计语言一致。

---

## 7. 验证清单

1. **后端测试**：
   - 新增 `backend/tests/test_decompose_qa.py`，覆盖：
     - `DecomposeResult` 存量字符串 / 混合对象 / 新 `question_items` 解析与双向兼容；
     - `PUT /api/v1/runs/{id}/decompose-qa` 草稿保存、状态更新、非法参数校验与 `GET /runs/{id}` 回显；
     - `GET /api/v1/runs/{id}/decompose-qa/export` Markdown 导出与筛选；
     - `refine_decompose` 动作：空答复校验、携带 Q&A 重跑 `decompose`、验证 Prompt 注入上一轮拆解与已确认结论、完成后重新停在 `WAITING_DECOMPOSE_CONFIRM`；
     - `approve_decompose` 携带 Q&A 后进入 `implement`，验证 `implement` Prompt 注入结构化答复；
     - 归档报告包含结构化 Q&A 结论表格；
   - 运行 `cd backend && .venv/bin/pytest -q`，全量测试必须 100% 通过。
2. **前端构建**：
   - 运行 `cd frontend && npm run build`（含 TypeScript 类型检查），必须零错误通过。
3. **存量数据兼容检查**：
   - 验证在当前 `data/app.db` 上调用 `init_schema()` 与 `serialize_run_detail` 读取 `run_20261230_003` 不报错且正确生成 16 条 `decompose_qa.items`。
