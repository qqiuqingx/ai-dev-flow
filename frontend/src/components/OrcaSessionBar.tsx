import { useEffect, useMemo, useState } from "react";
import { describeError, openOrcaStep, sendOrcaMessage } from "../api/client";
import type { StepSummary } from "../api/types";
import {
  IconAlert,
  IconCheck,
  IconExternal,
  IconSpinner,
  IconTerminal,
} from "./Icons";
import { stageLabel } from "../utils/format";

interface OrcaSessionBarProps {
  runId: string;
  steps: StepSummary[];
  selectedStepId: string | null;
  onRefresh: () => Promise<void> | void;
}

interface SessionFeedback {
  kind: "success" | "error";
  message: string;
}

function dispatchIdOf(step: StepSummary): string {
  const metrics = step.metrics;
  if (!metrics) return "";
  const value = metrics.orca_dispatch_id ?? metrics.dispatch_id;
  return typeof value === "string" ? value.trim() : "";
}

function pickSessionStep(
  steps: StepSummary[],
  selectedStepId: string | null,
): StepSummary | null {
  const candidates = steps.filter((step) => Boolean(dispatchIdOf(step)));
  if (candidates.length === 0) return null;
  if (selectedStepId) {
    const selected = candidates.find((step) => step.id === selectedStepId);
    if (selected) return selected;
  }
  for (let index = candidates.length - 1; index >= 0; index -= 1) {
    if (candidates[index].status === "RUNNING") return candidates[index];
  }
  return candidates[candidates.length - 1];
}

export function OrcaSessionBar({
  runId,
  steps,
  selectedStepId,
  onRefresh,
}: OrcaSessionBarProps) {
  const activeStep = useMemo(
    () => pickSessionStep(steps, selectedStepId),
    [steps, selectedStepId],
  );
  const metrics = activeStep?.metrics ?? {};
  const dispatchId = activeStep ? dispatchIdOf(activeStep) : "";
  const taskId =
    typeof (metrics.orca_task_id ?? metrics.task_id) === "string"
      ? String(metrics.orca_task_id ?? metrics.task_id)
      : "";
  const orcaRunId =
    typeof (metrics.orca_run_id ?? metrics.run_id) === "string"
      ? String(metrics.orca_run_id ?? metrics.run_id)
      : "";
  const environment =
    typeof metrics.orca_environment === "string" ? metrics.orca_environment : "";
  const workerState =
    typeof metrics.orca_worker_state === "string"
      ? metrics.orca_worker_state
      : typeof metrics.state === "string"
        ? metrics.state
        : "";
  const workerStage =
    typeof metrics.orca_worker_stage === "string"
      ? metrics.orca_worker_stage
      : typeof metrics.stage === "string"
        ? metrics.stage
        : "";
  const terminalHandle =
    typeof metrics.orca_terminal_handle === "string"
      ? metrics.orca_terminal_handle
      : "";
  const waiting = Boolean(metrics.orca_waiting_on_human);
  const waitReason =
    typeof metrics.orca_wait_reason === "string"
      ? metrics.orca_wait_reason
      : "";
  const waitQuestion =
    typeof metrics.orca_wait_question === "string"
      ? metrics.orca_wait_question
      : "";

  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [opening, setOpening] = useState(false);
  const [feedback, setFeedback] = useState<SessionFeedback | null>(null);

  useEffect(() => {
    setFeedback(null);
    setMessage("");
    setSending(false);
    setOpening(false);
  }, [activeStep?.id]);

  if (!activeStep || !dispatchId) return null;

  const handleSend = async () => {
    const trimmed = message.trim();
    if (!trimmed || sending) return;
    setFeedback(null);
    setSending(true);
    try {
      const result = await sendOrcaMessage(runId, activeStep.id, {
        message: trimmed,
      });
      const via = result.method === "reply" ? "reply 答复" : "send 指令";
      const fallback = result.reply_fallback
        ? "（原消息已失效，已自动回退为 send）"
        : result.degraded
          ? "（已降级发送）"
          : "";
      setFeedback({
        kind: "success",
        message: `已通过 Orca ${via} 发送给 Worker${fallback}`,
      });
      setMessage("");
      await onRefresh();
    } catch (err) {
      setFeedback({ kind: "error", message: `发送失败：${describeError(err)}` });
    } finally {
      setSending(false);
    }
  };

  const handleOpen = async () => {
    if (opening) return;
    setFeedback(null);
    setOpening(true);
    try {
      const result = await openOrcaStep(runId, activeStep.id, { mode: "auto" });
      const text = result.focused_terminal
        ? "已在 Orca 定位到该 Worker 会话"
        : result.degraded
          ? "无法直接定位会话，已降级在 Orca 打开对应工作区"
          : "已在 Orca 打开";
      setFeedback({ kind: "success", message: text });
    } catch (err) {
      setFeedback({
        kind: "error",
        message: `在 Orca 查看失败：${describeError(err)}`,
      });
    } finally {
      setOpening(false);
    }
  };

  return (
    <section
      className={`card orca-session-card ${
        waiting ? "orca-session-waiting" : ""
      }`}
    >
      <div className="orca-session-head">
        <div className="orca-session-title">
          <span className="orca-session-dot" />
          <strong>Orca 会话</strong>
          <span className="badge tone-blue badge-compact">
            {stageLabel(activeStep.stage)}
          </span>
          {waiting ? (
            <span className="badge tone-amber badge-compact">等待人工回复</span>
          ) : (
            workerState && (
              <span className="badge tone-slate badge-compact">
                {workerState}
              </span>
            )
          )}
        </div>
        <div className="orca-session-actions">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void handleOpen()}
            disabled={opening}
            title="在 Orca 中定位该 Step 对应的 Worker 会话或工作区"
          >
            {opening ? <IconSpinner size={14} /> : <IconExternal size={14} />}
            在 Orca 查看
          </button>
        </div>
      </div>

      {waiting && (
        <div className="alert alert-warning orca-wait-banner">
          <IconAlert size={15} />
          <div className="orca-wait-content">
            <strong>Orca Worker 等待人工回复</strong>
            {waitReason && (
              <span className="orca-wait-reason">等待原因：{waitReason}</span>
            )}
            {waitQuestion && (
              <span className="orca-wait-question">
                待确认问题：{waitQuestion}
              </span>
            )}
          </div>
        </div>
      )}

      <div className="orca-session-meta">
        <div className="orca-meta-item">
          <span>Dispatch ID</span>
          <code>{dispatchId}</code>
        </div>
        {taskId && (
          <div className="orca-meta-item">
            <span>Task ID</span>
            <code>{taskId}</code>
          </div>
        )}
        {orcaRunId && (
          <div className="orca-meta-item">
            <span>Orca Run ID</span>
            <code>{orcaRunId}</code>
          </div>
        )}
        {environment && (
          <div className="orca-meta-item">
            <span>环境</span>
            <code>{environment}</code>
          </div>
        )}
        {workerStage && (
          <div className="orca-meta-item">
            <span>Worker 阶段</span>
            <code>{workerStage}</code>
          </div>
        )}
        {terminalHandle && (
          <div className="orca-meta-item">
            <span>终端句柄</span>
            <code>{terminalHandle}</code>
          </div>
        )}
      </div>

      <div className="orca-session-send">
        <label className="orca-send-field">
          <span>
            向 Orca Worker 发送指令
            {waiting ? "（将作为等待问题的答复）" : ""}
          </span>
          <textarea
            className="orca-send-input"
            rows={2}
            value={message}
            onChange={(event) => setMessage(event.target.value)}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault();
                void handleSend();
              }
            }}
            placeholder="输入要发给该 Orca Worker 的指令或答复，Cmd/Ctrl+Enter 快捷发送"
            maxLength={10000}
            disabled={sending}
          />
        </label>
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => void handleSend()}
          disabled={sending || !message.trim()}
          title="通过 orca orchestration reply / send 发送给该 Worker"
        >
          {sending ? <IconSpinner size={14} /> : <IconTerminal size={14} />}
          发送指令
        </button>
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
    </section>
  );
}
