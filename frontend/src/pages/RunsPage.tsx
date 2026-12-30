import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  describeError,
  listRepos,
  listRunGroups,
  listRuns,
} from "../api/client";
import type { RepoConfig, RunGroup, RunSummary, RunStatus } from "../api/types";
import { StatusBadge } from "../components/StatusBadge";
import {
  IconAlert,
  IconCheck,
  IconClock,
  IconLayers,
  IconMerge,
  IconRefresh,
  IconSearch,
  IconSpinner,
  IconX,
} from "../components/Icons";
import {
  AGENT_STAGE_LABELS,
  STAGE_LABELS,
  formatDuration,
  formatTime,
  riskTone,
  stageLabel,
} from "../utils/format";

interface FilterState {
  status: string;
  repoId: string;
  keyword: string;
  groupId: string;
}

const GROUP_STATUS_LABELS: Record<string, string> = {
  RUNNING: "进行中",
  WAITING: "待人工处理",
  MERGED: "全部已合并",
  FAILED: "全部失败",
  COMPLETED: "已完成",
  PARTIAL: "部分完成",
  EMPTY: "空任务组",
};

function groupStatusTone(status: string): string {
  if (status === "RUNNING") return "tone-blue";
  if (status === "WAITING" || status === "PARTIAL") return "tone-amber";
  if (status === "MERGED") return "tone-violet";
  if (status === "FAILED") return "tone-red";
  if (status === "COMPLETED") return "tone-green";
  return "tone-slate";
}

interface StatsState {
  running: number | null;
  waiting: number | null;
  autoPassed: number | null;
  merged: number | null;
  failed: number | null;
}

const EMPTY_STATS: StatsState = {
  running: null,
  waiting: null,
  autoPassed: null,
  merged: null,
  failed: null,
};

const STATUS_GROUPS: { value: string; label: string }[] = [
  { value: "QUEUED,RUNNING", label: "运行中 / 排队" },
  {
    value: "WAITING_DECOMPOSE_CONFIRM,WAITING_NEXT_STEP,WAITING_HUMAN",
    label: "待人工介入",
  },
  { value: "WAITING_NEXT_STEP", label: "待人工推进" },
  { value: "AUTO_PASSED", label: "自动通过" },
  { value: "MERGED", label: "已合并" },
  { value: "FAILED", label: "失败" },
  { value: "REJECTED", label: "已拒绝" },
  { value: "CANCELLED", label: "已中止" },
];

const INDIVIDUAL_STATUSES: { value: RunStatus; label: string }[] = [
  { value: "QUEUED", label: "排队中" },
  { value: "RUNNING", label: "运行中" },
  { value: "WAITING_DECOMPOSE_CONFIRM", label: "待确认拆解" },
  { value: "WAITING_NEXT_STEP", label: "等待下一步" },
  { value: "WAITING_HUMAN", label: "待人工介入" },
  { value: "AUTO_PASSED", label: "自动通过" },
  { value: "MERGED", label: "已合并" },
  { value: "FAILED", label: "失败" },
  { value: "REJECTED", label: "已拒绝" },
  { value: "CANCELLED", label: "已中止" },
];

export function RunsPage() {
  const [filters, setFilters] = useState<FilterState>({
    status: "",
    repoId: "",
    keyword: "",
    groupId: "",
  });
  const [keywordInput, setKeywordInput] = useState("");
  const [page, setPage] = useState(1);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [pageSize] = useState(20);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [repos, setRepos] = useState<RepoConfig[]>([]);
  const [groups, setGroups] = useState<RunGroup[]>([]);
  const [stats, setStats] = useState<StatsState>(EMPTY_STATS);

  const requestSeq = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setFilters((prev) => {
        if (prev.keyword === keywordInput.trim()) return prev;
        return { ...prev, keyword: keywordInput.trim() };
      });
      setPage(1);
    }, 350);
    return () => window.clearTimeout(timer);
  }, [keywordInput]);

  useEffect(() => {
    listRepos()
      .then(setRepos)
      .catch(() => setRepos([]));
  }, []);

  const loadStats = useCallback(async () => {
    try {
      const [running, waiting, autoPassed, merged, failed] = await Promise.all([
        listRuns({ status: "QUEUED,RUNNING", page: 1, page_size: 1 }),
        listRuns({
          status: "WAITING_DECOMPOSE_CONFIRM,WAITING_NEXT_STEP,WAITING_HUMAN",
          page: 1,
          page_size: 1,
        }),
        listRuns({ status: "AUTO_PASSED", page: 1, page_size: 1 }),
        listRuns({ status: "MERGED", page: 1, page_size: 1 }),
        listRuns({ status: "FAILED", page: 1, page_size: 1 }),
      ]);
      setStats({
        running: running.total,
        waiting: waiting.total,
        autoPassed: autoPassed.total,
        merged: merged.total,
        failed: failed.total,
      });
    } catch {
      // 统计失败不影响主列表展示
    }
  }, []);

  const loadGroups = useCallback(async () => {
    try {
      const data = await listRunGroups({ page: 1, page_size: 50 });
      setGroups(data.items);
    } catch {
      // 任务组加载失败不影响主列表
    }
  }, []);

  const loadRuns = useCallback(
    async (showSpinner: boolean) => {
      const seq = ++requestSeq.current;
      if (showSpinner) {
        setLoading(true);
      } else {
        setRefreshing(true);
      }
      try {
        const data = await listRuns({
          status: filters.status || undefined,
          repo_id: filters.repoId || undefined,
          keyword: filters.keyword || undefined,
          group_id: filters.groupId || undefined,
          page,
          page_size: pageSize,
        });
        if (seq !== requestSeq.current) return;
        setRuns(data.items);
        setTotal(data.total);
        setError(null);
      } catch (err) {
        if (seq !== requestSeq.current) return;
        setError(describeError(err));
      } finally {
        if (seq === requestSeq.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [
      filters.status,
      filters.repoId,
      filters.keyword,
      filters.groupId,
      page,
      pageSize,
    ],
  );

  useEffect(() => {
    void loadRuns(true);
    void loadStats();
    void loadGroups();
  }, [loadRuns, loadStats, loadGroups]);

  const refreshAll = useCallback(async () => {
    await Promise.all([loadRuns(false), loadStats(), loadGroups()]);
  }, [loadRuns, loadStats, loadGroups]);

  const hasActive = useMemo(
    () =>
      runs.some((run) => run.status === "QUEUED" || run.status === "RUNNING") ||
      (stats.running !== null && stats.running > 0),
    [runs, stats.running],
  );

  useEffect(() => {
    if (!hasActive) return;
    const timer = window.setInterval(() => {
      void refreshAll();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActive, refreshAll]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  const applyStatus = (status: string) => {
    setFilters((prev) => ({ ...prev, status }));
    setPage(1);
  };

  const applyGroupFilter = (groupId: string) => {
    setFilters((prev) => ({ ...prev, groupId }));
    setPage(1);
  };

  const statCards = [
    {
      key: "running",
      label: "运行中",
      value: stats.running,
      status: "QUEUED,RUNNING",
      tone: "blue",
      icon: <IconClock size={18} />,
    },
    {
      key: "waiting",
      label: "待人工介入",
      value: stats.waiting,
      status: "WAITING_DECOMPOSE_CONFIRM,WAITING_NEXT_STEP,WAITING_HUMAN",
      tone: "amber",
      icon: <IconAlert size={18} />,
    },
    {
      key: "autoPassed",
      label: "自动通过",
      value: stats.autoPassed,
      status: "AUTO_PASSED",
      tone: "green",
      icon: <IconCheck size={18} />,
    },
    {
      key: "merged",
      label: "已合并",
      value: stats.merged,
      status: "MERGED",
      tone: "violet",
      icon: <IconMerge size={18} />,
    },
    {
      key: "failed",
      label: "失败",
      value: stats.failed,
      status: "FAILED",
      tone: "red",
      icon: <IconX size={18} />,
    },
  ];

  return (
    <div className="page-runs">
      <div className="page-heading">
        <div>
          <h1>任务列表</h1>
          <p className="muted">
            管理需求研发流水线，查看实时日志、Diff、审查与门禁结果并执行人工决策
          </p>
        </div>
        <div className="heading-actions">
          {hasActive && (
            <span className="live-indicator">
              <span className="live-dot" /> 运行中自动刷新
            </span>
          )}
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void refreshAll()}
            disabled={refreshing}
          >
            {refreshing ? <IconSpinner size={14} /> : <IconRefresh size={14} />}
            刷新
          </button>
        </div>
      </div>

      <div className="stats-grid">
        {statCards.map((card) => (
          <button
            key={card.key}
            type="button"
            className={`stat-card tone-${card.tone} ${
              filters.status === card.status ? "active" : ""
            }`}
            onClick={() => applyStatus(filters.status === card.status ? "" : card.status)}
          >
            <span className="stat-icon">{card.icon}</span>
            <span className="stat-body">
              <span className="stat-label">{card.label}</span>
              <span className="stat-value">
                {card.value === null ? "—" : card.value}
              </span>
            </span>
          </button>
        ))}
      </div>

      {groups.length > 0 && (
        <section className="card groups-section">
          <div className="card-header">
            <h3>
              <IconLayers size={16} /> 跨仓任务组
            </h3>
            <span className="muted small">
              共 {groups.length} 组 · 点击子任务标签可直达详情
            </span>
          </div>
          <div className="card-body group-grid">
            {groups.map((group) => {
              const total = group.summary.total || 1;
              const progress = Math.min(
                100,
                Math.round((group.summary.completed / total) * 100),
              );
              const activeFilter = filters.groupId === group.id;
              return (
                <div
                  key={group.id}
                  className={`group-card ${activeFilter ? "active" : ""}`}
                >
                  <div className="group-card-head">
                    <div className="group-card-title">
                      <strong>{group.title}</strong>
                      <code>{group.id}</code>
                    </div>
                    <span
                      className={`badge badge-compact ${groupStatusTone(
                        group.summary.overall_status,
                      )}`}
                    >
                      {GROUP_STATUS_LABELS[group.summary.overall_status] ??
                        group.summary.overall_status}
                    </span>
                  </div>
                  <div className="muted small">
                    {group.source_type === "jira" ? `Jira ${group.source_key ?? ""}` : "手动需求"}{" "}
                    · {group.summary.total} 个仓库
                  </div>
                  <div className="group-progress" aria-label="任务组整体进度">
                    <div
                      className="group-progress-fill"
                      style={{ width: `${progress}%` }}
                    />
                  </div>
                  <div className="group-progress-meta muted small">
                    已完成 {group.summary.completed} / {group.summary.total} · 合并{" "}
                    {group.summary.merged} · 待人工 {group.summary.waiting} · 失败{" "}
                    {group.summary.failed}
                  </div>
                  <div className="group-children">
                    {group.runs.map((run) => (
                      <Link
                        key={run.id}
                        to={`/runs/${encodeURIComponent(run.id)}`}
                        className="group-child-chip"
                        title={`${run.title} (${run.id})`}
                      >
                        <span className="mono">{run.repo_id}</span>
                        <StatusBadge status={run.status} compact showDot={false} />
                      </Link>
                    ))}
                  </div>
                  <div className="group-card-actions">
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() =>
                        applyGroupFilter(activeFilter ? "" : group.id)
                      }
                    >
                      {activeFilter ? "取消筛选" : "筛选该组任务"}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <div className="card">
        <div className="toolbar">
          <div className="filters">
            <div className="field-inline">
              <label>状态</label>
              <select
                value={filters.status}
                onChange={(event) => applyStatus(event.target.value)}
              >
                <option value="">全部状态</option>
                <optgroup label="状态分组">
                  {STATUS_GROUPS.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </optgroup>
                <optgroup label="单状态">
                  {INDIVIDUAL_STATUSES.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </optgroup>
              </select>
            </div>
            <div className="field-inline">
              <label>仓库</label>
              <select
                value={filters.repoId}
                onChange={(event) => {
                  setFilters((prev) => ({ ...prev, repoId: event.target.value }));
                  setPage(1);
                }}
              >
                <option value="">全部仓库</option>
                {repos.map((repo) => (
                  <option key={repo.id} value={repo.id}>
                    {repo.name} ({repo.id})
                  </option>
                ))}
              </select>
            </div>
            {groups.length > 0 && (
              <div className="field-inline">
                <label>任务组</label>
                <select
                  value={filters.groupId}
                  onChange={(event) => applyGroupFilter(event.target.value)}
                >
                  <option value="">全部任务组</option>
                  {groups.map((group) => (
                    <option key={group.id} value={group.id}>
                      {group.title} ({group.id})
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="field-inline search-field">
              <label>关键字</label>
              <div className="search-input-wrap">
                <IconSearch size={14} />
                <input
                  type="text"
                  value={keywordInput}
                  placeholder="搜索 Run ID / Jira 单号 / 标题"
                  onChange={(event) => setKeywordInput(event.target.value)}
                />
              </div>
            </div>
            {(filters.status ||
              filters.repoId ||
              filters.groupId ||
              filters.keyword ||
              keywordInput) && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  setKeywordInput("");
                  setFilters({ status: "", repoId: "", keyword: "", groupId: "" });
                  setPage(1);
                }}
              >
                重置筛选
              </button>
            )}
          </div>
        </div>

        {error && (
          <div className="alert alert-error" style={{ margin: "0 20px 16px" }}>
            <IconAlert size={16} /> {error}
          </div>
        )}

        <div className="table-wrap">
          <table className="runs-table">
            <thead>
              <tr>
                <th>Run ID</th>
                <th>来源</th>
                <th>标题</th>
                <th>仓库 &amp; 分支</th>
                <th>当前阶段</th>
                <th>轮次</th>
                <th>风险分</th>
                <th>Agent 组合</th>
                <th>耗时</th>
                <th>状态</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {loading && runs.length === 0 && (
                <tr>
                  <td colSpan={11} className="table-empty">
                    <IconSpinner size={18} /> 正在加载任务列表…
                  </td>
                </tr>
              )}
              {!loading && runs.length === 0 && (
                <tr>
                  <td colSpan={11} className="table-empty">
                    <div className="empty-state">
                      <IconTerminalPlaceholder />
                      <strong>暂无符合条件的任务</strong>
                      <span className="muted">点击右上角「新建任务」创建第一条需求研发流水线</span>
                    </div>
                  </td>
                </tr>
              )}
              {runs.map((run) => (
                <tr key={run.id}>
                  <td>
                    <Link to={`/runs/${encodeURIComponent(run.id)}`} className="run-id-link mono">
                      {run.id}
                    </Link>
                    <div className="muted small">{formatTime(run.created_at)}</div>
                  </td>
                  <td>
                    {run.source_type === "jira" ? (
                      <span className="source-cell">
                        <span className="badge tone-blue badge-compact">Jira</span>
                        <span className="mono small">{run.source_key}</span>
                      </span>
                    ) : (
                      <span className="badge tone-slate badge-compact">手动</span>
                    )}
                  </td>
                  <td className="title-cell">
                    <div className="title-cell-inner">
                      <Link to={`/runs/${encodeURIComponent(run.id)}`} className="title-link">
                        {run.title}
                      </Link>
                      {run.group_id && (
                        <span
                          className="badge tone-violet badge-compact"
                          title={`跨仓任务组 ${run.group_id}`}
                        >
                          跨仓
                        </span>
                      )}
                    </div>
                  </td>
                  <td>
                    <div className="branch-cell">
                      <span className="repo-badge">{run.repo_id}</span>
                      <span className="mono small muted">
                        {run.base_branch}
                        {run.feature_branch ? ` ← ${run.feature_branch}` : ""}
                      </span>
                    </div>
                  </td>
                  <td>
                    <span className="stage-cell">
                      {run.current_stage ? stageLabel(run.current_stage) : "—"}
                    </span>
                  </td>
                  <td>第 {run.iteration} 轮</td>
                  <td>
                    {run.risk_score === null || run.risk_score === undefined ? (
                      <span className="muted">—</span>
                    ) : (
                      <span className={`risk-badge ${riskTone(run.risk_score)}`}>
                        {run.risk_score}
                      </span>
                    )}
                  </td>
                  <td>
                    <div className="agent-summary">
                      {(["decompose", "implement", "review"] as const).map((stage) => (
                        <span key={stage} title={AGENT_STAGE_LABELS[stage]}>
                          <em>{stage === "decompose" ? "拆" : stage === "implement" ? "实" : "审"}</em>
                          {run.stage_agents?.[stage] ?? "—"}
                        </span>
                      ))}
                    </div>
                  </td>
                  <td>{formatDuration(run.duration_ms)}</td>
                  <td>
                    <StatusBadge status={run.status} compact />
                  </td>
                  <td>
                    <Link
                      to={`/runs/${encodeURIComponent(run.id)}`}
                      className="btn btn-ghost btn-sm"
                    >
                      查看详情 →
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="pagination">
          <span className="muted small">
            共 {total} 条 · 第 {totalPages === 0 ? 0 : page} / {totalPages} 页
          </span>
          <div className="pagination-buttons">
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={page <= 1}
              onClick={() => setPage((value) => Math.max(1, value - 1))}
            >
              上一页
            </button>
            {Array.from({ length: totalPages }, (_, index) => index + 1)
              .filter(
                (item) => item === 1 || item === totalPages || Math.abs(item - page) <= 2,
              )
              .map((item, index, array) => (
                <span key={item} className="pagination-item">
                  {index > 0 && array[index - 1] !== item - 1 && (
                    <span className="muted">…</span>
                  )}
                  <button
                    type="button"
                    className={`btn btn-sm ${
                      item === page ? "btn-primary" : "btn-secondary"
                    }`}
                    onClick={() => setPage(item)}
                  >
                    {item}
                  </button>
                </span>
              ))}
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={page >= totalPages}
              onClick={() => setPage((value) => Math.min(totalPages, value + 1))}
            >
              下一页
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function IconTerminalPlaceholder() {
  return (
    <span className="empty-icon">
      <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2" y="3" width="20" height="18" rx="2.5" />
        <path d="m5 7 5 5-5 5M12 17h7" />
      </svg>
    </span>
  );
}
