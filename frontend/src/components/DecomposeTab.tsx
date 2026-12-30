import { useEffect, useMemo, useState } from "react";
import {
  ApiError,
  describeError,
  getDecomposeArtifact,
  submitAction,
} from "../api/client";
import type { DecomposeResult, RunDetail } from "../api/types";
import { formatJsonShort, formatTime } from "../utils/format";
import { IconAlert, IconCheck, IconEdit, IconSpinner, IconX } from "./Icons";
import { DecomposeQAPanel, draftsFromQaView } from "./DecomposeQAPanel";

interface DecomposeTabProps {
  run: RunDetail;
  iteration: number;
  onUpdated: () => Promise<void> | void;
}

export function DecomposeTab({ run, iteration, onUpdated }: DecomposeTabProps) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [decompose, setDecompose] = useState<DecomposeResult | null>(null);
  const [artifactStepId, setArtifactStepId] = useState<string | null>(null);
  const [artifactIteration, setArtifactIteration] = useState<number | null>(null);

  const waiting = run.status === "WAITING_DECOMPOSE_CONFIRM";

  const [jsonText, setJsonText] = useState("");
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState<"approve" | "reject" | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        let response;
        try {
          response = await getDecomposeArtifact(run.id, iteration);
        } catch (err) {
          if (err instanceof ApiError && err.status === 404 && iteration !== 1) {
            try {
              response = await getDecomposeArtifact(run.id);
            } catch (innerErr) {
              if (innerErr instanceof ApiError && innerErr.status === 404) {
                if (!cancelled) {
                  setDecompose(null);
                  setArtifactStepId(null);
                  setArtifactIteration(null);
                  setError(null);
                }
                return;
              }
              throw innerErr;
            }
          } else if (err instanceof ApiError && err.status === 404) {
            if (!cancelled) {
              setDecompose(null);
              setArtifactStepId(null);
              setArtifactIteration(null);
              setError(null);
            }
            return;
          } else {
            throw err;
          }
        }
        if (cancelled) return;
        setDecompose(response.content);
        setArtifactStepId(response.step_id);
        setArtifactIteration(response.iteration);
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

  useEffect(() => {
    if (decompose) {
      setJsonText(JSON.stringify(decompose, null, 2));
      setJsonError(null);
    }
  }, [artifactStepId, waiting]);

  const handleApprove = async () => {
    setJsonError(null);
    setActionError(null);
    let parsed: Record<string, unknown>;
    try {
      const value: unknown = JSON.parse(jsonText);
      if (!value || typeof value !== "object" || Array.isArray(value)) {
        setJsonError("拆解结果必须是 JSON 对象");
        return;
      }
      parsed = value as Record<string, unknown>;
    } catch (err) {
      setJsonError(`JSON 解析失败：${err instanceof Error ? err.message : String(err)}`);
      return;
    }
    setSubmitting("approve");
    try {
      await submitAction(run.id, {
        action: "approve_decompose",
        comment: comment.trim() || undefined,
        edited_decompose: parsed,
      });
      setComment("");
      await onUpdated();
    } catch (err) {
      setActionError(describeError(err));
    } finally {
      setSubmitting(null);
    }
  };

  const handleReject = async () => {
    if (!window.confirm("确认拒绝并关闭该任务？")) return;
    setActionError(null);
    setSubmitting("reject");
    try {
      await submitAction(run.id, {
        action: "reject",
        comment: comment.trim() || undefined,
      });
      setComment("");
      await onUpdated();
    } catch (err) {
      setActionError(describeError(err));
    } finally {
      setSubmitting(null);
    }
  };

  const spec = run.input_spec;
  const openQuestions = decompose?.open_questions ?? [];
  const risks = decompose?.risks ?? [];
  const qaView = run.decompose_qa ?? null;
  const qaItems = qaView?.items ?? [];
  const showReadonlyQa = !waiting && qaItems.length > 0;
  const readonlyDrafts = useMemo(() => draftsFromQaView(qaView), [qaView]);

  return (
    <div className="tab-content decompose-tab">
      {error && (
        <div className="alert alert-error">
          <IconAlert size={16} /> {error}
        </div>
      )}

      {!loading &&
        decompose &&
        !showReadonlyQa &&
        (openQuestions.length > 0 || risks.length > 0) && (
        <div className="decompose-callout-grid decompose-tab-callout">
          <div className="decompose-callout-card questions">
            <div className="decompose-callout-head">
              <IconAlert size={15} />
              <strong>待人工确认点</strong>
              <span className="callout-count">{openQuestions.length}</span>
            </div>
            {openQuestions.length > 0 ? (
              <ul className="callout-list">
                {openQuestions.map((item, index) => (
                  <li key={index}>
                    <span className="callout-index">Q{index + 1}</span>
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="callout-empty">本次拆解未识别出待人工确认点。</p>
            )}
          </div>
          <div className="decompose-callout-card risks">
            <div className="decompose-callout-head">
              <IconAlert size={15} />
              <strong>风险点提示</strong>
              <span className="callout-count">{risks.length}</span>
            </div>
            {risks.length > 0 ? (
              <ul className="callout-list">
                {risks.map((item, index) => (
                  <li key={index}>
                    <span className="callout-index">R{index + 1}</span>
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="callout-empty">本次拆解未标记显式风险点。</p>
            )}
          </div>
        </div>
      )}

      {!loading && showReadonlyQa && qaView && (
        <div className="card decompose-qa-readonly-card">
          <div className="card-header">
            <h3>
              <IconAlert size={16} /> 待确认点与确认结论
            </h3>
            <span className="badge tone-slate badge-compact">
              共 {qaView.stats.total} 条 · 已处理{" "}
              {qaView.stats.total - qaView.stats.pending}
            </span>
          </div>
          <div className="card-body">
            <DecomposeQAPanel
              runId={run.id}
              qaView={qaView}
              readonly
              value={readonlyDrafts}
            />
          </div>
        </div>
      )}

      {!loading && showReadonlyQa && risks.length > 0 && (
        <div className="decompose-callout-card risks decompose-readonly-risks">
          <div className="decompose-callout-head">
            <IconAlert size={15} />
            <strong>风险点提示</strong>
            <span className="callout-count">{risks.length}</span>
          </div>
          <ul className="callout-list">
            {risks.map((item, index) => (
              <li key={index}>
                <span className="callout-index">R{index + 1}</span>
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="two-col-grid">
        <div className="card">
          <div className="card-header">
            <h3>需求输入</h3>
            {spec && (
              <span className="badge tone-slate badge-compact">
                {spec.source_type === "jira" ? `Jira ${spec.source_key ?? ""}` : "手动输入"}
              </span>
            )}
          </div>
          <div className="card-body">
            {!spec ? (
              <p className="muted">需求输入尚未获取，流水线可能仍在执行 fetch_input 阶段。</p>
            ) : (
              <>
                <div className="detail-field">
                  <span className="detail-label">标题</span>
                  <strong>{spec.title}</strong>
                </div>
                <div className="detail-field">
                  <span className="detail-label">需求正文</span>
                  <div className="pre-block">{spec.description || "（无正文）"}</div>
                </div>
                {spec.acceptance_criteria && spec.acceptance_criteria.length > 0 && (
                  <div className="detail-field">
                    <span className="detail-label">验收点</span>
                    <ul className="check-list">
                      {spec.acceptance_criteria.map((item, index) => (
                        <li key={index}>
                          <IconCheck size={14} /> {item}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {spec.comments.length > 0 && (
                  <div className="detail-field">
                    <span className="detail-label">讨论评论</span>
                    <ul className="comment-list">
                      {spec.comments.map((item, index) => (
                        <li key={index}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {Object.keys(spec.metadata ?? {}).length > 0 && (
                  <div className="detail-field">
                    <span className="detail-label">元信息</span>
                    <div className="meta-grid">
                      {Object.entries(spec.metadata)
                        .filter(([, value]) => value !== null && value !== undefined && value !== "")
                        .map(([key, value]) => (
                          <div key={key} className="meta-grid-item">
                            <span>{key}</span>
                            <strong>{formatJsonShort(value)}</strong>
                          </div>
                        ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3>需求拆解</h3>
            {artifactIteration !== null && (
              <span className="badge tone-slate badge-compact">
                第 {artifactIteration} 轮拆解结果
                {artifactIteration !== iteration ? `（当前查看第 ${iteration} 轮）` : ""}
              </span>
            )}
          </div>
          <div className="card-body">
            {loading && (
              <div className="inline-loading">
                <IconSpinner size={16} /> 正在加载拆解结果…
              </div>
            )}
            {!loading && !decompose && (
              <p className="muted">尚未生成拆解结果。</p>
            )}
            {!loading && decompose && (
              <>
                {decompose.summary && (
                  <div className="detail-field">
                    <span className="detail-label">拆解摘要</span>
                    <p>{decompose.summary}</p>
                  </div>
                )}
                <div className="detail-field">
                  <span className="detail-label">子任务（{decompose.subtasks.length}）</span>
                  <div className="subtask-list">
                    {decompose.subtasks.map((task, index) => (
                      <div className="subtask-card" key={task.id ?? index}>
                        <div className="subtask-head">
                          <span className="subtask-id">{task.id ?? `T${index + 1}`}</span>
                          <strong>{task.title}</strong>
                        </div>
                        {task.description && <p className="muted small">{task.description}</p>}
                        {task.files && task.files.length > 0 && (
                          <div className="chip-row">
                            {task.files.map((file) => (
                              <code className="code-chip" key={file}>
                                {file}
                              </code>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                    {decompose.subtasks.length === 0 && (
                      <span className="muted small">（无子任务）</span>
                    )}
                  </div>
                </div>
                {decompose.affected_files.length > 0 && (
                  <div className="detail-field">
                    <span className="detail-label">预计涉及文件</span>
                    <div className="chip-row">
                      {decompose.affected_files.map((file) => (
                        <code className="code-chip" key={file}>
                          {file}
                        </code>
                      ))}
                    </div>
                  </div>
                )}
                <div className="detail-field">
                  <span className="detail-label">验收点</span>
                  {decompose.acceptance_criteria.length > 0 ? (
                    <ul className="check-list">
                      {decompose.acceptance_criteria.map((item, index) => (
                        <li key={index}>
                          <IconCheck size={14} /> {item}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <span className="muted small">（无）</span>
                  )}
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {waiting && (
        <div className="card editor-card">
          <div className="card-header">
            <h3>
              <IconEdit size={16} /> 人工确认拆解
            </h3>
            <span className="badge tone-amber">等待确认后才会进入编码实现</span>
          </div>
          <div className="card-body">
            <div className="field">
              <label>拆解结果 JSON（可编辑后确认）</label>
              <textarea
                className="mono json-editor"
                rows={14}
                value={jsonText}
                spellCheck={false}
                onChange={(event) => setJsonText(event.target.value)}
              />
              {jsonError && (
                <p className="field-error">
                  <IconAlert size={13} /> {jsonError}
                </p>
              )}
            </div>
            <div className="field">
              <label>确认 / 拒绝备注（可选）</label>
              <input
                type="text"
                value={comment}
                maxLength={10000}
                placeholder="填写人工确认说明或拒绝原因"
                onChange={(event) => setComment(event.target.value)}
              />
            </div>
            {actionError && (
              <div className="alert alert-error">
                <IconAlert size={15} /> {actionError}
              </div>
            )}
            <div className="editor-actions">
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  if (decompose) setJsonText(JSON.stringify(decompose, null, 2));
                  setJsonError(null);
                }}
                disabled={!decompose}
              >
                重置为原始拆解
              </button>
              <div className="spacer" />
              <button
                type="button"
                className="btn btn-danger"
                onClick={() => void handleReject()}
                disabled={submitting !== null}
              >
                {submitting === "reject" ? <IconSpinner size={14} /> : <IconX size={14} />}
                拒绝关闭
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void handleApprove()}
                disabled={submitting !== null}
              >
                {submitting === "approve" ? <IconSpinner size={14} /> : <IconCheck size={14} />}
                确认拆解并继续
              </button>
            </div>
            {artifactStepId && (
              <div className="muted small" style={{ marginTop: 10 }}>
                数据来源：{artifactStepId} · 最近更新 {formatTime(run.updated_at)}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
