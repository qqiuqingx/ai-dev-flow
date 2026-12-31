// `orca plugin test .` runs this in Node with the same runtime and checks Orca uses.
import { assert, mockHost, mount, test } from 'orca/testing'
import * as panel from './panel'

const RUNS_RESPONSE = {
  ok: true,
  backendUrl: 'http://127.0.0.1:8000',
  hasToken: true,
  tokenSource: 'secret',
  needsAttentionCount: 2,
  total: 2,
  runs: [
    {
      id: 'run_wait',
      title: '待我介入的流水线',
      repo_id: 'demo-repo',
      status: 'WAITING_HUMAN',
      current_stage: 'gate_eval',
      iteration: 1,
      needs_attention: true,
      orca_waiting_on_human: false
    },
    {
      id: 'run_orca',
      title: '普通运行中的流水线',
      repo_id: 'demo-repo',
      status: 'RUNNING',
      current_stage: 'implement',
      iteration: 1,
      needs_attention: true,
      orca_waiting_on_human: true,
      orca_session: {
        dispatch_id: 'disp-1',
        run_id: 'orca-run-1',
        worker_state: 'running',
        waiting_on_human: true,
        wait_reason: 'interactive prompt',
        wait_question: '是否继续？'
      }
    }
  ]
}

const DETAIL_RESPONSE = {
  ok: true,
  log_error: null,
  run: {
    id: 'run_orca',
    title: '普通运行中的流水线',
    repo_id: 'demo-repo',
    status: 'RUNNING',
    current_stage: 'implement',
    iteration: 1,
    duration_ms: 1500,
    worktree_path: '/tmp/worktree/run_orca',
    orca_waiting_on_human: true,
    orca_session: {
      dispatch_id: 'disp-1',
      run_id: 'orca-run-1',
      worker_state: 'running',
      waiting_on_human: true,
      wait_reason: 'interactive prompt',
      wait_question: '是否继续？'
    },
    steps: [
      { id: 'step_1', stage: 'fetch_input', status: 'SUCCEEDED', attempt: 1 },
      {
        id: 'step_2',
        stage: 'implement',
        status: 'RUNNING',
        attempt: 1,
        metrics: { duration_ms: 800, orca_dispatch_id: 'disp-1' }
      }
    ]
  },
  logs: {
    step_id: 'step_2',
    step_status: 'RUNNING',
    lines: [
      { seq: 1, stream: 'system', level: 'info', text: 'stage start' },
      { seq: 2, stream: 'stdout', level: 'info', text: '构建成功 awaiting human' }
    ]
  }
}

const CONFIG_RESPONSE = {
  ok: true,
  backendUrl: 'http://127.0.0.1:8000',
  hasToken: true,
  tokenSource: 'secret',
  secretsProtection: 'os-keyring'
}

test('renders runs, attention count, filters and detail with logs', async () => {
  const host = mockHost({
    settings: { backendUrl: 'http://127.0.0.1:8000' },
    secrets: { apiToken: 'token' },
    results: {
      'shell.openExternal': { opened: true }
    },
    requests: {
      'runs.list': RUNS_RESPONSE,
      'run.detail': DETAIL_RESPONSE,
      'config.get': CONFIG_RESPONSE
    }
  })
  const view = await mount(panel, { host })
  assert.ok(view.find({ text: /待我介入 2/ }))
  assert.ok(view.find({ text: /待我介入的流水线/ }))
  assert.ok(view.find({ text: /普通运行中的流水线/ }))

  // Status filter: only the needs-attention list remains for "运行中 / 排队中".
  await view.select({ label: '状态筛选' }, 'running')
  assert.equal(view.find({ text: /待我介入的流水线/ }), null)
  assert.ok(view.find({ text: /普通运行中的流水线/ }))
  await view.select({ label: '状态筛选' }, 'all')

  // Selecting a run loads detail, stage table and recent logs.
  await view.press({ text: /普通运行中的流水线/ })
  assert.ok(view.find({ text: /阶段状态/ }))
  assert.ok(view.find({ text: /最近日志/ }))
  assert.ok(view.find({ text: /构建成功 awaiting human/ }))
  assert.ok(view.find({ text: /Orca 等待人工回复/ }))

  await view.press({ text: '打开完整 Web 看板' })
  const openCalls = host.callsOf('shell.openExternal') as { url: string }[]
  assert.equal(openCalls.length, 1)
  assert.equal(openCalls[0].url, 'http://127.0.0.1:8000/runs/run_orca')
  assert.deepEqual(view.errors, [])
  assert.deepEqual(view.refusals, [])
  await view.unmount()
})

test('shows connection settings and saves backend URL and token', async () => {
  let saved: unknown = null
  const host = mockHost({
    settings: { backendUrl: 'http://127.0.0.1:8000' },
    secrets: { apiToken: 'old-token' },
    requests: {
      'runs.list': RUNS_RESPONSE,
      'config.get': CONFIG_RESPONSE,
      'config.save': (input) => {
        saved = input
        return {
          ok: true,
          backendUrl: 'http://127.0.0.1:8123',
          hasToken: true,
          tokenSource: 'secret',
          secretsProtection: 'os-keyring'
        }
      }
    }
  })
  const view = await mount(panel, { host })
  await view.press({ label: '连接设置' })
  assert.ok(view.find({ label: '后端地址' }))
  assert.ok(view.find({ label: 'API Token' }))
  await view.type({ label: '后端地址' }, 'http://127.0.0.1:8123', { replace: true })
  await view.type({ label: 'API Token' }, 'new-token', { replace: true })
  await view.press({ text: '保存连接设置' })
  assert.deepEqual(saved, {
    backendUrl: 'http://127.0.0.1:8123',
    apiToken: 'new-token',
    clearToken: false
  })
  assert.deepEqual(view.errors, [])
  await view.unmount()
})

test('shows a friendly error when the backend is not configured', async () => {
  const host = mockHost({
    settings: { backendUrl: 'http://127.0.0.1:8000' },
    secrets: {},
    requests: {
      'runs.list': {
        ok: false,
        code: 'NO_TOKEN',
        error: '未配置 API Token：请在面板的“连接设置”中粘贴令牌。',
        backendUrl: 'http://127.0.0.1:8000',
        hasToken: false,
        tokenSource: 'none',
        needsAttentionCount: 0,
        total: 0,
        runs: []
      },
      'config.get': {
        ok: true,
        backendUrl: 'http://127.0.0.1:8000',
        hasToken: false,
        tokenSource: 'none',
        secretsProtection: 'os-keyring'
      }
    }
  })
  const view = await mount(panel, { host })
  assert.ok(view.find({ text: /加载失败/ }))
  assert.ok(view.find({ text: /未配置 API Token/ }))
  assert.deepEqual(view.errors, [])
  await view.unmount()
})
