import { useEffect, useMemo, useState } from "react";
import {
  ApiError,
  describeError,
  getGateArtifact,
  getReviewArtifact,
} from "../api/client";
import type { GateDecision, ReviewQuestion, ReviewReport, RunDetail } from "../api/types";
import {
  SEVERITY_ORDER,
  formatJsonShort,
  formatTime,
  severityLabel,
  shortHash,
} from "../utils/format";
import {
  IconAlert,
  IconCheck,
  IconMerge,
  IconShield,
  IconSpinner,
  IconX,
} from "./Icons";

interface ReviewGateTabProps {
  run: RunDetail;
  iteration: number;
}

function severityRank(severity: string): number {
  const index = SEVERITY_ORDER.indexOf(severity);
  return index === -1 ? SEVERITY_ORDER.length : index;
}

const CHECKLIST_STATUS_LABELS: Record<string, string> = {
  pass: "通过",
  warn: "警告",
  fail: "未通过",
  na: "不适用",
};

const CHECKLIST_STATUS_TONES: Record<string, string> = {
  pass: "tone-green",
  warn: "tone-amber",
  fail: "tone-red",
  na: "tone-slate",
};

function RuleValue({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="muted">—</span>;
  return <code className="value-code">{formatJsonShort(value)}</code>;
}

export function ReviewGateTab({ run, iteration }: ReviewGateTabProps) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [review, setReview] = useState<ReviewReport | null>(null);
  const [gate, setGate] = useState<GateDecision | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        const [reviewResult, gateResult] = await Promise.allSettled([
          getReviewArtifact(run.id, iteration),
          getGateArtifact(run.id, iteration),
        ]);
        if (cancelled) return;
        if (reviewResult.status === "fulfilled") {
          setReview(reviewResult.value.content);
        } else if (
          reviewResult.reason instanceof ApiError &&
          reviewResult.reason.status === 404
        ) {
          setReview(null);
        } else {
          throw reviewResult.reason;
        }
        if (gateResult.status === "fulfilled") {
          setGate(gateResult.value.content);
        } else if (
          gateResult.reason instanceof ApiError &&
          gateResult.reason.status === 404
        ) {
          setGate(null);
        } else {
          throw gateResult.reason;
        }
      } catch (err) {
        if (!cancelled) setError(describeError(err));
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [run.id, iteration, run.updated_at]);

  const sortedQuestions = useMemo<ReviewQuestion[]>(() => {
    if (!review) return [];
    return [...review.questions].sort(
      (a, b) => severityRank(a.severity) - severityRank(b.severity),
    );
  }, [review]);

  const allRules = useMemo(() => {
    if (!gate) return [];
    return [
      ...(gate.hard_gates ?? []).map((rule) => ({ ...rule, type: "hard" as const })),
      ...(gate.soft_rules ?? []).map((rule) => ({ ...rule, type: "soft" as const })),
    ];
  }, [gate]);

  if (loading && !review && !gate) {
    return (
      <div className="card">
        <div className="card-body inline-loading">
          <IconSpinner size={16} /> 正在加载审查报告与门禁判定…
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="alert alert-error">
        <IconAlert size={16} /> {error}
      </div>
    );
  }

  if (!review && !gate) {
    return (
      <div className="card">
        <div className="card-body empty-state compact">
          <IconShield size={26} />
          <strong>该轮次尚未生成审查与门禁结果</strong>
          <span className="muted small">编码实现、验证与审查完成后在此展示风险分与门禁明细</span>
        </div>
      </div>
    );
  }

  const riskScore = gate?.risk_score ?? review?.risk_score ?? 0;
  const threshold = gate?.risk_threshold ?? 25;
  const riskExceeded = riskScore > threshold;
  const barWidth = Math.min(100, Math.max(0, riskScore));
  const markerLeft = Math.min(100, Math.max(0, threshold));

  return (
    <div className="tab-content review-gate-tab">
      <div className="review-top-grid">
        <div className="card">
          <div className="card-header">
            <h3>综合风险分</h3>
            {gate && (
              <span className={`badge ${gate.passed ? "tone-green" : "tone-red"}`}>
                {gate.passed ? "门禁通过" : "需要人工介入"}
              </span>
            )}
          </div>
          <div className="card-body">
            <div className="risk-hero">
              <div className={`risk-number ${riskExceeded ? "high" : "low"}`}>
                {riskScore}
                <span>/ 100</span>
              </div>
              <div className="risk-threshold-info">
                <span>
                  风险阈值 <strong>{threshold}</strong>
                </span>
                <span className={riskExceeded ? "text-danger" : "text-ok"}>
                  {riskExceeded
                    ? `超出阈值 ${riskScore - threshold} 分`
                    : `低于阈值 ${threshold - riskScore} 分`}
                </span>
              </div>
            </div>
            <div className="risk-bar" aria-label="风险分进度条">
              <div
                className={`risk-bar-fill ${riskExceeded ? "high" : "low"}`}
                style={{ width: `${barWidth}%` }}
              />
              <div
                className="risk-bar-marker"
                style={{ left: `${markerLeft}%` }}
                title={`阈值 ${threshold}`}
              >
                <span>阈值</span>
              </div>
            </div>
            {review && (
              <>
                <div className="review-summary-block">
                  <span className="detail-label">审查结论</span>
                  <p>{review.summary || "（无摘要）"}</p>
                </div>
                <div className="review-meta-row">
                  <span className="meta-chip">
                    需求覆盖：{review.requirement_coverage || "unknown"}
                  </span>
                  <span className="meta-chip">建议：{review.recommendation || "—"}</span>
                </div>
                {review.test_gaps.length > 0 && (
                  <div className="detail-field">
                    <span className="detail-label">测试缺口（{review.test_gaps.length}）</span>
                    <ul className="gap-list">
                      {review.test_gaps.map((gap, index) => (
                        <li key={index}>
                          <IconAlert size={13} /> {gap}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3>门禁判定</h3>
            {gate && (
              <span className={`badge ${gate.passed ? "tone-green" : "tone-amber"}`}>
                {gate.passed ? "全部门禁通过" : `命中 ${gate.hits.length} 条规则`}
              </span>
            )}
          </div>
          <div className="card-body">
            {!gate ? (
              <p className="muted">该轮次暂无门禁判定结果。</p>
            ) : (
              <>
                <div className={`gate-banner ${gate.passed ? "pass" : "block"}`}>
                  {gate.passed ? <IconCheck size={16} /> : <IconAlert size={16} />}
                  <span>{gate.summary}</span>
                </div>
                {gate.hits.length > 0 && (
                  <div className="hit-list">
                    {gate.hits.map((hit) => (
                      <div className="hit-item" key={`${hit.type ?? ""}-${hit.key}`}>
                        <span className={`badge badge-compact ${hit.type === "hard" ? "tone-red" : "tone-amber"}`}>
                          {hit.type === "hard" ? "硬门禁" : "软指标"}
                        </span>
                        <span>
                          <strong>{hit.label}</strong>：{hit.message}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
                {gate.merge && (
                  <div className="merge-result-box">
                    <IconMerge size={15} />
                    <div>
                      <strong>自动/人工本地合并已完成</strong>
                      <span className="mono small">
                        {gate.merge.strategy} · commit {shortHash(gate.merge.commit_hash)}
                      </span>
                    </div>
                  </div>
                )}
                {gate.merge_error && (
                  <div className="alert alert-error" style={{ marginTop: 12 }}>
                    <IconAlert size={15} />
                    <div>
                      <strong>本地合并失败：</strong>
                      {gate.merge_error}
                      {gate.merge_conflict_files && gate.merge_conflict_files.length > 0 && (
                        <div className="conflict-files">
                          冲突文件：{gate.merge_conflict_files.join("、")}
                        </div>
                      )}
                      {gate.merge_dirty_files && gate.merge_dirty_files.length > 0 && (
                        <div className="conflict-files">
                          未提交文件：{gate.merge_dirty_files.join("、")}
                        </div>
                      )}
                    </div>
                  </div>
                )}
                <div className="muted small" style={{ marginTop: 10 }}>
                  最近更新：{formatTime(run.updated_at)}
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {review && (review.checklist_results ?? []).length > 0 && (
        <div className="card">
          <div className="card-header">
            <h3>审查 Checklist 核对结果</h3>
            <span className="badge tone-slate badge-compact">
              共 {review.checklist_results?.length ?? 0} 项
            </span>
          </div>
          <div className="card-body">
            <div className="table-wrap">
              <table className="gate-table checklist-table">
                <thead>
                  <tr>
                    <th>核对项</th>
                    <th>状态</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {(review.checklist_results ?? []).map((item, index) => {
                    const status = (item.status || "na").toLowerCase();
                    return (
                      <tr key={`${item.item}-${index}`}>
                        <td>
                          <strong>{item.item || "（未命名核对项）"}</strong>
                        </td>
                        <td>
                          <span
                            className={`badge badge-compact ${
                              CHECKLIST_STATUS_TONES[status] ?? "tone-slate"
                            }`}
                          >
                            {CHECKLIST_STATUS_LABELS[status] ?? status}
                          </span>
                        </td>
                        <td>{item.note || "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      <div className="card">
        <div className="card-header">
          <h3>硬门禁 &amp; 软指标明细</h3>
          {gate && (
            <span className="muted small">
              {gate.hard_gates.length} 条硬门禁 · {gate.soft_rules.length} 条软指标
            </span>
          )}
        </div>
        <div className="card-body">
          {!gate ? (
            <p className="muted">暂无门禁明细。</p>
          ) : (
            <div className="table-wrap">
              <table className="gate-table">
                <thead>
                  <tr>
                    <th>类型</th>
                    <th>规则</th>
                    <th>结果</th>
                    <th>实际值</th>
                    <th>阈值</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {allRules.map((rule) => (
                    <tr key={rule.key} className={rule.triggered ? "hit-row" : ""}>
                      <td>
                        <span
                          className={`badge badge-compact ${
                            rule.type === "hard" ? "tone-red" : "tone-amber"
                          }`}
                        >
                          {rule.type === "hard" ? "硬门禁" : "软指标"}
                        </span>
                      </td>
                      <td>
                        <strong>{rule.label}</strong>
                        <div className="mono small muted">{rule.key}</div>
                      </td>
                      <td>
                        {rule.triggered ? (
                          <span className="rule-status hit">
                            <IconX size={13} /> 命中
                          </span>
                        ) : (
                          <span className="rule-status pass">
                            <IconCheck size={13} /> 通过
                          </span>
                        )}
                      </td>
                      <td>
                        <RuleValue value={rule.value} />
                      </td>
                      <td>
                        <RuleValue value={rule.threshold} />
                      </td>
                      <td>{rule.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h3>审查疑问点</h3>
          <span className="badge tone-slate badge-compact">
            共 {review?.questions.length ?? 0} 条
          </span>
        </div>
        <div className="card-body">
          {!review ? (
            <p className="muted">该轮次暂无审查报告。</p>
          ) : sortedQuestions.length === 0 ? (
            <div className="empty-state compact">
              <IconCheck size={22} />
              <strong>审查未提出疑问点</strong>
              <span className="muted small">本次变更未发现需要人工确认的问题</span>
            </div>
          ) : (
            <div className="question-list">
              {sortedQuestions.map((question) => (
                <div
                  className={`question-card sev-${question.severity}`}
                  key={question.id}
                >
                  <div className="question-head">
                    <span className={`severity-pill sev-${question.severity}`}>
                      {severityLabel(question.severity)} · {question.severity}
                    </span>
                    <span className="question-id">{question.id}</span>
                    <strong className="question-title">{question.title}</strong>
                    {question.category && (
                      <span className="meta-chip">{question.category}</span>
                    )}
                  </div>
                  {question.file && (
                    <div className="question-location mono">
                      {question.file}
                      {question.line !== null && question.line !== undefined
                        ? `:${question.line}`
                        : ""}
                    </div>
                  )}
                  {question.detail && <p className="question-detail">{question.detail}</p>}
                  {question.suggestion && (
                    <div className="question-suggestion">
                      <span>建议</span>
                      <p>{question.suggestion}</p>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
