import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { describeError, getQualityAnalytics, listRepos } from "../api/client";
import type { QualityAnalytics, RepoConfig } from "../api/types";
import {
  IconAlert,
  IconChart,
  IconRefresh,
  IconSpinner,
} from "../components/Icons";
import { formatDateTime, statusLabel } from "../utils/format";

function formatPercent(rate: number | null | undefined): string {
  if (rate === null || rate === undefined || Number.isNaN(rate)) return "—";
  return `${(rate * 100).toFixed(1)}%`;
}

function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return Number.isInteger(value) ? String(value) : value.toFixed(digits);
}

export function AnalyticsPage() {
  const [analytics, setAnalytics] = useState<QualityAnalytics | null>(null);
  const [repos, setRepos] = useState<RepoConfig[]>([]);
  const [repoFilter, setRepoFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listRepos()
      .then(setRepos)
      .catch(() => setRepos([]));
  }, []);

  const load = useCallback(
    async (showSpinner: boolean) => {
      if (showSpinner) setLoading(true);
      else setRefreshing(true);
      try {
        const data = await getQualityAnalytics({
          repo_id: repoFilter || undefined,
          limit: 100,
        });
        setAnalytics(data);
        setError(null);
      } catch (err) {
        setError(describeError(err));
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [repoFilter],
  );

  useEffect(() => {
    void load(true);
  }, [load]);

  const trendPoints = useMemo(() => {
    if (!analytics) return [];
    const chronological = [...analytics.trend].reverse();
    return chronological;
  }, [analytics]);

  const suggestions = useMemo(() => {
    if (!analytics) return [];
    const items: string[] = [];
    const { risk_score: risk, quality, summary } = analytics;
    const threshold = analytics.threshold;
    if (risk.sample_count === 0) {
      items.push("暂无有效风险分样本，建议先完成若干真实任务后再校准门禁阈值。");
      return items;
    }
    if (risk.avg !== null && risk.avg > threshold) {
      items.push(
        `当前平均风险分 ${risk.avg} 高于阈值 ${threshold}，人工介入率可能偏高；可结合命中分布评估适当提高阈值，或加强实现与审查 Prompt 规范。`,
      );
    } else if (risk.avg !== null && risk.sample_count >= 5 && risk.avg < threshold * 0.5) {
      items.push(
        `当前平均风险分 ${risk.avg} 明显低于阈值 ${threshold}，可考虑适当收紧阈值以更早拦截高风险变更。`,
      );
    }
    if (quality.request_changes_rate >= 0.3) {
      items.push(
        `人工打回率 ${formatPercent(quality.request_changes_rate)} 偏高，建议检查拆解/实现 Prompt 规范与仓库 Checklist，减少首轮返工。`,
      );
    }
    if (quality.rework_after_first_pass_count > 0) {
      items.push(
        `存在 ${quality.rework_after_first_pass_count} 个首次通过后返工的任务，建议复核这些任务的门禁命中与审查覆盖度。`,
      );
    }
    if (summary.waiting_human_runs > 0) {
      items.push(
        `当前仍有 ${summary.waiting_human_runs} 个任务等待人工处理，可优先清理待确认拆解/下一步/门禁决策。`,
      );
    }
    if (items.length === 0) {
      items.push("当前质量指标处于健康区间，建议保持默认阈值并持续观察分布变化。");
    }
    return items;
  }, [analytics]);

  const thresholdY = useMemo(() => {
    if (!analytics) return 0;
    const top = 16;
    const height = 150;
    const score = Math.min(100, Math.max(0, analytics.threshold));
    return top + ((100 - score) / 100) * height;
  }, [analytics]);

  if (loading && !analytics) {
    return (
      <div className="card">
        <div className="card-body inline-loading">
          <IconSpinner size={18} /> 正在加载质量与门禁统计数据…
        </div>
      </div>
    );
  }

  return (
    <div className="page-analytics">
      <div className="page-heading">
        <div>
          <h1>质量统计</h1>
          <p className="muted">
            统计历史 Run 的风险分分布、自动通过/人工打回率与各仓库质量表现，用于校准门禁阈值
          </p>
        </div>
        <div className="heading-actions">
          <div className="field-inline">
            <label>仓库</label>
            <select
              value={repoFilter}
              onChange={(event) => setRepoFilter(event.target.value)}
            >
              <option value="">全部仓库</option>
              {repos.map((repo) => (
                <option key={repo.id} value={repo.id}>
                  {repo.name} ({repo.id})
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void load(false)}
            disabled={refreshing}
          >
            {refreshing ? <IconSpinner size={14} /> : <IconRefresh size={14} />}
            刷新
          </button>
        </div>
      </div>

      {error && (
        <div className="alert alert-error">
          <IconAlert size={16} /> {error}
        </div>
      )}

      {analytics && (
        <>
          <div className="analytics-kpi-grid">
            <div className="analytics-kpi tone-blue">
              <span className="analytics-kpi-label">总 Run 数</span>
              <strong className="analytics-kpi-value">
                {analytics.summary.total_runs}
              </strong>
              <span className="analytics-kpi-sub">
                运行中 {analytics.summary.active_runs} · 待人工{" "}
                {analytics.summary.waiting_human_runs}
              </span>
            </div>
            <div className="analytics-kpi tone-green">
              <span className="analytics-kpi-label">已完成 / 已合并</span>
              <strong className="analytics-kpi-value">
                {analytics.summary.completed_runs}
                <span> / {analytics.summary.merged_runs}</span>
              </strong>
              <span className="analytics-kpi-sub">
                自动通过 {analytics.summary.auto_passed_runs} · 失败{" "}
                {analytics.summary.failed_runs}
              </span>
            </div>
            <div className="analytics-kpi tone-violet">
              <span className="analytics-kpi-label">自动通过率</span>
              <strong className="analytics-kpi-value">
                {formatPercent(analytics.quality.auto_pass_rate)}
              </strong>
              <span className="analytics-kpi-sub">
                自动通过 {analytics.quality.auto_pass_count} 条
              </span>
            </div>
            <div className="analytics-kpi tone-amber">
              <span className="analytics-kpi-label">人工打回率</span>
              <strong className="analytics-kpi-value">
                {formatPercent(analytics.quality.request_changes_rate)}
              </strong>
              <span className="analytics-kpi-sub">
                打回 {analytics.quality.request_changes_count} 条 · 首次通过后返工{" "}
                {analytics.quality.rework_after_first_pass_count}
              </span>
            </div>
            <div className="analytics-kpi tone-slate">
              <span className="analytics-kpi-label">平均风险分</span>
              <strong className="analytics-kpi-value">
                {formatNumber(analytics.risk_score.avg)}
                <span> / 阈值 {analytics.threshold}</span>
              </strong>
              <span className="analytics-kpi-sub">
                样本 {analytics.risk_score.sample_count} · 中位数{" "}
                {formatNumber(analytics.risk_score.median)}
              </span>
            </div>
            <div className="analytics-kpi tone-slate">
              <span className="analytics-kpi-label">平均迭代轮次</span>
              <strong className="analytics-kpi-value">
                {formatNumber(analytics.quality.avg_iterations)}
              </strong>
              <span className="analytics-kpi-sub">按全部匹配 Run 统计</span>
            </div>
          </div>

          <div className="analytics-charts-grid">
            <section className="card">
              <div className="card-header">
                <h3>
                  <IconChart size={16} /> 风险分分布
                </h3>
                <span className="muted small">
                  有效样本 {analytics.risk_score.sample_count}
                </span>
              </div>
              <div className="card-body">
                {(() => {
                  const maxCount = Math.max(
                    1,
                    ...analytics.risk_score.buckets.map((item) => item.count),
                  );
                  return (
                    <div className="risk-bucket-chart">
                      {analytics.risk_score.buckets.map((bucket) => (
                        <div className="risk-bucket-column" key={bucket.label}>
                          <span className="risk-bucket-count">{bucket.count}</span>
                          <div className="risk-bucket-track">
                            <div
                              className={`risk-bucket-bar ${
                                bucket.max >= analytics.threshold ? "high" : ""
                              }`}
                              style={{
                                height: `${Math.max(
                                  4,
                                  (bucket.count / maxCount) * 100,
                                )}%`,
                              }}
                            />
                          </div>
                          <span className="risk-bucket-label">{bucket.label}</span>
                        </div>
                      ))}
                    </div>
                  );
                })()}
                <p className="muted small analytics-chart-note">
                  风险分区间为闭区间；当前全局风险分阈值 {analytics.threshold}。
                </p>
              </div>
            </section>

            <section className="card">
              <div className="card-header">
                <h3>
                  <IconChart size={16} /> 近期 Run 风险分趋势
                </h3>
                <span className="muted small">共 {trendPoints.length} 条近期任务</span>
              </div>
              <div className="card-body">
                {(() => {
                  const scored = trendPoints
                    .map((item, index) => ({ item, index }))
                    .filter(({ item }) => item.risk_score !== null);
                  if (scored.length === 0) {
                    return (
                      <div className="analytics-empty">暂无风险分趋势数据</div>
                    );
                  }
                  const width = 620;
                  const height = 200;
                  const left = 36;
                  const right = 16;
                  const top = 16;
                  const chartHeight = 150;
                  const plotWidth = width - left - right;
                  const step =
                    trendPoints.length > 1
                      ? plotWidth / (trendPoints.length - 1)
                      : 0;
                  const xFor = (index: number) =>
                    left + (trendPoints.length > 1 ? index * step : plotWidth / 2);
                  const yFor = (score: number) =>
                    top +
                    ((100 - Math.min(100, Math.max(0, score))) / 100) *
                      chartHeight;
                  const linePoints = scored
                    .map(({ item, index }) => `${xFor(index)},${yFor(item.risk_score ?? 0)}`)
                    .join(" ");
                  return (
                    <div className="trend-chart-wrap">
                      <svg
                        viewBox={`0 0 ${width} ${height}`}
                        className="trend-chart"
                        role="img"
                        aria-label="近期 Run 风险分趋势图"
                      >
                        {[0, 25, 50, 75, 100].map((tick) => (
                          <g key={tick}>
                            <line
                              x1={left}
                              x2={width - right}
                              y1={yFor(tick)}
                              y2={yFor(tick)}
                              className="trend-grid-line"
                            />
                            <text
                              x={left - 8}
                              y={yFor(tick) + 4}
                              textAnchor="end"
                              className="trend-axis-text"
                            >
                              {tick}
                            </text>
                          </g>
                        ))}
                        <line
                          x1={left}
                          x2={width - right}
                          y1={thresholdY}
                          y2={thresholdY}
                          className="trend-threshold-line"
                        />
                        <text
                          x={width - right}
                          y={Math.max(12, thresholdY - 5)}
                          textAnchor="end"
                          className="trend-threshold-text"
                        >
                          阈值 {analytics.threshold}
                        </text>
                        <polyline
                          points={linePoints}
                          className="trend-line"
                        />
                        {scored.map(({ item, index }) => (
                          <circle
                            key={item.run_id}
                            cx={xFor(index)}
                            cy={yFor(item.risk_score ?? 0)}
                            r={4}
                            className={`trend-point ${
                              (item.risk_score ?? 0) > analytics.threshold
                                ? "high"
                                : "low"
                            }`}
                          >
                            <title>
                              {item.run_id} · {statusLabel(item.status)} · 风险分{" "}
                              {item.risk_score}
                            </title>
                          </circle>
                        ))}
                        {trendPoints.length > 0 && (
                          <>
                            <text
                              x={xFor(0)}
                              y={height - 6}
                              textAnchor="start"
                              className="trend-axis-text"
                            >
                              较早
                            </text>
                            <text
                              x={xFor(trendPoints.length - 1)}
                              y={height - 6}
                              textAnchor="end"
                              className="trend-axis-text"
                            >
                              最新
                            </text>
                          </>
                        )}
                      </svg>
                      <div className="trend-legend">
                        <span>
                          <span className="legend-dot low" /> 未超阈值
                        </span>
                        <span>
                          <span className="legend-dot high" /> 超阈值
                        </span>
                        <span>
                          <span className="legend-line" /> 阈值参考线
                        </span>
                      </div>
                    </div>
                  );
                })()}
              </div>
            </section>
          </div>

          <section className="card analytics-section">
            <div className="card-header">
              <h3>按仓库维度汇总</h3>
              <span className="muted small">共 {analytics.by_repo.length} 个仓库</span>
            </div>
            <div className="card-body">
              {analytics.by_repo.length === 0 ? (
                <div className="analytics-empty">暂无仓库维度数据</div>
              ) : (
                <div className="table-wrap">
                  <table className="runs-table analytics-table">
                    <thead>
                      <tr>
                        <th>仓库</th>
                        <th>任务数</th>
                        <th>平均风险分</th>
                        <th>打回 / 拒绝率</th>
                        <th>已合并数</th>
                      </tr>
                    </thead>
                    <tbody>
                      {analytics.by_repo.map((repoItem) => (
                        <tr key={repoItem.repo_id}>
                          <td>
                            <span className="repo-badge">{repoItem.repo_id}</span>
                          </td>
                          <td>{repoItem.total}</td>
                          <td>{formatNumber(repoItem.avg_risk_score)}</td>
                          <td>{formatPercent(repoItem.reject_or_rework_rate)}</td>
                          <td>{repoItem.merged_count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>

          <section className="card analytics-section">
            <div className="card-header">
              <h3>门禁阈值校准建议</h3>
              <span className="muted small">基于当前统计自动生成</span>
            </div>
            <div className="card-body">
              <ul className="calibration-list">
                {suggestions.map((item, index) => (
                  <li key={index}>
                    <IconAlert size={14} /> <span>{item}</span>
                  </li>
                ))}
              </ul>
            </div>
          </section>

          <section className="card analytics-section">
            <div className="card-header">
              <h3>近期 Run 明细</h3>
              <span className="muted small">最多展示最近 100 条</span>
            </div>
            <div className="card-body">
              {analytics.trend.length === 0 ? (
                <div className="analytics-empty">暂无任务记录</div>
              ) : (
                <div className="table-wrap">
                  <table className="runs-table analytics-table">
                    <thead>
                      <tr>
                        <th>Run ID</th>
                        <th>标题</th>
                        <th>仓库</th>
                        <th>状态</th>
                        <th>风险分</th>
                        <th>轮次</th>
                        <th>打回</th>
                        <th>创建时间</th>
                      </tr>
                    </thead>
                    <tbody>
                      {analytics.trend.map((item) => (
                        <tr key={item.run_id}>
                          <td className="mono small">
                            <Link
                              to={`/runs/${encodeURIComponent(item.run_id)}`}
                              className="run-id-link mono"
                            >
                              {item.run_id}
                            </Link>
                          </td>
                          <td>
                            <Link
                              to={`/runs/${encodeURIComponent(item.run_id)}`}
                              className="title-link"
                            >
                              {item.title}
                            </Link>
                          </td>
                          <td>
                            <span className="repo-badge">{item.repo_id}</span>
                          </td>
                          <td>{statusLabel(item.status)}</td>
                          <td>
                            {item.risk_score === null ? (
                              <span className="muted">—</span>
                            ) : (
                              <span
                                className={`risk-badge ${
                                  item.risk_score > analytics.threshold
                                    ? "risk-high"
                                    : "risk-low"
                                }`}
                              >
                                {item.risk_score}
                              </span>
                            )}
                          </td>
                          <td>第 {item.iterations} 轮</td>
                          <td>{item.had_changes_requested ? "是" : "否"}</td>
                          <td>{formatDateTime(item.created_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>
        </>
      )}
    </div>
  );
}
