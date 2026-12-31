import type { RunDetail, RunStage, StepSummary } from "../api/types";
import {
  STAGE_ORDER,
  STAGE_SHORT,
  canRetryRun,
  findLatestSteps,
  formatDuration,
  stageLabel,
  stepStatusLabel,
} from "../utils/format";
import {
  IconAlert,
  IconCheck,
  IconClock,
  IconPlay,
  IconRotate,
  IconSpinner,
  IconStop,
  IconX,
} from "./Icons";

interface StageTimelineProps {
  run: RunDetail;
  iteration: number;
  selectedStepId: string | null;
  onSelectStep: (step: StepSummary) => void;
  onRequestRetry: (step: StepSummary) => void;
  onProceedNext?: () => void | Promise<void>;
  advancingNext?: boolean;
}

function StepStatusIcon({ status }: { status?: string }) {
  if (status === "SUCCEEDED") {
    return (
      <span className="stage-status-icon ok">
        <IconCheck size={14} />
      </span>
    );
  }
  if (status === "FAILED") {
    return (
      <span className="stage-status-icon fail">
        <IconX size={14} />
      </span>
    );
  }
  if (status === "RUNNING") {
    return (
      <span className="stage-status-icon running">
        <IconSpinner size={14} />
      </span>
    );
  }
  if (status === "CANCELLED") {
    return (
      <span className="stage-status-icon cancelled">
        <IconStop size={13} />
      </span>
    );
  }
  if (status === "PENDING") {
    return (
      <span className="stage-status-icon pending">
        <IconClock size={13} />
      </span>
    );
  }
  return (
    <span className="stage-status-icon neutral">
      <span className="dot" />
    </span>
  );
}

export function StageTimeline({
  run,
  iteration,
  selectedStepId,
  onSelectStep,
  onRequestRetry,
  onProceedNext,
  advancingNext = false,
}: StageTimelineProps) {
  const latestByStage = findLatestSteps(run.steps, iteration);
  const canRetry = canRetryRun(run.status);

  const carriedStep = (stage: RunStage): StepSummary | undefined => {
    const candidates = run.steps
      .filter((step) => step.stage === stage && step.iteration < iteration)
      .sort((a, b) => a.iteration - b.iteration || a.attempt - b.attempt);
    return candidates[candidates.length - 1];
  };

  return (
    <div className="pipeline-wrap">
      <div className="pipeline">
        {STAGE_ORDER.map((stage, index) => {
          const currentIterationStep = latestByStage.get(stage);
          const carried =
            !currentIterationStep && iteration > 1
              ? carriedStep(stage)
              : undefined;
          const step = currentIterationStep ?? carried;
          const status = step?.status;
          const isCurrent = run.current_stage === stage && run.status === "RUNNING";
          const isNext =
            run.status === "WAITING_NEXT_STEP" &&
            run.next_stage === stage &&
            iteration === run.iteration;
          const isSelected = Boolean(step && selectedStepId === step.id);
          return (
            <div className="pipeline-item" key={stage}>
              <div
                role={step ? "button" : undefined}
                tabIndex={step ? 0 : undefined}
                className={`stage-card status-${status ?? "none"} ${
                  isCurrent ? "is-current" : ""
                } ${isNext ? "is-next" : ""} ${
                  isSelected ? "is-selected" : ""
                } ${carried ? "is-carried" : ""}`}
                onClick={() => {
                  if (step) onSelectStep(step);
                }}
                onKeyDown={(event) => {
                  if (step && (event.key === "Enter" || event.key === " ")) {
                    event.preventDefault();
                    onSelectStep(step);
                  }
                }}
              >
                <div className="stage-card-head">
                  <span className="stage-index">{String(index + 1).padStart(2, "0")}</span>
                  <div className="stage-title">
                    <strong>{stageLabel(stage)}</strong>
                    <span className="mono stage-key">{stage}</span>
                  </div>
                  <StepStatusIcon status={status} />
                </div>
                <div className="stage-card-body">
                  {step ? (
                    <>
                      <div className="stage-meta-row">
                        <span className={`step-status-text status-${step.status}`}>
                          {stepStatusLabel(step.status)}
                        </span>
                        <span className="duration-pill">
                          <IconClock size={11} />
                          {formatDuration(step.metrics?.duration_ms)}
                        </span>
                      </div>
                      <div className="stage-meta-row">
                        <span className="stage-agent" title={step.agent_profile_id ?? "系统内置"}>
                          {step.agent_profile_id ? `Agent: ${step.agent_profile_id}` : "系统内置"}
                        </span>
                        <span className="attempt-badge">尝试 #{step.attempt}</span>
                      </div>
                      {(step.metrics?.orca_dispatch_id || step.metrics?.dispatch_id) && (
                        <div className="stage-meta-row stage-orca-row">
                          {step.metrics?.orca_waiting_on_human ? (
                            <span
                              className="badge tone-amber badge-compact orca-stage-badge"
                              title={
                                (typeof step.metrics.orca_wait_reason === "string" &&
                                  step.metrics.orca_wait_reason) ||
                                "Orca Worker 正在等待人工回复"
                              }
                            >
                              <span className="orca-pulse-dot" /> Orca 等待人工回复
                            </span>
                          ) : (
                            <span
                              className="badge tone-blue badge-compact orca-stage-badge"
                              title="该 Step 由 Orca Worker 执行"
                            >
                              Orca
                              {step.metrics?.orca_worker_state
                                ? ` · ${String(step.metrics.orca_worker_state)}`
                                : ""}
                            </span>
                          )}
                        </div>
                      )}
                      {carried && (
                        <div className="carried-note">沿用第 {carried.iteration} 轮结果</div>
                      )}
                      {step.error_message && (
                        <div className="stage-error" title={step.error_message}>
                          <IconAlert size={12} /> {step.error_message}
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="stage-empty">
                      {isNext
                        ? "待人工确认后启动"
                        : iteration > 1 && (stage === "fetch_input" || stage === "decompose")
                          ? "本轮未执行"
                          : "尚未执行"}
                    </div>
                  )}
                  {isNext && step && (
                    <div className="next-stage-note">下一阶段待启动</div>
                  )}
                </div>
                <div className="stage-card-foot">
                  <span className="stage-short">{STAGE_SHORT[stage]}</span>
                  {isNext && onProceedNext ? (
                    <button
                      type="button"
                      className="btn btn-primary btn-xs start-next-btn"
                      disabled={advancingNext}
                      onClick={(event) => {
                        event.stopPropagation();
                        void onProceedNext();
                      }}
                    >
                      <IconPlay size={12} /> 开始此步
                    </button>
                  ) : (
                    step &&
                    canRetry && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-xs retry-btn"
                        onClick={(event) => {
                          event.stopPropagation();
                          onRequestRetry(step);
                        }}
                      >
                        <IconRotate size={12} /> 重跑 / 换 Agent
                      </button>
                    )
                  )}
                </div>
              </div>
              {index < STAGE_ORDER.length - 1 && <div className="pipeline-connector" />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
