export type RunStatus =
  | "QUEUED"
  | "RUNNING"
  | "WAITING_DECOMPOSE_CONFIRM"
  | "WAITING_NEXT_STEP"
  | "WAITING_HUMAN"
  | "AUTO_PASSED"
  | "MERGED"
  | "REJECTED"
  | "FAILED"
  | "CANCELLED";

export type RunStage =
  | "fetch_input"
  | "decompose"
  | "implement"
  | "verify_diff"
  | "review"
  | "gate_eval";

export type AgentStage = "decompose" | "implement" | "review";

export type StepStatus =
  | "PENDING"
  | "RUNNING"
  | "SUCCEEDED"
  | "FAILED"
  | "CANCELLED"
  | "SKIPPED";

export type StreamType = "stdout" | "stderr" | "system";

export type AdapterType = "cli" | "openai_api" | "orca";

export type ExecutionMode = "step_by_step" | "pause_after_decompose" | "auto";

export type ActionType =
  | "approve_decompose"
  | "refine_decompose"
  | "approve_merge"
  | "request_changes"
  | "reject"
  | "proceed_next";

export interface StageAgents {
  decompose?: string;
  implement?: string;
  review?: string;
}

export interface OrcaCommandRecord {
  argv: string[];
  returncode: number;
  timed_out: boolean;
  ok: boolean;
  error: string | null;
  stdout: string;
  stderr: string;
  payload?: unknown;
}

export interface OrcaSessionInfo {
  step_id: string | null;
  stage: string | null;
  step_status: string | null;
  dispatch_id: string;
  task_id: string | null;
  run_id: string | null;
  workspace: string | null;
  environment: string | null;
  worker_state: string | null;
  worker_stage: string | null;
  waiting_on_human: boolean;
  wait_reason: string | null;
  wait_question: string | null;
  wait_message_id?: string | null;
  terminal_handle: string | null;
}

export interface OrcaOpenResponse {
  run_id: string;
  ok: boolean;
  mode: "worktree" | "diff" | string;
  environment: string;
  worktree_path: string;
  file?: string | null;
  degraded: boolean;
  attempts: OrcaCommandRecord[];
  result: OrcaCommandRecord;
  command?: string[];
}

export interface OrcaSendResponse {
  run_id: string;
  step_id: string;
  human_action_id?: number;
  ok: boolean;
  method: "send" | "reply" | string;
  dispatch_id: string | null;
  task_id?: string | null;
  environment: string;
  subject: string;
  message_type: string;
  reply_id?: string | null;
  reply_fallback?: boolean;
  degraded?: boolean;
  attempts: OrcaCommandRecord[];
  result: OrcaCommandRecord;
  command?: string[];
}

export interface OrcaOpenStepResponse {
  run_id: string;
  step_id: string;
  dispatch_id?: string | null;
  worker_show?: OrcaCommandRecord | null;
  ok: boolean;
  degraded: boolean;
  focused_terminal: boolean;
  terminal_handle?: string | null;
  mode: string;
  environment: string;
  worktree_path?: string | null;
  file?: string | null;
  attempts: OrcaCommandRecord[];
  result: OrcaCommandRecord;
  command?: string[];
  fallback_reason?: string;
}

export interface RunSummary {
  id: string;
  source_type: "jira" | "manual";
  source_key: string | null;
  title: string;
  repo_id: string;
  base_branch: string;
  feature_branch: string | null;
  status: RunStatus;
  current_stage: RunStage | null;
  execution_mode: ExecutionMode;
  group_id?: string | null;
  next_stage: RunStage | null;
  iteration: number;
  risk_score: number | null;
  stage_agents: StageAgents;
  duration_ms: number | null;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
  orca_session?: OrcaSessionInfo | null;
  orca_waiting_on_human?: boolean;
}

export interface StepMetrics {
  duration_ms?: number;
  exit_code?: number;
  tokens?: number | null;
  files_changed?: number;
  changed_lines?: number;
  // Phase 2.3 Orca 会话实时元数据（由 OrcaAdapter 与 Orchestrator 持续写入）
  dispatch_id?: string;
  task_id?: string;
  run_id?: string;
  workspace?: string;
  orca_dispatch_id?: string;
  orca_task_id?: string;
  orca_run_id?: string;
  orca_workspace?: string;
  orca_environment?: string;
  orca_worker_state?: string;
  orca_worker_stage?: string;
  orca_waiting_on_human?: boolean;
  orca_wait_reason?: string | null;
  orca_wait_question?: string | null;
  orca_wait_message_id?: string | null;
  orca_terminal_handle?: string | null;
  [key: string]: unknown;
}

export interface StepSummary {
  id: string;
  stage: RunStage;
  iteration: number;
  attempt: number;
  agent_profile_id: string | null;
  status: StepStatus;
  metrics: StepMetrics | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface HumanAction {
  id: number;
  iteration: number;
  action: ActionType | string;
  comment: string | null;
  payload: Record<string, unknown> | null;
  created_at: string;
}

export interface GateRule {
  key: string;
  label: string;
  triggered: boolean;
  value?: unknown;
  threshold?: unknown;
  message: string;
  type?: "hard" | "soft";
}

export interface MergeResult {
  strategy: string;
  commit_hash: string;
  base_branch?: string;
  base_head_before?: string;
  [key: string]: unknown;
}

export interface GateDecision {
  passed: boolean;
  decision: string;
  risk_score: number;
  risk_threshold: number;
  hard_gates: GateRule[];
  soft_rules: GateRule[];
  hits: GateRule[];
  summary: string;
  status?: string;
  merge?: MergeResult;
  merge_error?: string;
  merge_conflict_files?: string[];
  merge_dirty_files?: string[];
}

export interface MyJiraIssue {
  source_type: "jira";
  source_key: string;
  project: string;
  title: string;
  issue_type: string;
  status: string;
  priority: string;
  assignee: string;
  fix_versions: string[];
  updated: string;
}

export interface MyJiraIssuesResponse {
  me: string;
  total: number;
  jql: string;
  items: MyJiraIssue[];
}

export interface RequirementSpec {
  source_type: "jira" | "manual" | string;
  source_key: string | null;
  title: string;
  description: string;
  acceptance_criteria?: string[];
  comments: string[];
  metadata: Record<string, unknown>;
}

export interface RunGroupSibling {
  id: string;
  repo_id: string;
  status: RunStatus;
  current_stage: RunStage | null;
  risk_score: number | null;
}

export interface RunGroupBrief {
  id: string;
  title: string;
  source_type?: string;
  source_key?: string | null;
  runs: RunGroupSibling[];
}

export interface RunGroupSummary {
  total: number;
  running: number;
  waiting: number;
  merged: number;
  failed: number;
  completed: number;
  overall_status: string;
}

export interface RunGroup {
  id: string;
  title: string;
  source_type: "jira" | "manual" | string;
  source_key: string | null;
  description: string | null;
  created_at: string;
  updated_at: string;
  runs: RunSummary[];
  summary: RunGroupSummary;
}

export interface RunGroupCreatePayload {
  source_type: "jira" | "manual";
  source_key?: string;
  title?: string;
  description?: string;
  execution_mode?: ExecutionMode;
  pause_after_decompose?: boolean;
  auto_merge?: boolean | null;
  risk_threshold?: number | null;
  repos: Array<{
    repo_id: string;
    base_branch?: string;
    stage_agents?: StageAgents;
  }>;
}

export interface RunDetail extends RunSummary {
  worktree_path: string | null;
  auto_merge: boolean;
  pause_after_decompose: boolean;
  risk_threshold: number | null;
  input_spec: RequirementSpec | null;
  steps: StepSummary[];
  human_actions: HumanAction[];
  latest_decompose?: DecomposeResult | null;
  decompose_qa?: DecomposeQAView | null;
  latest_gate: GateDecision | null;
  group?: RunGroupBrief | null;
  error_message: string | null;
}

export interface Subtask {
  id?: string | null;
  title: string;
  description?: string;
  files?: string[];
}

export type QuestionCategory =
  | "internal_tech"
  | "external_contract"
  | "business_rule"
  | "general";

export type QuestionAnswerStatus =
  | "pending"
  | "confirmed"
  | "adopt_recommended"
  | "deferred";

export interface DecomposeQuestionItem {
  id: string;
  question: string;
  category: QuestionCategory;
  blocking: boolean;
  recommended_answer: string;
  owner: string;
}

export interface DecomposeResult {
  summary: string;
  subtasks: Subtask[];
  affected_files: string[];
  acceptance_criteria: string[];
  open_questions?: string[];
  question_items?: DecomposeQuestionItem[];
  risks: string[];
}

export interface DecomposeQAItem {
  id: string;
  question: string;
  category: QuestionCategory;
  blocking: boolean;
  recommended_answer: string;
  owner: string;
  status: QuestionAnswerStatus;
  answer: string;
  updated_at: string | null;
}

export interface DecomposeQAStats {
  total: number;
  pending: number;
  confirmed: number;
  adopt_recommended: number;
  deferred: number;
  blocking_pending: number;
}

export interface DecomposeQAView {
  step_id: string | null;
  items: DecomposeQAItem[];
  stats: DecomposeQAStats;
}

export interface QuestionAnswerInput {
  question_id: string;
  status: QuestionAnswerStatus;
  answer: string;
}

export interface ReviewQuestion {
  id: string;
  severity: string;
  category?: string;
  file?: string;
  line?: number | null;
  title: string;
  detail?: string;
  suggestion?: string;
}

export interface ChecklistItemResult {
  item: string;
  status: "pass" | "warn" | "fail" | "na" | string;
  note: string;
}

export interface ReviewReport {
  summary: string;
  risk_score: number;
  requirement_coverage: string;
  questions: ReviewQuestion[];
  test_gaps: string[];
  recommendation: string;
  checklist_results?: ChecklistItemResult[];
}

export interface VerifyCommandResult {
  command: string;
  exit_code: number;
  duration_ms: number;
}

export interface VerifyResult {
  exit_code: number;
  commands: VerifyCommandResult[];
  duration_ms: number;
  timed_out?: boolean;
  cancelled?: boolean;
  diff_summary?: Record<string, unknown>;
}

export interface CommitInfo {
  hash: string;
  message: string;
  author: string;
  committed_at: string;
}

export interface DiffFile {
  path: string;
  status: string;
  insertions: number;
  deletions: number;
  is_sensitive: boolean;
  patch: string;
}

export interface DiffSummary {
  files_changed: number;
  insertions: number;
  deletions: number;
  changed_lines?: number;
  sensitive_hits: string[];
}

export interface DiffResponse {
  base_branch: string;
  feature_branch: string | null;
  commits: CommitInfo[];
  summary: DiffSummary;
  files: DiffFile[];
}

export interface ArtifactResponse<T> {
  iteration: number;
  step_id: string;
  content: T;
}

export interface LogLine {
  seq: number;
  ts: string;
  stream: StreamType;
  level: string;
  text: string;
}

export interface LogsResponse {
  step_id: string;
  step_status: StepStatus;
  next_seq: number;
  has_more: boolean;
  lines: LogLine[];
}

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface AgentProfile {
  id: string;
  name: string;
  adapter_type: AdapterType;
  supported_stages: AgentStage[];
  config: Record<string, unknown>;
  enabled: boolean;
  updated_at?: string;
}

export interface RepoConfig {
  id: string;
  name: string;
  local_path: string;
  default_base_branch: string;
  verify_commands: string[];
  sensitive_paths: string[];
  env: Record<string, string>;
  timeout_sec?: number;
  repo_guidelines?: string;
  review_checklist?: string[];
  updated_at?: string;
}

export interface GateSettings {
  risk_score_threshold: number;
  max_changed_files: number;
  max_changed_lines: number;
  max_questions: number;
  block_severities: string[];
  default_auto_merge: boolean;
}

export interface SmtpSettings {
  enabled: boolean;
  host: string;
  port: number;
  username: string;
  password_env: string;
  to: string[];
  password?: string;
}

export interface WorkflowSettings {
  default_execution_mode: ExecutionMode;
}

export interface PromptTemplatesSettings {
  global_guidelines: string;
  global_review_checklist: string[];
}

export interface Settings {
  workflow: WorkflowSettings;
  prompt_templates: PromptTemplatesSettings;
  default_stage_agents: Record<AgentStage, string>;
  gate: GateSettings;
  notifications: {
    macos_desktop: { enabled: boolean };
    smtp: SmtpSettings;
    webhook: { enabled: boolean; url: string };
  };
  jira: {
    base_url: string;
    no_proxy_hosts: string[];
    credential_source: "rbw" | "env";
    rbw_entry: string;
    me?: string;
  };
  [key: string]: unknown;
}

export interface CreateRunPayload {
  source_type: "jira" | "manual";
  source_key?: string;
  title?: string;
  description?: string;
  repo_id: string;
  base_branch?: string;
  stage_agents?: StageAgents;
  pause_after_decompose?: boolean;
  execution_mode?: ExecutionMode;
  auto_merge?: boolean | null;
  risk_threshold?: number | null;
}

export interface ActionPayload {
  action: ActionType;
  comment?: string;
  edited_decompose?: Record<string, unknown>;
  override_implement_agent?: string;
  merge_strategy?: "no_ff" | "squash";
  override_agent?: string;
  extra_instruction?: string;
  run_remaining_auto?: boolean;
  qa_answers?: QuestionAnswerInput[];
}

export interface RetryStepPayload {
  agent_profile_id?: string;
  extra_instruction?: string;
}

export interface RetryStepResponse {
  run_id: string;
  step_id: string;
  step: StepSummary;
  run: RunSummary;
  status: string;
  iteration: number;
  current_stage: string;
}

export interface TestProfileResult {
  ok: boolean;
  adapter_type: string;
  message: string;
  command?: string;
  status_code?: number;
}


export interface RiskBucket {
  label: string;
  min: number;
  max: number;
  count: number;
}

export interface QualityTrendItem {
  run_id: string;
  title: string;
  repo_id: string;
  risk_score: number | null;
  status: RunStatus | string;
  iterations: number;
  had_changes_requested: boolean;
  created_at: string | null;
}

export interface QualityRepoSummary {
  repo_id: string;
  total: number;
  avg_risk_score: number | null;
  reject_or_rework_rate: number;
  merged_count: number;
}

export interface QualityAnalytics {
  summary: {
    total_runs: number;
    completed_runs: number;
    completed_or_merged?: number;
    merged_runs: number;
    auto_passed_runs: number;
    failed_runs: number;
    waiting_human_runs: number;
    active_runs: number;
  };
  risk_score: {
    sample_count: number;
    avg: number | null;
    median: number | null;
    buckets: RiskBucket[];
  };
  quality: {
    request_changes_count: number;
    request_changes_rate: number;
    auto_pass_count: number;
    auto_pass_rate: number;
    rework_after_first_pass_count: number;
    avg_iterations: number;
  };
  trend: QualityTrendItem[];
  by_repo: QualityRepoSummary[];
  threshold: number;
  filters: { repo_id: string | null; limit: number };
}
