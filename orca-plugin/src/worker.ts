import './protocol'
import type { OrcaWorkerApi } from 'orca/worker'
import type {
  ConfigState,
  LogLineItem,
  RunDetailData,
  RunDetailResult,
  RunSummaryItem,
  RunsListResult,
  SaveConfigInput,
  StepItem
} from './protocol'

const DEFAULT_BACKEND_URL = 'http://127.0.0.1:8000'
const API_PREFIX = '/api/v1'
const REQUEST_TIMEOUT_MS = 8000
const NEEDS_ATTENTION_STATUSES = new Set([
  'WAITING_HUMAN',
  'WAITING_DECOMPOSE_CONFIRM',
  'WAITING_NEXT_STEP'
])

type FetchLike = typeof fetch

type ApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; code: string; error: string }

interface TokenInfo {
  token: string
  source: 'secret' | 'env' | 'none'
}

function nodeEnvToken(): string {
  const holder = globalThis as unknown as {
    process?: { env?: Record<string, string | undefined> }
  }
  const value = holder.process?.env?.AI_DEV_FLOW_API_TOKEN
  return typeof value === 'string' ? value.trim() : ''
}

function timeoutSignal(ms: number): AbortSignal | undefined {
  const anySignal = AbortSignal as unknown as {
    timeout?: (duration: number) => AbortSignal
  }
  return typeof anySignal.timeout === 'function' ? anySignal.timeout(ms) : undefined
}

/** Normalizes and validates the backend base URL; throws Error with a user-facing reason. */
export function normalizeBackendUrl(raw: unknown, fallback = DEFAULT_BACKEND_URL): string {
  const text = typeof raw === 'string' ? raw.trim() : ''
  if (!text) return fallback
  let parsed: URL
  try {
    parsed = new URL(text)
  } catch {
    throw new Error('后端地址不是有效的 URL')
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('后端地址必须使用 http:// 或 https://')
  }
  if (parsed.username || parsed.password) {
    throw new Error('后端地址不能包含用户名或密码')
  }
  if (parsed.search || parsed.hash) {
    throw new Error('后端地址不能包含查询参数或片段')
  }
  const path = parsed.pathname.replace(/\/+$/, '')
  const base = `${parsed.origin}${path}`
  return base.replace(/\/+$/, '')
}

async function effectiveBackendUrl(orca: OrcaWorkerApi): Promise<string> {
  try {
    const settings = await orca.settings.get()
    return normalizeBackendUrl(settings.backendUrl, DEFAULT_BACKEND_URL)
  } catch {
    return DEFAULT_BACKEND_URL
  }
}

async function resolveToken(orca: OrcaWorkerApi): Promise<TokenInfo> {
  let secret = ''
  try {
    const value = await orca.secrets.get('apiToken')
    if (typeof value === 'string') secret = value.trim()
  } catch {
    secret = ''
  }
  if (secret) return { token: secret, source: 'secret' }
  const envToken = nodeEnvToken()
  if (envToken) return { token: envToken, source: 'env' }
  return { token: '', source: 'none' }
}

async function secretsProtection(orca: OrcaWorkerApi): Promise<string> {
  try {
    const result = await orca.host.call('secrets.protection')
    return result.status
  } catch {
    return 'unknown'
  }
}

async function configState(
  orca: OrcaWorkerApi,
  extra: Partial<ConfigState> = {}
): Promise<ConfigState> {
  const backendUrl = await effectiveBackendUrl(orca)
  const token = await resolveToken(orca)
  return {
    ok: extra.ok ?? true,
    code: extra.code,
    error: extra.error ?? null,
    backendUrl,
    hasToken: Boolean(token.token),
    tokenSource: token.source,
    secretsProtection: await secretsProtection(orca),
    ...extra
  }
}

function apiFetch<T>(
  orca: OrcaWorkerApi,
  path: string,
  init: { method?: string; body?: unknown } = {}
): Promise<ApiResult<T>> {
  return (async () => {
    const backendUrl = await effectiveBackendUrl(orca)
    const token = await resolveToken(orca)
    if (!token.token) {
      return {
        ok: false as const,
        code: 'NO_TOKEN',
        error:
          '未配置 API Token：请在面板的“连接设置”中粘贴后端 data/.api_token 中的令牌，或设置环境变量 AI_DEV_FLOW_API_TOKEN。'
      }
    }
    const headers: Record<string, string> = {
      'X-API-Token': token.token,
      Accept: 'application/json'
    }
    let body: string | undefined
    if (init.body !== undefined) {
      headers['Content-Type'] = 'application/json'
      body = JSON.stringify(init.body)
    }
    const fetchImpl = (globalThis as unknown as { fetch?: FetchLike }).fetch
    if (typeof fetchImpl !== 'function') {
      return {
        ok: false as const,
        code: 'NO_FETCH',
        error: '当前 Node.js 运行环境不支持 fetch，请升级 Orca / Node 版本'
      }
    }
    let response: Response
    try {
      response = await fetchImpl(`${backendUrl}${API_PREFIX}${path}`, {
        method: init.method ?? 'GET',
        headers,
        body,
        signal: timeoutSignal(REQUEST_TIMEOUT_MS)
      })
    } catch (err) {
      return {
        ok: false as const,
        code: 'NETWORK_ERROR',
        error: `无法连接 ai-dev-flow 后端 ${backendUrl}：${
          err instanceof Error ? err.message : String(err)
        }`
      }
    }
    const text = await response.text()
    let payload: Record<string, unknown> | null = null
    if (text) {
      try {
        const parsed: unknown = JSON.parse(text)
        if (parsed && typeof parsed === 'object') {
          payload = parsed as Record<string, unknown>
        }
      } catch {
        payload = null
      }
    }
    if (!response.ok || !payload || payload.code !== 'OK') {
      let code =
        typeof payload?.code === 'string' ? payload.code : `HTTP_${response.status}`
      let message =
        typeof payload?.message === 'string'
          ? payload.message
          : `请求失败（HTTP ${response.status}）`
      if (response.status === 401) {
        code = 'UNAUTHORIZED'
        message =
          'API Token 无效、缺失或已轮换（后端重启会生成新 Token，请从 data/.api_token 重新复制）。'
      } else if (response.status === 403) {
        code = 'FORBIDDEN'
        message = `后端安全策略拒绝访问：${message}`
      }
      return { ok: false as const, code, error: message }
    }
    return { ok: true as const, data: payload.data as T }
  })()
}

export function needsAttention(run: RunSummaryItem): boolean {
  return (
    NEEDS_ATTENTION_STATUSES.has(run.status) ||
    run.orca_waiting_on_human === true ||
    run.orca_session?.waiting_on_human === true
  )
}

export async function listRuns(
  orca: OrcaWorkerApi,
  input: { statuses?: string[]; keyword?: string } | undefined
): Promise<RunsListResult> {
  const backendUrl = await effectiveBackendUrl(orca)
  const token = await resolveToken(orca)
  const params = new URLSearchParams()
  params.set('page', '1')
  params.set('page_size', '100')
  if (input?.statuses && input.statuses.length > 0) {
    params.set('status', input.statuses.join(','))
  }
  if (input?.keyword && input.keyword.trim()) {
    params.set('keyword', input.keyword.trim())
  }
  const result = await apiFetch<{
    items?: RunSummaryItem[]
    total?: number
  }>(orca, `/runs?${params.toString()}`)
  if (!result.ok) {
    return {
      ok: false,
      code: result.code,
      error: result.error,
      backendUrl,
      hasToken: Boolean(token.token),
      tokenSource: token.source,
      needsAttentionCount: 0,
      total: 0,
      runs: []
    }
  }
  const items = Array.isArray(result.data.items) ? result.data.items : []
  const runs = items.map((run) => ({ ...run, needs_attention: needsAttention(run) }))
  const needsAttentionCount = runs.filter((run) => run.needs_attention).length
  return {
    ok: true,
    error: null,
    backendUrl,
    hasToken: Boolean(token.token),
    tokenSource: token.source,
    needsAttentionCount,
    total: typeof result.data.total === 'number' ? result.data.total : runs.length,
    runs
  }
}

function pickPreviewStep(steps: StepItem[] | undefined): StepItem | null {
  if (!Array.isArray(steps) || steps.length === 0) return null
  for (let index = steps.length - 1; index >= 0; index -= 1) {
    if (steps[index].status === 'RUNNING') return steps[index]
  }
  return steps[steps.length - 1]
}

export async function getRunDetail(
  orca: OrcaWorkerApi,
  input: { runId?: string } | undefined
): Promise<RunDetailResult> {
  const runId = typeof input?.runId === 'string' ? input.runId.trim() : ''
  if (!runId) {
    return { ok: false, code: 'INVALID_INPUT', error: '缺少 runId' }
  }
  const result = await apiFetch<RunDetailData>(
    orca,
    `/runs/${encodeURIComponent(runId)}`
  )
  if (!result.ok) {
    return { ok: false, code: result.code, error: result.error }
  }
  const run = { ...result.data, needs_attention: needsAttention(result.data) }
  const step = pickPreviewStep(run.steps)
  if (!step) {
    return { ok: true, run, logs: null }
  }
  const logsResult = await apiFetch<{
    step_id?: string
    step_status?: string
    lines?: LogLineItem[]
  }>(
    orca,
    `/runs/${encodeURIComponent(runId)}/steps/${encodeURIComponent(step.id)}/logs?tail=true&limit=25`
  )
  if (!logsResult.ok) {
    return {
      ok: true,
      run,
      logs: {
        step_id: step.id,
        step_status: step.status,
        lines: []
      },
      log_error: logsResult.error
    }
  }
  const lines = Array.isArray(logsResult.data.lines) ? logsResult.data.lines : []
  return {
    ok: true,
    run,
    logs: {
      step_id: logsResult.data.step_id ?? step.id,
      step_status: logsResult.data.step_status ?? step.status,
      lines: lines.slice(-25)
    },
    log_error: null
  }
}

export async function getConfig(orca: OrcaWorkerApi): Promise<ConfigState> {
  return configState(orca)
}

export async function saveConfig(
  orca: OrcaWorkerApi,
  input: SaveConfigInput | undefined
): Promise<ConfigState> {
  const payload = input ?? {}
  let normalizedUrl: string | null = null
  if (payload.backendUrl !== undefined) {
    try {
      normalizedUrl = normalizeBackendUrl(payload.backendUrl, DEFAULT_BACKEND_URL)
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err)
      return configState(orca, { ok: false, code: 'INVALID_BACKEND_URL', error: message })
    }
  }
  let error: string | null = null
  let code: string | undefined
  if (normalizedUrl !== null) {
    try {
      await orca.settings.set('backendUrl', normalizedUrl)
    } catch (err) {
      error = `保存后端地址失败：${err instanceof Error ? err.message : String(err)}`
      code = 'SETTING_SAVE_FAILED'
    }
  }
  if (payload.clearToken) {
    try {
      await orca.secrets.delete('apiToken')
    } catch (err) {
      error = `清除 API Token 失败：${err instanceof Error ? err.message : String(err)}`
      code = 'SECRET_DELETE_FAILED'
    }
  } else if (typeof payload.apiToken === 'string' && payload.apiToken.trim()) {
    try {
      await orca.secrets.set('apiToken', payload.apiToken.trim())
    } catch (err) {
      error = `保存 API Token 到 Orca 加密 Secrets 失败：${
        err instanceof Error ? err.message : String(err)
      }（可改用环境变量 AI_DEV_FLOW_API_TOKEN）`
      code = 'SECRET_SAVE_FAILED'
    }
  }
  const state = await configState(orca)
  return { ...state, ok: error === null, code, error }
}

export default function activate(orca: OrcaWorkerApi): void {
  orca.panels.handle('runs.list', async (input) => listRuns(orca, input))
  orca.panels.handle('run.detail', async (input) => getRunDetail(orca, input))
  orca.panels.handle('config.get', async () => getConfig(orca))
  orca.panels.handle('config.save', async (input) => saveConfig(orca, input))
}
