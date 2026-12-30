import { useMemo, useState } from "react";
import { describeError, retryStep } from "../api/client";
import type {
  AgentProfile,
  AgentStage,
  RetryStepResponse,
  StepSummary,
} from "../api/types";
import { AGENT_STAGE_LABELS, STAGE_AGENT_MAP, stageLabel, stepStatusLabel } from "../utils/format";
import { IconAlert, IconSpinner } from "./Icons";
import { Modal } from "./Modal";

interface StepRetryModalProps {
  runId: string;
  step: StepSummary;
  profiles: AgentProfile[];
  onClose: () => void;
  onSuccess: (response: RetryStepResponse) => void;
}

export function StepRetryModal({
  runId,
  step,
  profiles,
  onClose,
  onSuccess,
}: StepRetryModalProps) {
  const agentStage = STAGE_AGENT_MAP[step.stage] as AgentStage | undefined;
  const candidates = useMemo(
    () =>
      profiles.filter(
        (profile) =>
          profile.enabled &&
          agentStage !== undefined &&
          profile.supported_stages.includes(agentStage),
      ),
    [profiles, agentStage],
  );

  const [agentProfileId, setAgentProfileId] = useState("");
  const [instruction, setInstruction] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async () => {
    setError(null);
    if (instruction.length > 10000) {
      setError("补充说明不能超过 10000 字符");
      return;
    }
    setSubmitting(true);
    try {
      const result = await retryStep(runId, step.id, {
        agent_profile_id: agentProfileId || undefined,
        extra_instruction: instruction.trim() || undefined,
      });
      onSuccess(result);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      title={`重跑节点 · ${stageLabel(step.stage)}`}
      onClose={onClose}
      busy={submitting}
      width={560}
      footer={
        <>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void handleSubmit()}
            disabled={submitting}
          >
            {submitting ? <IconSpinner size={14} /> : null}
            开始重跑
          </button>
        </>
      }
    >
      <div className="retry-info">
        <div>
          <span className="muted small">第 {step.iteration} 轮 · 尝试 #{step.attempt}</span>
          <span className={`step-status-text status-${step.status}`} style={{ marginLeft: 8 }}>
            {stepStatusLabel(step.status)}
          </span>
        </div>
        <div className="mono small muted">Step ID: {step.id}</div>
        {step.error_message && (
          <div className="alert alert-error" style={{ marginTop: 10 }}>
            <IconAlert size={15} />
            <span>{step.error_message}</span>
          </div>
        )}
      </div>

      {agentStage ? (
        <div className="field">
          <label>{AGENT_STAGE_LABELS[agentStage]}切换（可选）</label>
          <select
            value={agentProfileId}
            onChange={(event) => setAgentProfileId(event.target.value)}
          >
            <option value="">
              沿用当前配置{step.agent_profile_id ? `（${step.agent_profile_id}）` : ""}
            </option>
            {candidates.map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.name} ({profile.id}) · {profile.adapter_type}
              </option>
            ))}
          </select>
          <p className="hint">切换后将持久化为该阶段默认 Agent，并用于本次重跑。</p>
        </div>
      ) : (
        <div className="alert alert-info">
          该节点为系统内置阶段，无需选择 Agent Profile。
        </div>
      )}

      <div className="field">
        <label>补充指令（可选）</label>
        <textarea
          rows={4}
          maxLength={10000}
          value={instruction}
          placeholder="追加给该节点的补充说明，例如：请重点检查空值边界条件"
          onChange={(event) => setInstruction(event.target.value)}
        />
      </div>

      {error && (
        <div className="alert alert-error">
          <IconAlert size={15} /> {error}
        </div>
      )}
    </Modal>
  );
}
