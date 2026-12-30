import { useEffect, useMemo, useState } from "react";
import { describeError, proceedNext, submitAction } from "../api/client";
import type { AgentProfile, AgentStage, RunDetail } from "../api/types";
import {
  AGENT_STAGE_LABELS,
  STAGE_AGENT_MAP,
  stageLabel,
} from "../utils/format";
import {
  IconAlert,
  IconCheck,
  IconChevronRight,
  IconPlay,
  IconSpinner,
  IconX,
} from "./Icons";

interface StepAdvanceBarProps {
  run: RunDetail;
  profiles: AgentProfile[];
  onUpdated: () => Promise<void> | void;
}

interface Feedback {
  kind: "error" | "success";
  message: string;
}

export function StepAdvanceBar({ run, profiles, onUpdated }: StepAdvanceBarProps) {
  const nextStage = run.next_stage;
  const agentStage: AgentStage | null = nextStage
    ? STAGE_AGENT_MAP[nextStage] ?? null
    : null;
  const currentAgent = agentStage ? run.stage_agents?.[agentStage] ?? "" : "";

  const [selectedAgent, setSelectedAgent] = useState(currentAgent);
  const [extraInstruction, setExtraInstruction] = useState("");
  const [rejectComment, setRejectComment] = useState("");
  const [busy, setBusy] = useState<"next" | "auto" | "reject" | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  useEffect(() => {
    setSelectedAgent(currentAgent);
    setExtraInstruction("");
    setRejectComment("");
    setFeedback(null);
    setBusy(null);
  }, [run.id, nextStage, currentAgent]);

  const candidates = useMemo(
    () =>
      agentStage
        ? profiles.filter(
            (profile) =>
              profile.enabled && profile.supported_stages.includes(agentStage),
          )
        : [],
    [profiles, agentStage],
  );

  if (!nextStage) return null;

  const handleAdvance = async (mode: "next" | "auto") => {
    setFeedback(null);
    setBusy(mode);
    try {
      const trimmedInstruction = extraInstruction.trim();
      await proceedNext(run.id, {
        override_agent:
          agentStage && selectedAgent ? selectedAgent : undefined,
        extra_instruction: trimmedInstruction || undefined,
        run_remaining_auto: mode === "auto",
      });
      setExtraInstruction("");
      setFeedback({
        kind: "success",
        message:
          mode === "auto"
            ? `已启动 ${stageLabel(nextStage)}，后续阶段将自动跑完`
            : `已启动下一步：${stageLabel(nextStage)}`,
      });
      await onUpdated();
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
        comment: rejectComment.trim() || undefined,
      });
      setRejectComment("");
      setFeedback({ kind: "success", message: "任务已拒绝关闭" });
      await onUpdated();
    } catch (err) {
      setFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="step-advance-panel">
      <div className="step-advance-head">
        <div className="step-advance-title">
          <span className="step-advance-icon">
            <IconPlay size={20} />
          </span>
          <div>
            <h2>等待下一步推进</h2>
            <p className="muted small">
              阶段「{stageLabel(run.current_stage ?? "")}」已完成，确认后手动启动下一阶段
            </p>
          </div>
        </div>
        <div className="step-advance-flow" aria-label="阶段流转">
          <span className="step-flow-chip done">
            {stageLabel(run.current_stage ?? "")}
            <IconCheck size={12} />
          </span>
          <span className="step-flow-arrow">
            <IconChevronRight size={14} />
          </span>
          <span className="step-flow-chip next">{stageLabel(nextStage)}</span>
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

      <div className="step-advance-grid">
        <div className="step-advance-card primary">
          <div className="step-advance-card-head">
            <IconPlay size={14} /> 开始下一步：{stageLabel(nextStage)}
          </div>
          {agentStage ? (
            <>
              <div className="field">
                <label>{AGENT_STAGE_LABELS[agentStage]}（可临时切换）</label>
                <select
                  value={selectedAgent}
                  onChange={(event) => setSelectedAgent(event.target.value)}
                  disabled={busy !== null}
                >
                  {currentAgent &&
                    !candidates.some((profile) => profile.id === currentAgent) && (
                      <option value={currentAgent}>
                        {currentAgent}（当前，不可用）
                      </option>
                    )}
                  {!currentAgent && (
                    <option value="" disabled>
                      请选择 Agent Profile
                    </option>
                  )}
                  {candidates.map((profile) => (
                    <option key={profile.id} value={profile.id}>
                      {profile.name} ({profile.id})
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>补充指令（可选）</label>
                <textarea
                  rows={3}
                  maxLength={10000}
                  value={extraInstruction}
                  placeholder="仅注入本次即将启动的阶段，不写入持久配置"
                  onChange={(event) => setExtraInstruction(event.target.value)}
                  disabled={busy !== null}
                />
              </div>
            </>
          ) : (
            <p className="muted small step-advance-note">
              {stageLabel(nextStage)} 为系统自动阶段，无需选择 Agent；可直接启动或追加补充说明。
            </p>
          )}
          <button
            type="button"
            className="btn btn-primary btn-block"
            onClick={() => void handleAdvance("next")}
            disabled={busy !== null || (Boolean(agentStage) && !selectedAgent)}
          >
            {busy === "next" ? (
              <IconSpinner size={14} />
            ) : (
              <IconPlay size={14} />
            )}
            开始下一步：{stageLabel(nextStage)}
          </button>
        </div>

        <div className="step-advance-card auto">
          <div className="step-advance-card-head">
            <IconChevronRight size={14} /> 后续自动跑完
          </div>
          <p className="muted small">
            将任务执行模式切换为「全程自动」，启动 {stageLabel(nextStage)}{" "}
            后连续执行剩余全部阶段直至门禁判定。
          </p>
          <button
            type="button"
            className="btn btn-secondary btn-block"
            onClick={() => void handleAdvance("auto")}
            disabled={busy !== null || (Boolean(agentStage) && !selectedAgent)}
          >
            {busy === "auto" ? (
              <IconSpinner size={14} />
            ) : (
              <IconChevronRight size={14} />
            )}
            后续自动跑完
          </button>
        </div>

        <div className="step-advance-card reject">
          <div className="step-advance-card-head">
            <IconX size={14} /> 拒绝关闭
          </div>
          <div className="field">
            <label>拒绝原因（可选）</label>
            <input
              type="text"
              maxLength={10000}
              value={rejectComment}
              placeholder="填写拒绝或关闭原因"
              onChange={(event) => setRejectComment(event.target.value)}
              disabled={busy !== null}
            />
          </div>
          <button
            type="button"
            className="btn btn-danger-outline btn-block"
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
