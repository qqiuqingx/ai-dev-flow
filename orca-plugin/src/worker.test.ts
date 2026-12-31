// Runs src/worker.ts's activate(orca) against a mock host and a stubbed fetch.
import { assert, mockHost, mountWorker, test } from 'orca/testing'
import * as main from './worker'

type FetchCall = { url: string; init?: RequestInit }

function withEnvToken(value: string | undefined): () => void {
  const holder = globalThis as unknown as {
    process?: { env?: Record<string, string | undefined> }
  }
  const env = holder.process?.env
  if (!env) return () => {}
  const previous = env.AI_DEV_FLOW_API_TOKEN
  if (value === undefined) {
    delete env.AI_DEV_FLOW_API_TOKEN
  } else {
    env.AI_DEV_FLOW_API_TOKEN = value
  }
  return () => {
    if (previous === undefined) {
      delete env.AI_DEV_FLOW_API_TOKEN
    } else {
      env.AI_DEV_FLOW_API_TOKEN = previous
    }
  }
}

function installFetch(responder: (call: FetchCall) => { status?: number; body: unknown }) {
  const original = (globalThis as unknown as { fetch?: typeof fetch }).fetch
  const calls: FetchCall[] = []
  const stub = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input.toString()
    calls.push({ url, init })
    const { status = 200, body } = responder({ url, init })
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' }
    })
  }
  ;(globalThis as unknown as { fetch: typeof fetch }).fetch = stub as unknown as typeof fetch
  return {
    calls,
    restore: () => {
      if (original) {
        ;(globalThis as unknown as { fetch: typeof fetch }).fetch = original
      }
    }
  }
}

function okPayload(data: unknown) {
  return { code: 'OK', message: 'success', data }
}

function runItem(overrides: Record<string, unknown>) {
  return {
    id: 'run_1',
    title: '示例需求',
    repo_id: 'demo-repo',
    status: 'RUNNING',
    current_stage: 'implement',
    iteration: 1,
    created_at: '2026-12-30T00:00:00+08:00',
    ...overrides
  }
}

test('runs.list sends X-API-Token and aggregates needs-attention count', async () => {
  const restoreEnv = withEnvToken(undefined)
  const fetchStub = installFetch(() => ({
    body: okPayload({
      items: [
        runItem({ id: 'run_wait', title: '等待人工', status: 'WAITING_HUMAN' }),
        runItem({
          id: 'run_orca',
          title: 'Orca 等待',
          status: 'RUNNING',
          orca_waiting_on_human: true
        }),
        runItem({ id: 'run_plain', title: '正常执行' })
      ],
      total: 3,
      page: 1,
      page_size: 100
    })
  }))
  try {
    const host = mockHost({
      settings: { backendUrl: 'http://127.0.0.1:8000' },
      secrets: { apiToken: 'secret-token' }
    })
    const worker = await mountWorker(main, { host })
    const result = await worker.request('runs.list', {})
    assert.equal(result.ok, true)
    assert.equal(result.needsAttentionCount, 2)
    assert.equal(result.total, 3)
    assert.equal(result.hasToken, true)
    assert.equal(result.tokenSource, 'secret')
    assert.equal(result.runs?.length, 3)
    assert.equal(result.runs?.[0].needs_attention, true)
    assert.equal(result.runs?.[1].needs_attention, true)
    assert.equal(result.runs?.[2].needs_attention, false)
    assert.equal(fetchStub.calls.length, 1)
    assert.equal(fetchStub.calls[0].url, 'http://127.0.0.1:8000/api/v1/runs?page=1&page_size=100')
    const headers = fetchStub.calls[0].init?.headers as Record<string, string>
    assert.equal(headers['X-API-Token'], 'secret-token')
    assert.deepEqual(worker.refusals, [])
    await worker.deactivate()
  } finally {
    fetchStub.restore()
    restoreEnv()
  }
})

test('runs.list without a token returns NO_TOKEN and makes no request', async () => {
  const restoreEnv = withEnvToken(undefined)
  const fetchStub = installFetch(() => ({ body: okPayload({ items: [], total: 0 }) }))
  try {
    const host = mockHost({
      settings: { backendUrl: 'http://127.0.0.1:8000' },
      secrets: {}
    })
    const worker = await mountWorker(main, { host })
    const result = await worker.request('runs.list', {})
    assert.equal(result.ok, false)
    assert.equal(result.code, 'NO_TOKEN')
    assert.match(result.error ?? '', /API Token/)
    assert.equal(fetchStub.calls.length, 0)
    await worker.deactivate()
  } finally {
    fetchStub.restore()
    restoreEnv()
  }
})

test('run.detail fetches run detail and recent log preview', async () => {
  const restoreEnv = withEnvToken('env-token')
  const fetchStub = installFetch(({ url }) => {
    if (url.includes('/logs?')) {
      return {
        body: okPayload({
          step_id: 'step_2',
          step_status: 'RUNNING',
          lines: [
            { seq: 1, stream: 'system', level: 'info', text: 'stage start' },
            { seq: 2, stream: 'stdout', level: 'info', text: 'building feature' }
          ]
        })
      }
    }
    return {
      body: okPayload(
        runItem({
          id: 'run_1',
          title: '详情测试',
          steps: [
            { id: 'step_1', stage: 'decompose', status: 'SUCCEEDED', attempt: 1 },
            {
              id: 'step_2',
              stage: 'implement',
              status: 'RUNNING',
              attempt: 1,
              metrics: { duration_ms: 1200 }
            }
          ]
        })
      )
    }
  })
  try {
    const host = mockHost({
      settings: { backendUrl: 'http://localhost:8000/' },
      secrets: {}
    })
    const worker = await mountWorker(main, { host })
    const result = await worker.request('run.detail', { runId: 'run_1' })
    assert.equal(result.ok, true)
    assert.equal(result.run?.id, 'run_1')
    assert.equal(result.logs?.step_id, 'step_2')
    assert.equal(result.logs?.lines?.length, 2)
    assert.equal(fetchStub.calls.length, 2)
    assert.equal(
      fetchStub.calls[0].url,
      'http://localhost:8000/api/v1/runs/run_1'
    )
    assert.equal(
      fetchStub.calls[1].url,
      'http://localhost:8000/api/v1/runs/run_1/steps/step_2/logs?tail=true&limit=25'
    )
    const headers = fetchStub.calls[0].init?.headers as Record<string, string>
    assert.equal(headers['X-API-Token'], 'env-token')
    await worker.deactivate()
  } finally {
    fetchStub.restore()
    restoreEnv()
  }
})

test('401 responses surface an actionable token error', async () => {
  const restoreEnv = withEnvToken(undefined)
  const fetchStub = installFetch(() => ({
    status: 401,
    body: { code: 'UNAUTHORIZED', message: '缺少或无效的 API Token' }
  }))
  try {
    const host = mockHost({
      settings: { backendUrl: 'http://127.0.0.1:8000' },
      secrets: { apiToken: 'stale-token' }
    })
    const worker = await mountWorker(main, { host })
    const result = await worker.request('runs.list', {})
    assert.equal(result.ok, false)
    assert.equal(result.code, 'UNAUTHORIZED')
    assert.match(result.error ?? '', /data\/\.api_token/)
    await worker.deactivate()
  } finally {
    fetchStub.restore()
    restoreEnv()
  }
})

test('config.save validates URL and stores token in secrets', async () => {
  const restoreEnv = withEnvToken(undefined)
  const fetchStub = installFetch(() => ({ body: okPayload({ items: [], total: 0 }) }))
  try {
    const host = mockHost({
      settings: { backendUrl: 'http://127.0.0.1:8000' },
      secrets: {}
    })
    const worker = await mountWorker(main, { host })
    const initial = await worker.request('config.get')
    assert.equal(initial.backendUrl, 'http://127.0.0.1:8000')
    assert.equal(initial.hasToken, false)
    assert.equal(initial.tokenSource, 'none')

    const bad = await worker.request('config.save', {
      backendUrl: 'ftp://127.0.0.1:8000'
    })
    assert.equal(bad.ok, false)
    assert.equal(bad.code, 'INVALID_BACKEND_URL')

    const saved = await worker.request('config.save', {
      backendUrl: 'http://127.0.0.1:8123/',
      apiToken: '  tok-123  '
    })
    assert.equal(saved.ok, true)
    assert.equal(saved.backendUrl, 'http://127.0.0.1:8123')
    assert.equal(saved.hasToken, true)
    assert.equal(saved.tokenSource, 'secret')
    assert.equal(host.data().settings.backendUrl, 'http://127.0.0.1:8123')
    assert.equal(host.data().secrets.apiToken, 'tok-123')

    const cleared = await worker.request('config.save', { clearToken: true })
    assert.equal(cleared.ok, true)
    assert.equal(cleared.hasToken, false)
    assert.equal(host.data().secrets.apiToken, undefined)
    await worker.deactivate()
  } finally {
    fetchStub.restore()
    restoreEnv()
  }
})
