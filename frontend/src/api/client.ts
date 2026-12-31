import type {
  ActionPayload,
  AgentProfile,
  ArtifactResponse,
  CreateRunPayload,
  DecomposeQAView,
  DecomposeResult,
  DiffResponse,
  GateDecision,
  LogsResponse,
  MyJiraIssuesResponse,
  OrcaOpenResponse,
  OrcaOpenStepResponse,
  OrcaSendResponse,
  Paginated,
  QualityAnalytics,
  QuestionAnswerInput,
  RepoConfig,
  RequirementSpec,
  RunGroup,
  RunGroupCreatePayload,
  RetryStepPayload,
  RetryStepResponse,
  ReviewReport,
  RunDetail,
  RunSummary,
  Settings,
  TestProfileResult,
  VerifyResult,
} from "./types";

export const API_BASE = "/api/v1";

export function getApiToken(): string {
  if (typeof document !== "undefined") {
    const meta = document.querySelector('meta[name="ai-dev-flow-token"]');
    const content = meta?.getAttribute("content");
    if (content && content.trim()) {
      return content.trim();
    }
  }
  const envToken = import.meta.env.VITE_API_TOKEN;
  return typeof envToken === "string" ? envToken.trim() : "";
}

export class ApiError extends Error {
  status: number;
  code: string;
  details?: Record<string, unknown>;

  constructor(
    message: string,
    status: number,
    code: string,
    details?: Record<string, unknown>,
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

function buildQuery(
  params: Record<string, string | number | boolean | undefined | null>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `?${query}` : "";
}

async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const method = (options.method ?? "GET").toUpperCase();
  const isWriteMethod =
    method === "POST" || method === "PUT" || method === "PATCH";
  const token = getApiToken();
  const headers: Record<string, string> = {};
  if (token) {
    headers["X-API-Token"] = token;
  }
  if (isWriteMethod) {
    headers["Content-Type"] = "application/json";
  }
  if (options.headers) {
    if (options.headers instanceof Headers) {
      options.headers.forEach((value, key) => {
        headers[key] = value;
      });
    } else if (Array.isArray(options.headers)) {
      for (const [key, value] of options.headers) {
        headers[key] = value;
      }
    } else {
      Object.assign(headers, options.headers);
    }
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers,
    });
  } catch {
    throw new ApiError("无法连接后端服务，请确认服务已启动", 0, "NETWORK_ERROR");
  }

  let payload: Record<string, unknown> | null = null;
  const text = await response.text();
  if (text) {
    try {
      payload = JSON.parse(text) as Record<string, unknown>;
    } catch {
      payload = null;
    }
  }

  if (!response.ok || !payload || payload.code !== "OK") {
    const code = typeof payload?.code === "string" ? payload.code : "HTTP_ERROR";
    const message =
      typeof payload?.message === "string"
        ? payload.message
        : `请求失败（HTTP ${response.status}）`;
    const details =
      payload?.details && typeof payload.details === "object"
        ? (payload.details as Record<string, unknown>)
        : undefined;
    throw new ApiError(message, response.status, code, details);
  }
  return payload.data as T;
}

function jsonBody(value: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(value) };
}

export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    return error.message;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

// ---------------------------------------------------------------------------
// Inputs
// ---------------------------------------------------------------------------
export const fetchJiraIssue = (issueKey: string) =>
  request<RequirementSpec>(`/inputs/jira/${encodeURIComponent(issueKey.trim())}`);

export interface MyJiraIssuesParams {
  project?: string;
  types?: string;
  include_done?: boolean;
  include_dev_owner?: boolean;
  keyword?: string;
  limit?: number;
}

export const fetchMyJiraIssues = (params: MyJiraIssuesParams = {}) =>
  request<MyJiraIssuesResponse>(
    `/inputs/jira/mine${buildQuery({ ...params })}`,
  );

// ---------------------------------------------------------------------------
// Runs
// ---------------------------------------------------------------------------
export interface RunListParams {
  status?: string;
  repo_id?: string;
  keyword?: string;
  group_id?: string;
  page?: number;
  page_size?: number;
}

export const listRuns = (params: RunListParams = {}) =>
  request<Paginated<RunSummary>>(`/runs${buildQuery({ ...params })}`);

export const createRun = (payload: CreateRunPayload) =>
  request<RunSummary>("/runs", jsonBody(payload));

export const getRun = (runId: string) =>
  request<RunDetail>(`/runs/${encodeURIComponent(runId)}`);

export const cancelRun = (runId: string, reason?: string) =>
  request<{ run_id: string; status: string }>(
    `/runs/${encodeURIComponent(runId)}/cancel`,
    jsonBody({ reason: reason ?? undefined }),
  );

export const cleanupWorktree = (runId: string) =>
  request<{ run_id: string; cleaned: boolean }>(
    `/runs/${encodeURIComponent(runId)}/worktree`,
    { method: "DELETE" },
  );

export interface OpenInOrcaPayload {
  mode?: "worktree" | "diff";
  file?: string;
  environment?: string;
}

export const openInOrca = (
  runId: string,
  payload: OpenInOrcaPayload = {},
) =>
  request<OrcaOpenResponse>(
    `/runs/${encodeURIComponent(runId)}/open-in-orca`,
    jsonBody(payload),
  );

export interface OrcaSendPayload {
  message: string;
  subject?: string;
  message_id?: string;
  type?: "status" | "dispatch" | "question" | "handoff" | "escalation";
  interrupt?: boolean;
  delivery?: "queue" | "immediate";
  environment?: string;
  use_reply?: boolean;
}

export const sendOrcaMessage = (
  runId: string,
  stepId: string,
  payload: OrcaSendPayload,
) =>
  request<OrcaSendResponse>(
    `/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(
      stepId,
    )}/orca-send`,
    jsonBody(payload),
  );

export interface OrcaOpenStepPayload {
  mode?: "auto" | "session" | "worktree" | "diff";
  file?: string;
  environment?: string;
}

export const openOrcaStep = (
  runId: string,
  stepId: string,
  payload: OrcaOpenStepPayload = {},
) =>
  request<OrcaOpenStepResponse>(
    `/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(
      stepId,
    )}/orca-open`,
    jsonBody(payload),
  );

export const getArtifact = <T>(
  runId: string,
  artifactType: "decompose" | "verify" | "review" | "gate",
  iteration?: number,
) =>
  request<ArtifactResponse<T>>(
    `/runs/${encodeURIComponent(runId)}/artifacts/${artifactType}${buildQuery({
      iteration,
    })}`,
  );

export const getDecomposeArtifact = (runId: string, iteration?: number) =>
  getArtifact<DecomposeResult>(runId, "decompose", iteration);

export const getVerifyArtifact = (runId: string, iteration?: number) =>
  getArtifact<VerifyResult>(runId, "verify", iteration);

export const getReviewArtifact = (runId: string, iteration?: number) =>
  getArtifact<ReviewReport>(runId, "review", iteration);

export const getGateArtifact = (runId: string, iteration?: number) =>
  getArtifact<GateDecision>(runId, "gate", iteration);

export const getDiff = (runId: string, iteration?: number, file?: string) =>
  request<DiffResponse>(
    `/runs/${encodeURIComponent(runId)}/diff${buildQuery({ iteration, file })}`,
  );

export const submitAction = (runId: string, payload: ActionPayload) =>
  request<Record<string, unknown>>(
    `/runs/${encodeURIComponent(runId)}/actions`,
    jsonBody(payload),
  );

export interface SaveDecomposeQAPayload {
  step_id?: string | null;
  answers: QuestionAnswerInput[];
}

export const saveDecomposeQA = (
  runId: string,
  payload: SaveDecomposeQAPayload,
) =>
  request<DecomposeQAView>(
    `/runs/${encodeURIComponent(runId)}/decompose-qa`,
    { method: "PUT", body: JSON.stringify(payload) },
  );

export interface ExportDecomposeQAParams {
  only_pending?: boolean;
  category?: string;
}

export interface DecomposeQAExportResponse {
  markdown: string;
  count: number;
  step_id: string;
}

export const exportDecomposeQA = (
  runId: string,
  params: ExportDecomposeQAParams = {},
) =>
  request<DecomposeQAExportResponse>(
    `/runs/${encodeURIComponent(runId)}/decompose-qa/export${buildQuery({
      ...params,
    })}`,
  );

export interface ProceedNextPayload {
  override_agent?: string;
  extra_instruction?: string;
  run_remaining_auto?: boolean;
  comment?: string;
}

export const proceedNext = (
  runId: string,
  payload: ProceedNextPayload = {},
) =>
  request<Record<string, unknown>>(
    `/runs/${encodeURIComponent(runId)}/actions`,
    jsonBody({ action: "proceed_next", ...payload }),
  );

export const retryStep = (
  runId: string,
  stepId: string,
  payload: RetryStepPayload,
) =>
  request<RetryStepResponse>(
    `/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(stepId)}/retry`,
    jsonBody(payload),
  );

export interface StepLogsParams {
  from_seq?: number;
  limit?: number;
  stream?: string;
  keyword?: string;
}

export const getStepLogs = (
  runId: string,
  stepId: string,
  params: StepLogsParams = {},
) =>
  request<LogsResponse>(
    `/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(
      stepId,
    )}/logs${buildQuery({ ...params })}`,
  );

export const stepLogStreamUrl = (
  runId: string,
  stepId: string,
  fromSeq = 0,
) => {
  const params = new URLSearchParams();
  params.set("from_seq", String(fromSeq));
  const token = getApiToken();
  if (token) {
    params.set("token", token);
  }
  return `${API_BASE}/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(
    stepId,
  )}/logs/stream?${params.toString()}`;
};

export const runReportUrl = (
  runId: string,
  format: "markdown" | "json" = "markdown",
) => {
  const params = new URLSearchParams();
  params.set("format", format);
  const token = getApiToken();
  if (token) {
    params.set("token", token);
  }
  return `${API_BASE}/runs/${encodeURIComponent(runId)}/report?${params.toString()}`;
};

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------
export const listProfiles = () =>
  request<{ items: AgentProfile[]; total: number }>("/agent-profiles").then(
    (data) => data.items,
  );

export const createProfile = (payload: Partial<AgentProfile> & { id: string }) =>
  request<AgentProfile>("/agent-profiles", jsonBody(payload));

export const updateProfile = (profileId: string, payload: Partial<AgentProfile>) =>
  request<AgentProfile>(
    `/agent-profiles/${encodeURIComponent(profileId)}`,
    { method: "PUT", body: JSON.stringify(payload) },
  );

export const deleteProfile = (profileId: string) =>
  request<{ id: string; deleted: boolean }>(
    `/agent-profiles/${encodeURIComponent(profileId)}`,
    { method: "DELETE" },
  );

export const testProfile = (profileId: string) =>
  request<TestProfileResult>(
    `/agent-profiles/${encodeURIComponent(profileId)}/test`,
    jsonBody({}),
  );

export const listRepos = () =>
  request<{ items: RepoConfig[]; total: number }>("/repos").then((data) => data.items);

export const createRepo = (payload: Partial<RepoConfig> & { id: string }) =>
  request<RepoConfig>("/repos", jsonBody(payload));

export const updateRepo = (repoId: string, payload: Partial<RepoConfig>) =>
  request<RepoConfig>(`/repos/${encodeURIComponent(repoId)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });

export const deleteRepo = (repoId: string) =>
  request<{ id: string; deleted: boolean }>(
    `/repos/${encodeURIComponent(repoId)}`,
    { method: "DELETE" },
  );

// ---------------------------------------------------------------------------
// Analytics / Run groups
// ---------------------------------------------------------------------------
export interface QualityAnalyticsParams {
  repo_id?: string;
  limit?: number;
}

export const getQualityAnalytics = (params: QualityAnalyticsParams = {}) =>
  request<QualityAnalytics>(`/analytics/quality${buildQuery({ ...params })}`);

export const createRunGroup = (payload: RunGroupCreatePayload) =>
  request<RunGroup>("/run-groups", jsonBody(payload));

export const listRunGroups = (
  params: { page?: number; page_size?: number } = {},
) =>
  request<Paginated<RunGroup>>(`/run-groups${buildQuery({ ...params })}`);

export const getRunGroup = (groupId: string) =>
  request<RunGroup>(`/run-groups/${encodeURIComponent(groupId)}`);

export const getSettings = () => request<Settings>("/settings");

export const updateSettings = (payload: Record<string, unknown>) =>
  request<Settings>("/settings", { method: "PUT", body: JSON.stringify(payload) });
