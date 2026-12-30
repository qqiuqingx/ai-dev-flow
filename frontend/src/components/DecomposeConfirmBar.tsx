import { useEffect, useMemo, useState } from "react";
import { describeError, submitAction } from "../api/client";
import type { AgentProfile, RunDetail } from "../api/types";
import {
  IconAlert,
  IconCheck,
  IconChevronRight,
  IconEdit,
  IconPlay,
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
  const openQuestions = decompose?.open_questions ?? [];
  const risks = decompose?.risks ?? [];
  const subtasksCount = decompose?.subtasks?.length ?? 0;
  const affectedCount = decompose?.affected_files?.length ?? 0;
  const currentImplementAgent = run.stage_agents?.implement ?? "";

  const [comment, setComment] = useState("");
  const [selectedAgent, setSelectedAgent] = useState(currentImplementAgent);
  const [busy, setBusy] = useState<"approve" | "auto" | "reject" | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  useEffect(() => {
    setComment("");
    setSelectedAgent(currentImplementAgent);
    setFeedback(null);
    setBusy(null);
  }, [run.id, run.iteration, currentImplementAgent]);

  const implementProfiles = useMemo(
    () =>
      profiles.filter(
        (profile) =>
          profile.enabled && profile.supported_stages.includes("implement"),
      ),
    [profiles],
  );

  const handleApprove = async (runRemainingAuto: boolean) => {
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
      });
      setComment("");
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
          <span className="badge tone-amber">
            待确认 {openQuestions.length}
          </span>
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

      <div className="decompose-callout-grid">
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
            <p className="callout-empty">
              本次拆解未识别出必须拍板的待确认点。
            </p>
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
            <p className="callout-empty">本次拆解未标记显式技术或业务风险。</p>
          )}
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
              待确认点答复 / 实现补充说明（可选，将直接注入 03 编码实现 Prompt）
            </label>
            <textarea
              rows={2}
              maxLength={10000}
              value={comment}
              placeholder={
                openQuestions.length > 0
                  ? "例如：Q1 operateType 为整型非必填，缺省不透传；Q2 保持老接口兼容"
                  : "填写确认意见、实现注意事项或拒绝原因（可选）"
              }
              onChange={(event) => setComment(event.target.value)}
              disabled={busy !== null}
            />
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
