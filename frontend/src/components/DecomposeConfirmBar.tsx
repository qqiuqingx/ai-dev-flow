import { useEffect, useMemo, useRef, useState } from "react";
import {
  describeError,
  saveDecomposeQA,
  submitAction,
} from "../api/client";
import type {
  AgentProfile,
  QuestionAnswerInput,
  RunDetail,
} from "../api/types";
import {
  DecomposeQAPanel,
  draftsFromQaView,
  latestQaSavedAt,
  type DecomposeQADraftMap,
} from "./DecomposeQAPanel";
import {
  IconAlert,
  IconCheck,
  IconChevronRight,
  IconEdit,
  IconPlay,
  IconRotate,
  IconSpinner,
  IconX,
} from "./Icons";

interface DecomposeConfirmBarProps {
  run: RunDetail;
  profiles: AgentProfile[];
  onUpdated: (switchToLogs?: boolean) => Promise<void> | void;
  onOpenDecomposeTab: () => void;
}

interface Feedback {
  kind: "error" | "success";
  message: string;
}

export function DecomposeConfirmBar({
  run,
  profiles,
  onUpdated,
  onOpenDecomposeTab,
}: DecomposeConfirmBarProps) {
  const decompose = run.latest_decompose ?? null;
  const qaView = run.decompose_qa ?? null;
  const qaItems = qaView?.items ?? [];
  const openQuestions = decompose?.open_questions ?? [];
  const risks = decompose?.risks ?? [];
  const subtasksCount = decompose?.subtasks?.length ?? 0;
  const affectedCount = decompose?.affected_files?.length ?? 0;
  const currentImplementAgent = run.stage_agents?.implement ?? "";
  const currentDecomposeAgent = run.stage_agents?.decompose ?? "";
  const qaStepId = qaView?.step_id ?? null;

  const [comment, setComment] = useState("");
  const [selectedAgent, setSelectedAgent] = useState(currentImplementAgent);
  const [selectedDecomposeAgent, setSelectedDecomposeAgent] = useState(
    currentDecomposeAgent,
  );
  const [busy, setBusy] = useState<
    "approve" | "auto" | "refine" | "reject" | null
  >(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [risksOpen, setRisksOpen] = useState(true);

  const [drafts, setDrafts] = useState<DecomposeQADraftMap>(() =>
    draftsFromQaView(qaView),
  );
  const [dirty, setDirty] = useState(false);
  const [savingDraft, setSavingDraft] = useState(false);
  const [autoSaveBlocked, setAutoSaveBlocked] = useState(false);
  const [draftVersion, setDraftVersion] = useState(0);
  const [lastSavedAt, setLastSavedAt] = useState<string | null>(() =>
    latestQaSavedAt(qaView),
  );
  const draftsRef = useRef(drafts);

  useEffect(() => {
    draftsRef.current = drafts;
  }, [drafts]);

  useEffect(() => {
    setDrafts(draftsFromQaView(qaView));
    setDirty(false);
    setSavingDraft(false);
    setAutoSaveBlocked(false);
    setDraftVersion(0);
    setLastSavedAt(latestQaSavedAt(qaView));
  }, [run.id, run.iteration, qaStepId]);

  useEffect(() => {
    setComment("");
    setSelectedAgent(currentImplementAgent);
    setSelectedDecomposeAgent(currentDecomposeAgent);
    setFeedback(null);
    setBusy(null);
  }, [run.id, run.iteration, currentImplementAgent, currentDecomposeAgent]);

  const implementProfiles = useMemo(
    () =>
      profiles.filter(
        (profile) =>
          profile.enabled && profile.supported_stages.includes("implement"),
      ),
    [profiles],
  );

  const decomposeProfiles = useMemo(
    () =>
      profiles.filter(
        (profile) =>
          profile.enabled && profile.supported_stages.includes("decompose"),
      ),
    [profiles],
  );

  const answersFromDrafts = (
    source: DecomposeQADraftMap,
  ): QuestionAnswerInput[] =>
    qaItems.map((item) => {
      const draft = source[item.id] ?? {
        status: item.status,
        answer: item.answer ?? "",
      };
      return {
        question_id: item.id,
        status: draft.status,
        answer: draft.answer,
      };
    });

  const buildQaAnswers = () => answersFromDrafts(draftsRef.current);

  const handleDraftsChange = (next: DecomposeQADraftMap) => {
    draftsRef.current = next;
    setDrafts(next);
    setDirty(true);
    setAutoSaveBlocked(false);
    setDraftVersion((version) => version + 1);
  };

  const handleSaveDraft = async (): Promise<boolean> => {
    if (!qaView?.step_id || savingDraft) return false;
    setSavingDraft(true);
    const sentAnswers = buildQaAnswers();
    const sentSnapshot = JSON.stringify(sentAnswers);
    try {
      const view = await saveDecomposeQA(run.id, {
        step_id: qaView.step_id,
        answers: sentAnswers,
      });
      const latest = latestQaSavedAt(view);
      setLastSavedAt(latest ?? new Date().toISOString());
      if (JSON.stringify(answersFromDrafts(draftsRef.current)) === sentSnapshot) {
        setDirty(false);
      }
      setAutoSaveBlocked(false);
      return true;
    } catch (err) {
      setAutoSaveBlocked(true);
      setFeedback({ kind: "error", message: describeError(err) });
      return false;
    } finally {
      setSavingDraft(false);
    }
  };

  useEffect(() => {
    if (
      !dirty ||
      savingDraft ||
      autoSaveBlocked ||
      busy !== null ||
      !qaView?.step_id
    ) {
      return;
    }
    const timer = window.setTimeout(() => {
      void handleSaveDraft();
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [draftVersion, dirty, savingDraft, autoSaveBlocked, busy, qaView?.step_id]);

  const handleApprove = async (runRemainingAuto: boolean) => {
    const answers = buildQaAnswers();
    const blockingPending = qaItems.filter((item) => {
      const draft = drafts[item.id] ?? {
        status: item.status,
        answer: item.answer ?? "",
      };
      return item.blocking && draft.status === "pending";
    }).length;
    if (blockingPending > 0) {
      const confirmed = window.confirm(
        `仍有 ${blockingPending} 条阻塞待确认点未答复，确认跳过并直接进入编码实现吗？`,
      );
      if (!confirmed) return;
    }
    setFeedback(null);
    setBusy(runRemainingAuto ? "auto" : "approve");
    try {
      await submitAction(run.id, {
        action: "approve_decompose",
        comment: comment.trim() || undefined,
        override_agent:
          selectedAgent && selectedAgent !== currentImplementAgent
            ? selectedAgent
            : undefined,
        run_remaining_auto: runRemainingAuto,
        qa_answers: answers.length > 0 ? answers : undefined,
      });
      setComment("");
      setDirty(false);
      setFeedback({
        kind: "success",
        message: runRemainingAuto
          ? "已确认拆解并启动编码实现，后续阶段将自动跑完"
          : "已确认拆解，正在启动 03 编码实现",
      });
      await onUpdated(true);
    } catch (err) {
      setFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setBusy(null);
    }
  };

  const handleRefine = async () => {
    setFeedback(null);
    const answers = buildQaAnswers();
    const hasAnswer = qaItems.some((item) => {
      const draft = drafts[item.id] ?? {
        status: item.status,
        answer: item.answer ?? "",
      };
      return draft.status !== "pending" || draft.answer.trim().length > 0;
    });
    if (!hasAnswer && !comment.trim()) {
      setFeedback({
        kind: "error",
        message: "请至少答复一个待确认点，或填写补充说明后再重新拆解",
      });
      return;
    }
    setBusy("refine");
    try {
      await submitAction(run.id, {
        action: "refine_decompose",
        comment: comment.trim() || undefined,
        qa_answers: answers.length > 0 ? answers : undefined,
        override_agent:
          selectedDecomposeAgent &&
          selectedDecomposeAgent !== currentDecomposeAgent
            ? selectedDecomposeAgent
            : undefined,
      });
      setComment("");
      setDirty(false);
      setFeedback({
        kind: "success",
        message: "已提交补充答复，正在带着确认结论重新拆解",
      });
      await onUpdated(true);
    } catch (err) {
      setFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setBusy(null);
    }
  };

  const handleReject = async () => {
    if (!window.confirm("确认拒绝并关闭该任务？")) return;
    setFeedback(null);
    setBusy("reject");
    try {
      await submitAction(run.id, {
        action: "reject",
        comment: comment.trim() || undefined,
      });
      setComment("");
      setFeedback({ kind: "success", message: "任务已拒绝关闭" });
      await onUpdated(false);
    } catch (err) {
      setFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setBusy(null);
    }
  };

  const pendingCount =
    qaItems.length > 0
      ? qaItems.filter((item) => {
          const draft = drafts[item.id] ?? {
            status: item.status,
            answer: item.answer ?? "",
          };
          return draft.status === "pending";
        }).length
      : qaView?.stats?.pending ?? openQuestions.length;
  const hasAlerts = openQuestions.length > 0 || risks.length > 0;

  return (
    <section
      className={`decompose-confirm-panel ${hasAlerts ? "has-alerts" : ""}`}
    >
      <div className="decompose-confirm-head">
        <div className="decompose-confirm-title">
          <span className="decompose-confirm-icon">
            <IconAlert size={20} />
          </span>
          <div>
            <h2>需求拆解完成，请重点确认待确认点与风险</h2>
            <p className="muted small">
              {decompose?.summary
                ? decompose.summary
                : "请检查本次拆解结果；确认后才会进入 03 编码实现阶段"}
            </p>
          </div>
        </div>
        <div className="decompose-confirm-badges">
          <span className="badge tone-amber">待确认 {pendingCount}</span>
          <span className="badge tone-red">风险点 {risks.length}</span>
          <span className="badge tone-slate">
            子任务 {subtasksCount} · 涉及文件 {affectedCount}
          </span>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={onOpenDecomposeTab}
          >
            <IconEdit size={13} /> 查看 / 编辑完整拆解
          </button>
        </div>
      </div>

      {qaItems.length > 0 ? (
        <DecomposeQAPanel
          runId={run.id}
          qaView={qaView}
          value={drafts}
          onChange={handleDraftsChange}
          onSaveDraft={handleSaveDraft}
          savingDraft={savingDraft}
          lastSavedAt={lastSavedAt}
          dirty={dirty}
        />
      ) : (
        <div className="decompose-callout-card questions qa-fallback-card">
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
            <p className="callout-empty">
              本次拆解未识别出必须拍板的待确认点。
            </p>
          )}
        </div>
      )}

      <div className="decompose-risk-section">
        <div className="decompose-callout-card risks">
          <div className="decompose-callout-head">
            <IconAlert size={15} />
            <strong>风险点提示</strong>
            <span className="callout-count">{risks.length}</span>
            <button
              type="button"
              className="btn btn-ghost btn-xs decompose-risk-toggle"
              onClick={() => setRisksOpen((open) => !open)}
            >
              {risksOpen ? "收起" : "展开"}
            </button>
          </div>
          {risksOpen &&
            (risks.length > 0 ? (
              <ul className="callout-list">
                {risks.map((item, index) => (
                  <li key={index}>
                    <span className="callout-index">R{index + 1}</span>
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="callout-empty">
                本次拆解未标记显式技术或业务风险。
              </p>
            ))}
        </div>
      </div>

      {feedback && (
        <div
          className={`alert ${
            feedback.kind === "success" ? "alert-success" : "alert-error"
          }`}
        >
          {feedback.kind === "success" ? (
            <IconCheck size={15} />
          ) : (
            <IconAlert size={15} />
          )}
          <span>{feedback.message}</span>
        </div>
      )}

      <div className="decompose-confirm-form">
        <div className="decompose-confirm-inputs">
          <div className="field">
            <label>
              待确认点补充说明 / 重新拆解要求（可选，将注入对应 Agent Prompt）
            </label>
            <textarea
              rows={2}
              maxLength={10000}
              value={comment}
              placeholder={
                openQuestions.length > 0
                  ? "例如：Q1 operateType 为整型非必填，缺省不透传；Q2 保持老接口兼容"
                  : "填写确认意见、实现注意事项、重新拆解要求或拒绝原因（可选）"
              }
              onChange={(event) => setComment(event.target.value)}
              disabled={busy !== null}
            />
          </div>
          <div className="field decompose-agent-field">
            <label>02 拆解 Agent（重新拆解时使用）</label>
            <select
              value={selectedDecomposeAgent}
              onChange={(event) => setSelectedDecomposeAgent(event.target.value)}
              disabled={busy !== null}
            >
              {currentDecomposeAgent &&
                !decomposeProfiles.some(
                  (profile) => profile.id === currentDecomposeAgent,
                ) && (
                  <option value={currentDecomposeAgent}>
                    {currentDecomposeAgent}（当前）
                  </option>
                )}
              {!currentDecomposeAgent && (
                <option value="">请选择拆解 Agent</option>
              )}
              {decomposeProfiles.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.name} ({profile.id})
                </option>
              ))}
            </select>
          </div>
          <div className="field decompose-agent-field">
            <label>03 编码实现 Agent（可临时切换）</label>
            <select
              value={selectedAgent}
              onChange={(event) => setSelectedAgent(event.target.value)}
              disabled={busy !== null}
            >
              {currentImplementAgent &&
                !implementProfiles.some(
                  (profile) => profile.id === currentImplementAgent,
                ) && (
                  <option value={currentImplementAgent}>
                    {currentImplementAgent}（当前）
                  </option>
                )}
              {!currentImplementAgent && (
                <option value="">请选择实现 Agent</option>
              )}
              {implementProfiles.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.name} ({profile.id})
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="decompose-confirm-actions">
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void handleApprove(false)}
            disabled={busy !== null}
          >
            {busy === "approve" ? (
              <IconSpinner size={14} />
            ) : (
              <IconPlay size={14} />
            )}
            确认并开始 03 编码实现
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void handleApprove(true)}
            disabled={busy !== null}
          >
            {busy === "auto" ? (
              <IconSpinner size={14} />
            ) : (
              <IconChevronRight size={14} />
            )}
            确认并后续自动跑完
          </button>
          <button
            type="button"
            className="btn btn-warning"
            onClick={() => void handleRefine()}
            disabled={busy !== null}
            title="携带已确认答复与补充说明，切换或沿用拆解 Agent 重新拆解收敛方案"
          >
            {busy === "refine" ? (
              <IconSpinner size={14} />
            ) : (
              <IconRotate size={14} />
            )}
            带着答复重新拆解
          </button>
          <div className="spacer" />
          <button
            type="button"
            className="btn btn-danger-outline"
            onClick={() => void handleReject()}
            disabled={busy !== null}
          >
            {busy === "reject" ? <IconSpinner size={14} /> : <IconX size={14} />}
            拒绝关闭
          </button>
        </div>
      </div>
    </section>
  );
}
