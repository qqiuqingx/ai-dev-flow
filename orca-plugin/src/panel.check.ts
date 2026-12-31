// `orca plugin check` renders the panel once per scenario, each with the worker on a fresh host.
import { defineCheck } from 'orca/testing'

const runs = [
  {
    id: 'run_orca',
    title: '订单查询接口新增渠道过滤参数',
    repo_id: 'order-service',
    source_key: 'PROJ-1234',
    status: 'RUNNING',
    current_stage: 'implement',
    iteration: 1,
    needs_attention: true,
    orca_waiting_on_human: true,
    orca_session: {
      dispatch_id: 'disp-demo-1',
      run_id: 'orca-run-1',
      worker_state: 'running',
      waiting_on_human: true,
      wait_reason: 'interactive prompt',
      wait_question: '是否允许执行验证命令？'
    }
  },
  {
    id: 'run_wait',
    title: '支付回调幂等性改造',
    repo_id: 'pay-service',
    source_key: 'PROJ-5678',
    status: 'WAITING_DECOMPOSE_CONFIRM',
    current_stage: 'decompose',
    iteration: 1,
    needs_attention: true,
    orca_waiting_on_human: false
  },
  {
    id: 'run_done',
    title: '日志字段脱敏',
    repo_id: 'common-lib',
    status: 'MERGED',
    current_stage: 'gate_eval',
    iteration: 1,
    needs_attention: false
  }
]

export default defineCheck({
  empty: {
    requests: {
      'runs.list': {
        ok: true,
        backendUrl: 'http://127.0.0.1:8000',
        hasToken: true,
        tokenSource: 'secret',
        needsAttentionCount: 0,
        total: 0,
        runs: []
      },
      'config.get': {
        ok: true,
        backendUrl: 'http://127.0.0.1:8000',
        hasToken: true,
        tokenSource: 'secret',
        secretsProtection: 'os-keyring'
      }
    }
  },
  busy: {
    settings: { backendUrl: 'http://127.0.0.1:8000' },
    secrets: { apiToken: 'demo-token' },
    requests: {
      'runs.list': {
        ok: true,
        backendUrl: 'http://127.0.0.1:8000',
        hasToken: true,
        tokenSource: 'secret',
        needsAttentionCount: 2,
        total: 3,
        runs
      },
      'config.get': {
        ok: true,
        backendUrl: 'http://127.0.0.1:8000',
        hasToken: true,
        tokenSource: 'secret',
        secretsProtection: 'os-keyring'
      }
    }
  },
  no_token: {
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
  }
})
