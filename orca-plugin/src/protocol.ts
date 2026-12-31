// Panel <-> worker contract, declared once and shared by src/panel.tsx and src/worker.ts.
export {}

export interface OrcaSessionBrief {
  step_id?: string | null
  stage?: string | null
  dispatch_id?: string
  task_id?: string | null
  run_id?: string | null
  workspace?: string | null
  environment?: string | null
  worker_state?: string | null
  worker_stage?: string | null
  waiting_on_human?: boolean
  wait_reason?: string | null
  wait_question?: string | null
  terminal_handle?: string | null
}

export interface RunSummaryItem {
  id: string
  title: string
  source_type?: string
  source_key?: string | null
  repo_id?: string
  base_branch?: string
  feature_branch?: string | null
  status: string
  current_stage?: string | null
  next_stage?: string | null
  iteration?: number
  risk_score?: number | null
  execution_mode?: string
  duration_ms?: number | null
  created_at?: string
  updated_at?: string
  orca_waiting_on_human?: boolean
  orca_session?: OrcaSessionBrief | null
  needs_attention?: boolean
}

export interface StepItem {
  id: string
  stage: string
  iteration?: number
  attempt?: number
  agent_profile_id?: string | null
  status: string
  metrics?: Record<string, unknown> | null
  error_message?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export interface LogLineItem {
  seq: number
  ts?: string
  stream?: string
  level?: string
  text: string
}

export interface RunDetailData extends RunSummaryItem {
  worktree_path?: string | null
  auto_merge?: boolean
  steps?: StepItem[]
  error_message?: string | null
  human_actions?: {
    id: number
    iteration: number
    action: string
    comment?: string | null
    created_at?: string
  }[]
}

export interface RunsListResult {
  ok: boolean
  code?: string
  error?: string | null
  backendUrl?: string
  hasToken?: boolean
  tokenSource?: string
  needsAttentionCount?: number
  total?: number
  runs?: RunSummaryItem[]
}

export interface RunDetailResult {
  ok: boolean
  code?: string
  error?: string | null
  log_error?: string | null
  run?: RunDetailData
  logs?: {
    step_id?: string | null
    step_status?: string | null
    lines?: LogLineItem[]
  } | null
}

export interface ConfigState {
  ok: boolean
  code?: string
  error?: string | null
  backendUrl: string
  hasToken: boolean
  tokenSource: string
  secretsProtection?: string
}

export interface SaveConfigInput {
  backendUrl?: string
  apiToken?: string
  clearToken?: boolean
}

declare module 'orca' {
  interface PluginRequests {
    /** Lists runs (with needs-attention aggregation) from the ai-dev-flow backend. */
    'runs.list': {
      input: { statuses?: string[]; keyword?: string } | undefined
      output: RunsListResult
    }
    /** Reads one run detail plus a recent log preview of its latest step. */
    'run.detail': {
      input: { runId: string }
      output: RunDetailResult
    }
    /** Reads the effective backend URL and whether an API token is configured. */
    'config.get': {
      output: ConfigState
    }
    /** Saves backend URL / API token (stored in the plugin's encrypted secrets). */
    'config.save': {
      input: SaveConfigInput
      output: ConfigState
    }
  }
}
