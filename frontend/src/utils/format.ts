import type {
  AgentStage,
  ExecutionMode,
  QuestionAnswerStatus,
  QuestionCategory,
  RunStage,
  RunStatus,
  StepStatus,
  StepSummary,
} from "../api/types";

export const STAGE_ORDER: RunStage[] = [
  "fetch_input",
  "decompose",
  "implement",
  "verify_diff",
  "review",
  "gate_eval",
];

export const STAGE_LABELS: Record<RunStage, string> = {
  fetch_input: "获取需求",
  decompose: "需求拆解",
  implement: "编码实现",
  verify_diff: "构建验证",
  review: "审查打分",
  gate_eval: "门禁判定",
};

export const STAGE_SHORT: Record<RunStage, string> = {
  fetch_input: "获取",
  decompose: "拆解",
  implement: "实现",
  verify_diff: "验证",
  review: "审查",
  gate_eval: "门禁",
};

export const AGENT_STAGE_LABELS: Record<AgentStage, string> = {
  decompose: "拆解 Agent",
  implement: "实现 Agent",
  review: "审查 Agent",
};

export const AGENT_STAGES: AgentStage[] = ["decompose", "implement", "review"];

export const STAGE_AGENT_MAP: Partial<Record<RunStage, AgentStage>> = {
  decompose: "decompose",
  implement: "implement",
  review: "review",
};

export const STATUS_LABELS: Record<RunStatus, string> = {
  QUEUED: "排队中",
  RUNNING: "运行中",
  WAITING_DECOMPOSE_CONFIRM: "待确认拆解",
  WAITING_NEXT_STEP: "等待下一步",
  WAITING_HUMAN: "待人工介入",
  AUTO_PASSED: "自动通过",
  MERGED: "已合并",
  REJECTED: "已拒绝",
  FAILED: "失败",
  CANCELLED: "已中止",
};

export const STEP_STATUS_LABELS: Record<StepStatus, string> = {
  PENDING: "待执行",
  RUNNING: "执行中",
  SUCCEEDED: "成功",
  FAILED: "失败",
  CANCELLED: "已取消",
  SKIPPED: "已跳过",
};

export const ACTION_LABELS: Record<string, string> = {
  approve_decompose: "确认拆解",
  refine_decompose: "补充答复并重新拆解",
  approve_merge: "批准合并",
  request_changes: "打回重做",
  reject: "拒绝关闭",
  proceed_next: "开始下一步",
  orca_send: "向 Orca Worker 发送指令",
};

export const QUESTION_CATEGORY_LABELS: Record<QuestionCategory, string> = {
  internal_tech: "内部技术",
  external_contract: "外部契约",
  business_rule: "业务拍板",
  general: "一般",
};

export const QUESTION_ANSWER_STATUS_LABELS: Record<
  QuestionAnswerStatus,
  string
> = {
  pending: "待确认",
  confirmed: "已拍板",
  adopt_recommended: "采纳推荐",
  deferred: "暂缓/Mock",
};

export const QUESTION_CATEGORY_TONES: Record<QuestionCategory, string> = {
  internal_tech: "tone-blue",
  external_contract: "tone-violet",
  business_rule: "tone-amber",
  general: "tone-slate",
};

export const QUESTION_STATUS_TONES: Record<QuestionAnswerStatus, string> = {
  pending: "tone-amber",
  confirmed: "tone-green",
  adopt_recommended: "tone-blue",
  deferred: "tone-slate",
};

export const QUESTION_ANSWER_STATUSES: QuestionAnswerStatus[] = [
  "pending",
  "confirmed",
  "adopt_recommended",
  "deferred",
];

export function questionCategoryLabel(category: string): string {
  return (
    QUESTION_CATEGORY_LABELS[category as QuestionCategory] ?? category ?? "一般"
  );
}

export function questionStatusLabel(status: string): string {
  return (
    QUESTION_ANSWER_STATUS_LABELS[status as QuestionAnswerStatus] ??
    status ??
    "待确认"
  );
}

export function questionCategoryTone(category: string): string {
  return (
    QUESTION_CATEGORY_TONES[category as QuestionCategory] ?? "tone-slate"
  );
}

export function questionStatusTone(status: string): string {
  return (
    QUESTION_STATUS_TONES[status as QuestionAnswerStatus] ?? "tone-amber"
  );
}

export const EXECUTION_MODE_LABELS: Record<ExecutionMode, string> = {
  step_by_step: "逐步手动推进",
  pause_after_decompose: "仅拆解后暂停",
  auto: "全程自动",
};

export const EXECUTION_MODE_HINTS: Record<ExecutionMode, string> = {
  step_by_step: "自动完成 01 获取需求后暂停；之后每完成一个阶段都等待人工确认再开始下一步",
  pause_after_decompose: "兼容旧模式：仅在 02 需求拆解完成后暂停，其余阶段自动连续执行",
  auto: "从 01 获取需求连续执行至 06 门禁判定，中途不暂停",
};

export const EXECUTION_MODES: ExecutionMode[] = [
  "step_by_step",
  "pause_after_decompose",
  "auto",
];

export const SEVERITY_ORDER = ["blocker", "high", "medium", "low", "info"];

export const SEVERITY_LABELS: Record<string, string> = {
  blocker: "阻塞",
  high: "高",
  medium: "中",
  low: "低",
  info: "提示",
};

export const ACTIVE_STATUSES: RunStatus[] = [
  "QUEUED",
  "RUNNING",
];

export const TERMINAL_STATUSES: RunStatus[] = ["MERGED", "REJECTED", "CANCELLED"];

export const BUSY_STATUSES: RunStatus[] = ["QUEUED", "RUNNING"];

export function isActiveStatus(status: RunStatus): boolean {
  return ACTIVE_STATUSES.includes(status);
}

export function isTerminalStatus(status: RunStatus): boolean {
  return TERMINAL_STATUSES.includes(status);
}

export function canCancelStatus(status: RunStatus): boolean {
  return !TERMINAL_STATUSES.includes(status);
}

export function canRetryRun(status: RunStatus): boolean {
  return (
    status !== "RUNNING" &&
    status !== "QUEUED"
  );
}

export function executionModeLabel(mode: string | null | undefined): string {
  return EXECUTION_MODE_LABELS[mode as ExecutionMode] ?? mode ?? "—";
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) {
    return "—";
  }
  if (ms < 1000) {
    return `${Math.max(0, Math.round(ms))}ms`;
  }
  if (ms < 60000) {
    return `${(ms / 1000).toFixed(1)}s`;
  }
  const totalSeconds = Math.floor(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) {
    return `${minutes}m ${seconds}s`;
  }
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${minutes % 60}m`;
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}:${pad(date.getSeconds())}`;
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function formatClock(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function shortHash(hash: string | null | undefined): string {
  if (!hash) return "—";
  return hash.slice(0, 7);
}

export function formatJsonShort(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    const text = JSON.stringify(value);
    return text.length > 120 ? `${text.slice(0, 117)}...` : text;
  } catch {
    return String(value);
  }
}

export function riskTone(score: number | null | undefined, threshold = 25): string {
  if (score === null || score === undefined) return "risk-none";
  if (score > Math.max(threshold, 50)) return "risk-high";
  if (score > threshold) return "risk-warning";
  return "risk-low";
}

export function statusLabel(status: string): string {
  return STATUS_LABELS[status as RunStatus] ?? status;
}

export function stageLabel(stage: string): string {
  return STAGE_LABELS[stage as RunStage] ?? stage;
}

export function stepStatusLabel(status: string): string {
  return STEP_STATUS_LABELS[status as StepStatus] ?? status;
}

export function severityLabel(severity: string): string {
  return SEVERITY_LABELS[severity] ?? severity;
}

export function findLatestSteps(
  steps: StepSummary[],
  iteration: number,
): Map<RunStage, StepSummary> {
  const latest = new Map<RunStage, StepSummary>();
  for (const step of steps) {
    if (step.iteration !== iteration) continue;
    const current = latest.get(step.stage);
    if (
      !current ||
      step.attempt > current.attempt ||
      (step.attempt === current.attempt && step.id > current.id)
    ) {
      latest.set(step.stage, step);
    }
  }
  return latest;
}

export function groupStepsByStage(steps: StepSummary[]): Map<RunStage, StepSummary[]> {
  const grouped = new Map<RunStage, StepSummary[]>();
  for (const step of steps) {
    const list = grouped.get(step.stage) ?? [];
    list.push(step);
    grouped.set(step.stage, list);
  }
  return grouped;
}

export function maxIteration(steps: StepSummary[], fallback: number): number {
  let maxValue = fallback;
  for (const step of steps) {
    if (step.iteration > maxValue) maxValue = step.iteration;
  }
  return maxValue;
}
