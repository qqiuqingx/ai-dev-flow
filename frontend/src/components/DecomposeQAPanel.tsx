import { useMemo, useState } from "react";
import { describeError, exportDecomposeQA } from "../api/client";
import type {
  DecomposeQAItem,
  DecomposeQAView,
  QuestionAnswerStatus,
  QuestionCategory,
} from "../api/types";
import {
  QUESTION_ANSWER_STATUSES,
  formatTime,
  questionCategoryLabel,
  questionCategoryTone,
  questionStatusLabel,
  questionStatusTone,
} from "../utils/format";
import {
  IconAlert,
  IconCheck,
  IconClock,
  IconFile,
  IconSpinner,
} from "./Icons";

export interface DecomposeQADraft {
  status: QuestionAnswerStatus;
  answer: string;
}

export type DecomposeQADraftMap = Record<string, DecomposeQADraft>;

type QAFilter = "all" | "pending" | QuestionCategory;

const FILTER_OPTIONS: Array<{ key: QAFilter; label: string }> = [
  { key: "all", label: "全部" },
  { key: "pending", label: "待确认" },
  { key: "internal_tech", label: "内部技术" },
  { key: "external_contract", label: "外部契约" },
  { key: "business_rule", label: "业务拍板" },
];

export function draftsFromQaView(
  view: DecomposeQAView | null | undefined,
): DecomposeQADraftMap {
  const map: DecomposeQADraftMap = {};
  for (const item of view?.items ?? []) {
    map[item.id] = { status: item.status, answer: item.answer ?? "" };
  }
  return map;
}

export function latestQaSavedAt(
  view: DecomposeQAView | null | undefined,
): string | null {
  const timestamps = (view?.items ?? [])
    .map((item) => item.updated_at)
    .filter((value): value is string => Boolean(value));
  if (timestamps.length === 0) return null;
  return timestamps.sort()[timestamps.length - 1];
}

interface DecomposeQAPanelProps {
  runId: string;
  qaView: DecomposeQAView | null | undefined;
  readonly?: boolean;
  value: DecomposeQADraftMap;
  onChange?: (next: DecomposeQADraftMap) => void;
  onSaveDraft?: () => Promise<boolean | void> | boolean | void;
  savingDraft?: boolean;
  lastSavedAt?: string | null;
  dirty?: boolean;
}

interface PanelFeedback {
  kind: "success" | "error";
  message: string;
}

async function copyTextToClipboard(text: string): Promise<void> {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "true");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  const ok = document.execCommand("copy");
  textarea.remove();
  if (!ok) throw new Error("浏览器不支持自动复制，请手动复制");
}

export function DecomposeQAPanel({
  runId,
  qaView,
  readonly = false,
  value,
  onChange,
  onSaveDraft,
  savingDraft = false,
  lastSavedAt = null,
  dirty = false,
}: DecomposeQAPanelProps) {
  const items = qaView?.items ?? [];
  const [filter, setFilter] = useState<QAFilter>("all");
  const [feedback, setFeedback] = useState<PanelFeedback | null>(null);
  const [copying, setCopying] = useState(false);

  const draftOf = (item: DecomposeQAItem): DecomposeQADraft =>
    value[item.id] ?? { status: item.status, answer: item.answer ?? "" };

  const stats = useMemo(() => {
    let processed = 0;
    let blockingPending = 0;
    for (const item of items) {
      const draft = value[item.id] ?? {
        status: item.status,
        answer: item.answer ?? "",
      };
      const answered =
        draft.status !== "pending" || draft.answer.trim().length > 0;
      if (answered) processed += 1;
      if (item.blocking && draft.status === "pending") blockingPending += 1;
    }
    return { processed, total: items.length, blockingPending };
  }, [items, value]);

  const visibleItems = useMemo(() => {
    if (filter === "all") return items;
    if (filter === "pending") {
      return items.filter((item) => draftOf(item).status === "pending");
    }
    return items.filter((item) => item.category === filter);
  }, [items, filter, value]);

  const updateItem = (
    item: DecomposeQAItem,
    patch: Partial<DecomposeQADraft>,
  ) => {
    if (readonly || !onChange) return;
    const current = draftOf(item);
    onChange({ ...value, [item.id]: { ...current, ...patch } });
  };

  const handleAdoptRecommended = (item: DecomposeQAItem) => {
    if (readonly || !onChange) return;
    const current = draftOf(item);
    const answer = current.answer.trim()
      ? current.answer
      : item.recommended_answer;
    onChange({
      ...value,
      [item.id]: { status: "adopt_recommended", answer },
    });
  };

  const handleAdoptAllRecommended = () => {
    if (readonly || !onChange) return;
    let changed = false;
    const next: DecomposeQADraftMap = { ...value };
    for (const item of items) {
      const current = next[item.id] ?? {
        status: item.status,
        answer: item.answer ?? "",
      };
      if (
        current.status === "pending" &&
        item.recommended_answer.trim().length > 0
      ) {
        next[item.id] = {
          status: "adopt_recommended",
          answer: current.answer.trim()
            ? current.answer
            : item.recommended_answer,
        };
        changed = true;
      }
    }
    if (changed) {
      onChange(next);
      setFeedback({
        kind: "success",
        message: "已将带推荐方案的待确认项批量设为「采纳推荐」",
      });
    } else {
      setFeedback({
        kind: "success",
        message: "当前没有可一键采纳推荐的待确认项",
      });
    }
  };

  const handleCopyPending = async () => {
    if (savingDraft) return;
    setFeedback(null);
    setCopying(true);
    try {
      if (dirty && onSaveDraft) {
        const saved = await onSaveDraft();
        if (saved === false) {
          setFeedback({
            kind: "error",
            message: "草稿保存失败，已取消导出以避免复制旧数据",
          });
          return;
        }
      }
      const exported = await exportDecomposeQA(runId, { only_pending: true });
      await copyTextToClipboard(exported.markdown);
      setFeedback({
        kind: "success",
        message: `已复制 ${exported.count} 条待确认清单到剪贴板`,
      });
    } catch (err) {
      setFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setCopying(false);
    }
  };

  const handleSaveClick = async () => {
    if (readonly || !onSaveDraft) return;
    setFeedback(null);
    try {
      await onSaveDraft();
    } catch (err) {
      setFeedback({ kind: "error", message: describeError(err) });
    }
  };

  const saveStateText = savingDraft
    ? "保存中…"
    : dirty
      ? "有未保存修改"
      : lastSavedAt
        ? `已保存（${formatTime(lastSavedAt)}）`
        : "已保存";

  return (
    <div className="qa-panel">
      <div className="qa-toolbar">
        <div className="qa-toolbar-main">
          <div className="qa-progress">
            <span className="qa-progress-item">
              已处理 {stats.processed}/{stats.total}
            </span>
            <span
              className={`qa-progress-item ${
                stats.blockingPending > 0 ? "is-blocking" : ""
              }`}
            >
              阻塞待确认 {stats.blockingPending}
            </span>
          </div>
          <div className="qa-filter-row" role="tablist" aria-label="待确认点筛选">
            {FILTER_OPTIONS.map((option) => (
              <button
                key={option.key}
                type="button"
                role="tab"
                aria-selected={filter === option.key}
                className={`qa-filter-btn ${
                  filter === option.key ? "active" : ""
                }`}
                onClick={() => setFilter(option.key)}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
        {!readonly && (
          <div className="qa-toolbar-actions">
            <span
              className={`qa-save-state ${
                savingDraft ? "saving" : dirty ? "dirty" : "saved"
              }`}
            >
              {savingDraft ? (
                <IconSpinner size={12} />
              ) : dirty ? (
                <IconAlert size={12} />
              ) : (
                <IconCheck size={12} />
              )}
              {saveStateText}
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={handleAdoptAllRecommended}
              disabled={items.length === 0 || savingDraft}
              title="将所有仍有 AI 推荐方案的待确认项设为采纳推荐"
            >
              <IconCheck size={13} /> 一键采纳推荐
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => void handleCopyPending()}
              disabled={copying || savingDraft}
              title="导出待确认清单 Markdown 并复制到剪贴板"
            >
              {copying ? (
                <IconSpinner size={13} />
              ) : (
                <IconFile size={13} />
              )}
              复制待确认清单
            </button>
            {onSaveDraft && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => void handleSaveClick()}
                disabled={savingDraft}
              >
                {savingDraft ? (
                  <IconSpinner size={13} />
                ) : (
                  <IconClock size={13} />
                )}
                保存草稿
              </button>
            )}
          </div>
        )}
      </div>

      {feedback && (
        <div
          className={`alert qa-feedback ${
            feedback.kind === "success" ? "alert-success" : "alert-error"
          }`}
        >
          {feedback.kind === "success" ? (
            <IconCheck size={14} />
          ) : (
            <IconAlert size={14} />
          )}
          <span>{feedback.message}</span>
        </div>
      )}

      {visibleItems.length === 0 ? (
        <p className="qa-empty">
          {items.length === 0
            ? "本次拆解未识别出待人工确认点。"
            : "当前筛选条件下没有待确认点。"}
        </p>
      ) : (
        <div className="qa-card-list">
          {visibleItems.map((item) => {
            const draft = draftOf(item);
            const conclusion =
              draft.answer.trim() ||
              (draft.status === "adopt_recommended"
                ? item.recommended_answer
                : "");
            return (
              <article
                key={item.id}
                className={`qa-card ${item.blocking ? "blocking" : ""} status-${
                  draft.status
                }`}
              >
                <div className="qa-card-head">
                  <span className="qa-id">{item.id}</span>
                  <span
                    className={`badge badge-compact ${questionCategoryTone(
                      item.category,
                    )}`}
                  >
                    {questionCategoryLabel(item.category)}
                  </span>
                  <span
                    className={`badge badge-compact ${
                      item.blocking ? "tone-red" : "tone-slate"
                    }`}
                  >
                    {item.blocking ? "阻塞" : "非阻塞"}
                  </span>
                  {item.owner && (
                    <span className="qa-owner">建议确认方：{item.owner}</span>
                  )}
                  {readonly && (
                    <span
                      className={`badge badge-compact qa-status-badge ${questionStatusTone(
                        draft.status,
                      )}`}
                    >
                      {questionStatusLabel(draft.status)}
                    </span>
                  )}
                </div>
                <p className="qa-question">{item.question}</p>

                {item.recommended_answer && (
                  <div className="qa-recommend">
                    <div className="qa-recommend-head">
                      <span className="qa-recommend-label">AI 推荐方案</span>
                      {!readonly && (
                        <button
                          type="button"
                          className="btn btn-ghost btn-xs"
                          onClick={() => handleAdoptRecommended(item)}
                        >
                          <IconCheck size={12} /> 采纳
                        </button>
                      )}
                    </div>
                    <p className="qa-recommend-text">
                      {item.recommended_answer}
                    </p>
                  </div>
                )}

                {readonly ? (
                  <div className="qa-readonly-answer">
                    <span className="detail-label">确认结论</span>
                    <p className="qa-conclusion">
                      {conclusion || "（未填写确认结论）"}
                    </p>
                  </div>
                ) : (
                  <div className="qa-controls">
                    <div
                      className="qa-status-group"
                      role="group"
                      aria-label={`${item.id} 答复状态`}
                    >
                      {QUESTION_ANSWER_STATUSES.map((status) => (
                        <button
                          key={status}
                          type="button"
                          className={`qa-status-btn status-${status} ${
                            draft.status === status ? "active" : ""
                          }`}
                          onClick={() => {
                            if (status === "adopt_recommended") {
                              handleAdoptRecommended(item);
                              return;
                            }
                            updateItem(item, { status });
                          }}
                        >
                          {questionStatusLabel(status)}
                        </button>
                      ))}
                    </div>
                    <textarea
                      className="qa-answer-input"
                      rows={2}
                      maxLength={4000}
                      value={draft.answer}
                      placeholder="填写确认结论或答复（例如：operateType 缺省透传整型；null 时不输出）"
                      onChange={(event) =>
                        updateItem(item, { answer: event.target.value })
                      }
                    />
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
