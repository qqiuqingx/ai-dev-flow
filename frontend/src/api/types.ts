export type RunStatus =
  | "QUEUED"
  | "RUNNING"
  | "WAITING_DECOMPOSE_CONFIRM"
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

export type ActionType =
  | "approve_decompose"
  | "approve_merge"
  | "request_changes"
  | "reject";

export interface StageAgents {
  decompose?: string;
  implement?: string;
  review?: string;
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
  iteration: number;
  risk_score: number | null;
  stage_agents: StageAgents;
  duration_ms: number | null;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

export interface StepMetrics {
  duration_ms?: number;
  exit_code?: number;
  tokens?: number | null;
  files_changed?: number;
  changed_lines?: number;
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

export interface RunDetail extends RunSummary {
  worktree_path: string | null;
  auto_merge: boolean;
  pause_after_decompose: boolean;
  risk_threshold: number | null;
  input_spec: RequirementSpec | null;
  steps: StepSummary[];
  human_actions: HumanAction[];
  latest_gate: GateDecision | null;
  error_message: string | null;
}

export interface Subtask {
  id?: string | null;
  title: string;
  description?: string;
  files?: string[];
}

export interface DecomposeResult {
  summary: string;
  subtasks: Subtask[];
  affected_files: string[];
  acceptance_criteria: string[];
  risks: string[];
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

export interface ReviewReport {
  summary: string;
  risk_score: number;
  requirement_coverage: string;
  questions: ReviewQuestion[];
  test_gaps: string[];
  recommendation: string;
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

export interface Settings {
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
  auto_merge?: boolean | null;
  risk_threshold?: number | null;
}

export interface ActionPayload {
  action: ActionType;
  comment?: string;
  edited_decompose?: Record<string, unknown>;
  override_implement_agent?: string;
  merge_strategy?: "no_ff" | "squash";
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
