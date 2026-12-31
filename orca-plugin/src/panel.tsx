import {
  atom,
  Badge,
  Button,
  Callout,
  Card,
  CodeView,
  EmptyState,
  Heading,
  IconButton,
  Input,
  KeyValue,
  List,
  ListItem,
  plugin,
  Progress,
  read,
  Row,
  Select,
  set,
  shell,
  Spinner,
  Stack,
  Table,
  Text,
  type PanelContext
} from 'orca'
import type {
  ConfigState,
  LogLineItem,
  OrcaSessionBrief,
  RunDetailResult,
  RunSummaryItem,
  RunsListResult,
  StepItem
} from './protocol'

const DEFAULT_BACKEND_URL = 'http://127.0.0.1:8000'
const STAGE_ORDER = [
  'fetch_input',
  'decompose',
  'implement',
  'verify_diff',
  'review',
  'gate_eval'
] as const

const STAGE_LABELS: Record<string, string> = {
  fetch_input: '获取需求',
  decompose: '需求拆解',
  implement: '编码实现',
  verify_diff: '构建验证',
  review: '审查打分',
  gate_eval: '门禁判定'
}

const STATUS_LABELS: Record<string, string> = {
  QUEUED: '排队中',
  RUNNING: '运行中',
  WAITING_DECOMPOSE_CONFIRM: '待确认拆解',
  WAITING_NEXT_STEP: '等待下一步',
  WAITING_HUMAN: '待人工介入',
  AUTO_PASSED: '自动通过',
  MERGED: '已合并',
  REJECTED: '已拒绝',
  FAILED: '失败',
  CANCELLED: '已中止'
}

const STEP_STATUS_LABELS: Record<string, string> = {
  PENDING: '待执行',
  RUNNING: '执行中',
  SUCCEEDED: '成功',
  FAILED: '失败',
  CANCELLED: '已取消',
  SKIPPED: '已跳过'
}

const NEEDS_ATTENTION_STATUSES = new Set([
  'WAITING_HUMAN',
  'WAITING_DECOMPOSE_CONFIRM',
  'WAITING_NEXT_STEP'
])

const FILTER_OPTIONS = [
  { value: 'all', label: '全部状态' },
  { value: 'needs_attention', label: '待我介入' },
  { value: 'running', label: '运行中 / 排队中' },
  { value: 'waiting', label: '等待确认 / 下一步 / 待人工' },
  { value: 'waiting_decompose', label: '待确认拆解' },
  { value: 'waiting_next', label: '等待下一步' },
  { value: 'waiting_human', label: '待人工介入' },
  { value: 'passed', label: '自动通过' },
  { value: 'merged', label: '已合并' },
  { value: 'failed', label: '失败 / 拒绝 / 中止' }
] as const

const runsAtom = atom<RunSummaryItem[]>([])
const needsAttentionCountAtom = atom(0)
const totalRunsAtom = atom(0)
const loadingAtom = atom(false)
const listErrorAtom = atom<string | null>(null)
const statusFilterAtom = atom('all')
const keywordAtom = atom('')
const selectedRunIdAtom = atom<string | null>(null)
const detailAtom = atom<RunDetailResult | null>(null)
const detailLoadingAtom = atom(false)
const detailErrorAtom = atom<string | null>(null)
const configOpenAtom = atom(false)
const configUrlAtom = atom(DEFAULT_BACKEND_URL)
const tokenInputAtom = atom('')
const hasTokenAtom = atom(false)
const tokenSourceAtom = atom('none')
const secretsProtectionAtom = atom('unknown')
const configSavingAtom = atom(false)
const configFeedbackAtom = atom<{ tone: 'success' | 'danger'; text: string } | null>(null)
const activeBackendUrlAtom = atom(DEFAULT_BACKEND_URL)
const linkMessageAtom = atom<string | null>(null)

function statusLabel(status: string | null | undefined): string {
  if (!status) return '—'
  return STATUS_LABELS[status] ?? status
}

function stageLabel(stage: string | null | undefined): string {
  if (!stage) return '—'
  return STAGE_LABELS[stage] ?? stage
}

function statusTone(status: string): 'neutral' | 'accent' | 'success' | 'warning' | 'danger' {
  if (status === 'RUNNING' || status === 'QUEUED') return 'accent'
  if (status === 'MERGED' || status === 'AUTO_PASSED') return 'success'
  if (status === 'FAILED' || status === 'REJECTED' || status === 'CANCELLED') return 'danger'
  if (
    status === 'WAITING_HUMAN' ||
    status === 'WAITING_DECOMPOSE_CONFIRM' ||
    status === 'WAITING_NEXT_STEP'
  ) {
    return 'warning'
  }
  return 'neutral'
}

function stepStatusTone(status: string): 'neutral' | 'accent' | 'success' | 'warning' | 'danger' {
  if (status === 'RUNNING') return 'accent'
  if (status === 'SUCCEEDED') return 'success'
  if (status === 'FAILED') return 'danger'
  if (status === 'CANCELLED') return 'neutral'
  return 'neutral'
}

function isNeedsAttention(run: RunSummaryItem): boolean {
  return (
    run.needs_attention === true ||
    NEEDS_ATTENTION_STATUSES.has(run.status) ||
    run.orca_waiting_on_human === true ||
    run.orca_session?.waiting_on_human === true
  )
}

function orcaWaiting(run: RunSummaryItem): boolean {
  return run.orca_waiting_on_human === true || run.orca_session?.waiting_on_human === true
}

function matchesFilter(run: RunSummaryItem, filter: string): boolean {
  switch (filter) {
    case 'needs_attention':
      return isNeedsAttention(run)
    case 'running':
      return run.status === 'RUNNING' || run.status === 'QUEUED'
    case 'waiting':
      return (
        run.status === 'WAITING_HUMAN' ||
        run.status === 'WAITING_DECOMPOSE_CONFIRM' ||
        run.status === 'WAITING_NEXT_STEP'
      )
    case 'waiting_decompose':
      return run.status === 'WAITING_DECOMPOSE_CONFIRM'
    case 'waiting_next':
      return run.status === 'WAITING_NEXT_STEP'
    case 'waiting_human':
      return run.status === 'WAITING_HUMAN'
    case 'passed':
      return run.status === 'AUTO_PASSED'
    case 'merged':
      return run.status === 'MERGED'
    case 'failed':
      return (
        run.status === 'FAILED' || run.status === 'REJECTED' || run.status === 'CANCELLED'
      )
    default:
      return true
  }
}

function matchesKeyword(run: RunSummaryItem, keyword: string): boolean {
  if (!keyword) return true
  const needle = keyword.toLowerCase()
  const haystack = [run.id, run.title, run.source_key, run.repo_id, run.status]
    .filter((value): value is string => typeof value === 'string')
    .join(' ')
    .toLowerCase()
  return haystack.includes(needle)
}

function errorText(err: unknown): string {
  if (err instanceof Error) return err.message
  return String(err)
}

async function refreshRuns(): Promise<void> {
  set(loadingAtom, true)
  set(listErrorAtom, null)
  try {
    const result: RunsListResult = await plugin.request('runs.list', {})
    if (result.ok) {
      set(runsAtom, result.runs ?? [])
      set(needsAttentionCountAtom, result.needsAttentionCount ?? 0)
      set(totalRunsAtom, result.total ?? (result.runs ?? []).length)
      set(activeBackendUrlAtom, result.backendUrl ?? DEFAULT_BACKEND_URL)
      set(hasTokenAtom, Boolean(result.hasToken))
      set(tokenSourceAtom, result.tokenSource ?? 'none')
      set(listErrorAtom, null)
    } else {
      set(runsAtom, [])
      set(needsAttentionCountAtom, 0)
      set(totalRunsAtom, 0)
      set(listErrorAtom, listErrorText(result))
    }
  } catch (err) {
    set(runsAtom, [])
    set(needsAttentionCountAtom, 0)
    set(listErrorAtom, errorText(err))
  } finally {
    set(loadingAtom, false)
  }
}

function listErrorText(result: RunsListResult): string {
  return result.error ?? `加载流水线失败${result.code ? `（${result.code}）` : ''}`
}

async function loadConfig(): Promise<void> {
  try {
    const state: ConfigState = await plugin.request('config.get')
    set(configUrlAtom, state.backendUrl || DEFAULT_BACKEND_URL)
    set(activeBackendUrlAtom, state.backendUrl || DEFAULT_BACKEND_URL)
    set(hasTokenAtom, Boolean(state.hasToken))
    set(tokenSourceAtom, state.tokenSource ?? 'none')
    set(secretsProtectionAtom, state.secretsProtection ?? 'unknown')
  } catch (err) {
    set(configFeedbackAtom, { tone: 'danger', text: `读取连接设置失败：${errorText(err)}` })
  }
}

async function handleSaveConfig(clearToken: boolean): Promise<void> {
  if (read(configSavingAtom)) return
  set(configSavingAtom, true)
  set(configFeedbackAtom, null)
  try {
    const payload: {
      backendUrl: string
      clearToken?: boolean
      apiToken?: string
    } = {
      backendUrl: read(configUrlAtom),
      clearToken
    }
    if (!clearToken) {
      const token = read(tokenInputAtom).trim()
      if (token) payload.apiToken = token
    }
    const state: ConfigState = await plugin.request('config.save', payload)
    if (state.ok) {
      set(configFeedbackAtom, { tone: 'success', text: '连接设置已保存，正在刷新流水线列表…' })
      set(tokenInputAtom, '')
      set(configUrlAtom, state.backendUrl || DEFAULT_BACKEND_URL)
      set(activeBackendUrlAtom, state.backendUrl || DEFAULT_BACKEND_URL)
      set(hasTokenAtom, Boolean(state.hasToken))
      set(tokenSourceAtom, state.tokenSource ?? 'none')
      set(secretsProtectionAtom, state.secretsProtection ?? 'unknown')
      await refreshRuns()
    } else {
      set(configFeedbackAtom, {
        tone: 'danger',
        text: state.error ?? '保存连接设置失败'
      })
    }
  } catch (err) {
    set(configFeedbackAtom, { tone: 'danger', text: `保存连接设置失败：${errorText(err)}` })
  } finally {
    set(configSavingAtom, false)
  }
}

async function selectRun(runId: string): Promise<void> {
  set(selectedRunIdAtom, runId)
  set(detailLoadingAtom, true)
  set(detailErrorAtom, null)
  set(linkMessageAtom, null)
  try {
    const result: RunDetailResult = await plugin.request('run.detail', { runId })
    if (result.ok && result.run) {
      set(detailAtom, result)
      set(detailErrorAtom, null)
    } else {
      set(detailAtom, null)
      set(detailErrorAtom, result.error ?? `加载详情失败${result.code ? `（${result.code}）` : ''}`)
    }
  } catch (err) {
    set(detailAtom, null)
    set(detailErrorAtom, errorText(err))
  } finally {
    set(detailLoadingAtom, false)
  }
}

async function refreshAll(): Promise<void> {
  await refreshRuns()
  const selected = read(selectedRunIdAtom)
  if (selected) await selectRun(selected)
}

async function openDashboard(runId: string): Promise<void> {
  const base = (read(activeBackendUrlAtom) || read(configUrlAtom) || DEFAULT_BACKEND_URL).replace(
    /\/+$/,
    ''
  )
  const url = `${base}/runs/${encodeURIComponent(runId)}`
  try {
    const result = await shell.openExternal(url)
    if (result.opened) {
      set(linkMessageAtom, `已在浏览器打开：${url}`)
    } else {
      set(
        linkMessageAtom,
        result.reason === 'cancelled' ? '已取消打开浏览器' : '无法打开浏览器（请检查桌面应用授权）'
      )
    }
  } catch (err) {
    set(linkMessageAtom, `打开浏览器失败：${errorText(err)}`)
  }
}

function latestStepsByStage(steps: StepItem[] | undefined): StepItem[] {
  if (!Array.isArray(steps)) return []
  const picked: StepItem[] = []
  for (const stage of STAGE_ORDER) {
    const matches = steps.filter((step) => step.stage === stage)
    if (matches.length > 0) picked.push(matches[matches.length - 1])
  }
  if (picked.length === 0) return steps.slice(-6)
  return picked
}

function formatDurationMs(ms: unknown): string {
  if (typeof ms !== 'number' || Number.isNaN(ms)) return '—'
  if (ms < 1000) return `${Math.max(0, Math.round(ms))}ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`
  const totalSeconds = Math.floor(ms / 1000)
  const minutes = Math.floor(totalSeconds / 60)
  return `${minutes}m ${totalSeconds % 60}s`
}

function formatLogText(lines: LogLineItem[] | undefined): string {
  if (!Array.isArray(lines) || lines.length === 0) return ''
  return lines
    .map((line) => {
      const stream = line.stream ? `[${line.stream}] ` : ''
      const level = line.level && line.level !== 'info' ? `(${line.level}) ` : ''
      return `${stream}${level}${line.text ?? ''}`
    })
    .join('\n')
}

type SessionKeyValueItem = {
  label: string
  value: string | number | boolean | null
  tone?: 'neutral' | 'accent' | 'success' | 'warning' | 'danger'
}

function sessionKeyValue(session: OrcaSessionBrief | null | undefined): SessionKeyValueItem[] {
  if (!session) return []
  const items: SessionKeyValueItem[] = []
  if (session.dispatch_id) items.push({ label: 'Orca Dispatch ID', value: session.dispatch_id })
  if (session.run_id) items.push({ label: 'Orca Run ID', value: session.run_id })
  if (session.task_id) items.push({ label: 'Orca Task ID', value: session.task_id })
  if (session.environment) items.push({ label: 'Orca 环境', value: session.environment })
  if (session.worker_state) items.push({ label: 'Worker 状态', value: session.worker_state })
  if (session.worker_stage) items.push({ label: 'Worker 阶段', value: session.worker_stage })
  items.push({
    label: 'Orca 等待人工回复',
    value: session.waiting_on_human ? '是' : '否',
    tone: session.waiting_on_human ? 'warning' : undefined
  })
  if (session.wait_reason) items.push({ label: '等待原因', value: session.wait_reason })
  if (session.wait_question) items.push({ label: '待确认问题', value: session.wait_question })
  if (session.terminal_handle) items.push({ label: '终端句柄', value: session.terminal_handle })
  return items
}

export function setup(_ctx: PanelContext): void {
  void loadConfig()
  void refreshRuns()
}

export default function Panel() {
  const runs = read(runsAtom)
  const needsAttentionCount = read(needsAttentionCountAtom)
  const totalRuns = read(totalRunsAtom)
  const loading = read(loadingAtom)
  const listError = read(listErrorAtom)
  const filter = read(statusFilterAtom)
  const keyword = read(keywordAtom)
  const selectedRunId = read(selectedRunIdAtom)
  const detail = read(detailAtom)
  const detailLoading = read(detailLoadingAtom)
  const detailError = read(detailErrorAtom)
  const configOpen = read(configOpenAtom)
  const configUrl = read(configUrlAtom)
  const tokenInput = read(tokenInputAtom)
  const hasToken = read(hasTokenAtom)
  const tokenSource = read(tokenSourceAtom)
  const secretsProtection = read(secretsProtectionAtom)
  const configSaving = read(configSavingAtom)
  const configFeedback = read(configFeedbackAtom)
  const activeBackendUrl = read(activeBackendUrlAtom)
  const linkMessage = read(linkMessageAtom)

  const trimmedKeyword = keyword.trim().toLowerCase()
  const filteredRuns = runs.filter(
    (run) => matchesFilter(run, filter) && matchesKeyword(run, trimmedKeyword)
  )
  const detailRun = detail?.run ?? runs.find((run) => run.id === selectedRunId) ?? null
  const steps = detail?.run?.steps ?? []
  const stageSteps = latestStepsByStage(steps)
  const doneStages = stageSteps.filter((step) => step.status === 'SUCCEEDED').length
  const progressPercent = Math.min(100, Math.round((doneStages / STAGE_ORDER.length) * 100))
  const logLines = detail?.logs?.lines ?? []
  const logText = formatLogText(logLines)
  const session = detailRun?.orca_session ?? null

  return (
    <Stack gap="md">
      <Row justify="between" align="center" gap="sm" wrap>
        <Row gap="xs" align="center">
          <Heading level={2}>ai-dev-flow</Heading>
          <Badge tone={needsAttentionCount > 0 ? 'danger' : 'neutral'}>
            {needsAttentionCount > 0 ? `● 待我介入 ${needsAttentionCount}` : '待我介入 0'}
          </Badge>
        </Row>
        <Row gap="xs">
          <IconButton
            icon="refresh"
            label="刷新流水线列表"
            disabled={loading}
            onPress={() => void refreshAll()}
          />
          <IconButton
            icon="settings"
            label="连接设置"
            onPress={() => set(configOpenAtom, !configOpen)}
          />
        </Row>
      </Row>

      {needsAttentionCount > 0 && (
        <Callout tone="danger" title="待我介入">
          <Text size="sm">
            {needsAttentionCount} 条流水线需要你确认或处理（汇总 WAITING_HUMAN、
            WAITING_DECOMPOSE_CONFIRM、WAITING_NEXT_STEP 与 Orca 等待人工回复）。
          </Text>
        </Callout>
      )}

      {configOpen && (
        <Card
          title="连接设置"
          description="后端地址默认 http://127.0.0.1:8000；API Token 保存在 Orca 加密 Secrets 中，请求由插件 Worker 通过 X-API-Token 头调用本地后端。"
        >
          <Stack gap="sm">
            <Input
              label="后端地址"
              value={configUrl}
              placeholder={DEFAULT_BACKEND_URL}
              onChange={(value) => set(configUrlAtom, value)}
            />
            <Input
              label="API Token"
              type="password"
              value={tokenInput}
              placeholder={
                hasToken ? '已配置（留空保持不变）' : '粘贴后端 data/.api_token 中的令牌'
              }
              onChange={(value) => set(tokenInputAtom, value)}
            />
            <Row justify="between" align="center" wrap gap="xs">
              <Text muted size="xs">
                {hasToken
                  ? `当前 Token 来源：${tokenSource === 'secret' ? 'Orca Secrets' : tokenSource === 'env' ? '环境变量 AI_DEV_FLOW_API_TOKEN' : tokenSource}`
                  : '尚未配置 Token'}
                {secretsProtection !== 'unknown' ? ` · Secrets 保护：${secretsProtection}` : ''}
              </Text>
              <Row gap="xs">
                {hasToken && (
                  <Button
                    size="xs"
                    variant="ghost"
                    disabled={configSaving}
                    onPress={() => void handleSaveConfig(true)}
                  >
                    清除 Token
                  </Button>
                )}
                <Button
                  size="xs"
                  icon="check"
                  disabled={configSaving}
                  onPress={() => void handleSaveConfig(false)}
                >
                  {configSaving ? '保存中…' : '保存连接设置'}
                </Button>
              </Row>
            </Row>
            {configFeedback && (
              <Text size="xs" tone={configFeedback.tone}>
                {configFeedback.text}
              </Text>
            )}
          </Stack>
        </Card>
      )}

      {listError && (
        <Callout tone="danger" title="加载失败">
          <Stack gap="xs">
            <Text size="sm">{listError}</Text>
            <Row gap="xs">
              <Button size="xs" variant="outline" onPress={() => set(configOpenAtom, true)}>
                打开连接设置
              </Button>
              <Button size="xs" onPress={() => void refreshRuns()}>
                重试
              </Button>
            </Row>
          </Stack>
        </Callout>
      )}

      <Row justify="between" align="center" gap="sm" wrap>
        <Select
          label="状态筛选"
          value={filter}
          options={FILTER_OPTIONS}
          onChange={(value) => set(statusFilterAtom, value)}
        />
        <Input
          label="搜索流水线"
          type="search"
          value={keyword}
          placeholder="标题 / Run ID / 仓库 / 单号"
          onChange={(value) => set(keywordAtom, value)}
        />
      </Row>

      <Row justify="between" align="center" gap="sm" wrap>
        <Text muted size="xs">
          共 {totalRuns} 条 · 当前显示 {filteredRuns.length} 条
          {activeBackendUrl ? ` · 后端 ${activeBackendUrl}` : ''}
        </Text>
        {loading && (
          <Row gap="xs" align="center">
            <Spinner label="加载中" />
            <Text muted size="xs">
              正在加载流水线…
            </Text>
          </Row>
        )}
      </Row>

      {filteredRuns.length === 0 ? (
        loading ? (
          <EmptyState title="正在加载" description="等待 ai-dev-flow 后端返回流水线列表…" icon="activity" />
        ) : (
          <EmptyState
            title="暂无匹配的流水线"
            description={
              listError
                ? '请先检查连接设置与 API Token，然后点击刷新。'
                : '调整状态筛选条件或清空搜索关键字后重试。'
            }
            icon="activity"
          />
        )
      ) : (
        <List label="流水线列表">
          {filteredRuns.map((run) => (
            <ListItem
              key={run.id}
              icon={isNeedsAttention(run) ? 'warning' : 'activity'}
              current={run.id === selectedRunId}
              title={`${isNeedsAttention(run) ? '● ' : ''}${run.title || run.id}`}
              description={`${run.id} · ${run.repo_id ?? '—'} · ${statusLabel(run.status)} · ${stageLabel(run.current_stage)}${run.source_key ? ` · ${run.source_key}` : ''}${orcaWaiting(run) ? ' · Orca 等待人工回复' : ''}`}
              onPress={() => void selectRun(run.id)}
            />
          ))}
        </List>
      )}

      {selectedRunId && (
        <Card
          title="流水线详情"
          description={
            detailRun
              ? `${detailRun.id} · ${detailRun.title || detailRun.id}`
              : `Run ${selectedRunId}`
          }
        >
          {detailLoading ? (
            <Row gap="xs" align="center">
              <Spinner label="加载流水线详情" />
              <Text muted size="sm">
                正在加载详情与最近日志…
              </Text>
            </Row>
          ) : detailError ? (
            <Callout tone="danger" title="详情加载失败">
              <Stack gap="xs">
                <Text size="sm">{detailError}</Text>
                <Button size="xs" onPress={() => void selectRun(selectedRunId)}>
                  重试
                </Button>
              </Stack>
            </Callout>
          ) : detail?.ok && detailRun ? (
            <Stack gap="sm">
              <Row gap="xs" wrap align="center">
                <Badge tone={statusTone(detailRun.status)}>
                  {statusLabel(detailRun.status)}
                </Badge>
                <Badge tone="accent">{stageLabel(detailRun.current_stage)}</Badge>
                {orcaWaiting(detailRun) && <Badge tone="warning">Orca 等待人工回复</Badge>}
                <Text muted size="xs">
                  第 {detailRun.iteration ?? 1} 轮 · 风险分{' '}
                  {detailRun.risk_score ?? '—'} · 执行模式{' '}
                  {detailRun.execution_mode ?? '—'}
                </Text>
              </Row>

              {orcaWaiting(detailRun) && (
                <Callout tone="warning" title="Orca Worker 等待人工回复">
                  <Stack gap="xs">
                    {session?.wait_reason && (
                      <Text size="sm">等待原因：{session.wait_reason}</Text>
                    )}
                    {session?.wait_question && (
                      <Text size="sm">待确认问题：{session.wait_question}</Text>
                    )}
                    {!session?.wait_reason && !session?.wait_question && (
                      <Text size="sm">
                        该流水线对应的 Orca Worker 正在等待人工输入，请前往 Run 详情页发送指令。
                      </Text>
                    )}
                  </Stack>
                </Callout>
              )}

              <Progress
                label={`阶段完成度 ${doneStages}/${STAGE_ORDER.length}`}
                value={progressPercent}
              />

              <KeyValue
                label="核心进度"
                items={[
                  { label: 'Run ID', value: detailRun.id },
                  { label: '仓库', value: detailRun.repo_id ?? '—' },
                  { label: '当前阶段', value: stageLabel(detailRun.current_stage) },
                  {
                    label: '下一阶段',
                    value: detailRun.next_stage ? stageLabel(detailRun.next_stage) : '—'
                  },
                  { label: '迭代轮次', value: detailRun.iteration ?? 1 },
                  {
                    label: '耗时',
                    value: formatDurationMs(detailRun.duration_ms)
                  },
                  {
                    label: 'Worktree',
                    value: detail?.run?.worktree_path ?? '—',
                    code: true
                  }
                ]}
              />

              {session && (
                <KeyValue label="Orca 会话" items={sessionKeyValue(session)} />
              )}

              {stageSteps.length > 0 && (
                <Stack gap="xs">
                  <Text weight="semibold" size="sm">
                    阶段状态
                  </Text>
                  <Table
                    label="阶段状态"
                    maxHeight="md"
                    columns={[
                      { key: 'stage', label: '阶段', width: 'md' },
                      { key: 'status', label: '状态', width: 'sm' },
                      { key: 'attempt', label: '尝试', width: 'xs' },
                      { key: 'duration', label: '耗时', width: 'sm' }
                    ]}
                    rows={stageSteps.map((step) => ({
                      key: `${step.stage}-${step.id}`,
                      cells: {
                        stage: stageLabel(step.stage),
                        status: `${STEP_STATUS_LABELS[step.status] ?? step.status}${
                          step.metrics?.orca_waiting_on_human ? ' · Orca等待人工' : ''
                        }`,
                        attempt: step.attempt ?? 1,
                        duration: formatDurationMs(step.metrics?.duration_ms)
                      }
                    }))}
                  />
                </Stack>
              )}

              <Row gap="xs" wrap align="center">
                <Text weight="semibold" size="sm">
                  最近日志预览
                </Text>
                {detail?.logs?.step_id && (
                  <Badge tone={stepStatusTone(detail.logs.step_status ?? 'PENDING')}>
                    {detail.logs.step_id} ·{' '}
                    {STEP_STATUS_LABELS[detail.logs.step_status ?? ''] ??
                      detail.logs.step_status ??
                      '—'}
                  </Badge>
                )}
              </Row>
              {logText ? (
                <CodeView label="最近日志" code={logText} maxHeight="md" wrap />
              ) : (
                <EmptyState
                  icon="file-text"
                  title="暂无日志预览"
                  description={
                    detail?.log_error
                      ? `读取日志失败：${detail.log_error}`
                      : '该 Step 尚未产生日志，或日志文件为空。'
                  }
                />
              )}

              <Row justify="between" align="center" wrap gap="xs">
                <Text muted size="xs">
                  后端：{activeBackendUrl}
                </Text>
                <Button
                  icon="open-external"
                  size="sm"
                  onPress={() => void openDashboard(detailRun.id)}
                >
                  打开完整 Web 看板
                </Button>
              </Row>
              {linkMessage && (
                <Text muted size="xs">
                  {linkMessage}
                </Text>
              )}
            </Stack>
          ) : (
            <Text muted size="sm">
              点击上方流水线查看进度、阶段状态与最近日志。
            </Text>
          )}
        </Card>
      )}
    </Stack>
  )
}
