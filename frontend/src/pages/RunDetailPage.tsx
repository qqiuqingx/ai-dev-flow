import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  cancelRun,
  cleanupWorktree,
  describeError,
  getRun,
  listProfiles,
  openInOrca,
  proceedNext,
  runReportUrl,
} from "../api/client";
import type {
  AgentProfile,
  RunDetail,
  StepSummary,
} from "../api/types";
import { DecomposeConfirmBar } from "../components/DecomposeConfirmBar";
import { DecomposeTab } from "../components/DecomposeTab";
import { DiffTab } from "../components/DiffTab";
import { HumanActionsPanel } from "../components/HumanActionsPanel";
import { HumanDecisionBar } from "../components/HumanDecisionBar";
import {
  IconAlert,
  IconArrowLeft,
  IconCheck,
  IconDownload,
  IconExternal,
  IconFile,
  IconLayers,
  IconShield,
  IconSpinner,
  IconStop,
  IconTerminal,
  IconTrash,
} from "../components/Icons";
import { LogTerminal } from "../components/LogTerminal";
import { OrcaSessionBar } from "../components/OrcaSessionBar";
import { ReviewGateTab } from "../components/ReviewGateTab";
import { StageTimeline } from "../components/StageTimeline";
import { StatusBadge } from "../components/StatusBadge";
import { StepAdvanceBar } from "../components/StepAdvanceBar";
import { StepRetryModal } from "../components/StepRetryModal";
import {
  canCancelStatus,
  executionModeLabel,
  formatDateTime,
  formatDuration,
  maxIteration,
  riskTone,
} from "../utils/format";

type MainTab = "logs" | "decompose" | "diff" | "review";

interface HeaderFeedback {
  kind: "success" | "error";
  message: string;
}

export function RunDetailPage() {
  const { runId: runIdParam } = useParams<{ runId: string }>();
  const runId = runIdParam ?? "";

  const [run, setRun] = useState<RunDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [profiles, setProfiles] = useState<AgentProfile[]>([]);
  const [selectedIteration, setSelectedIteration] = useState(1);
  const [activeTab, setActiveTab] = useState<MainTab>("logs");
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [retryTarget, setRetryTarget] = useState<StepSummary | null>(null);
  const [canceling, setCanceling] = useState(false);
  const [cleaning, setCleaning] = useState(false);
  const [proceeding, setProceeding] = useState(false);
  const [openingOrca, setOpeningOrca] = useState<"worktree" | "diff" | null>(
    null,
  );
  const [headerFeedback, setHeaderFeedback] = useState<HeaderFeedback | null>(null);

  const lastRunIterationRef = useRef<number | null>(null);
  const userPickedStepRef = useRef(false);

  const loadRun = useCallback(
    async (silent = false) => {
      if (!runId) return;
      if (!silent) setLoading(true);
      try {
        const data = await getRun(runId);
        setRun(data);
        setError(null);
      } catch (err) {
        if (!silent) setRun(null);
        setError(describeError(err));
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [runId],
  );

  useEffect(() => {
    if (!runId) return;
    setRun(null);
    setLoading(true);
    setError(null);
    setActiveTab("logs");
    setSelectedStepId(null);
    setRetryTarget(null);
    setHeaderFeedback(null);
    setProceeding(false);
    setOpeningOrca(null);
    lastRunIterationRef.current = null;
    userPickedStepRef.current = false;
    void loadRun(false);
  }, [runId, loadRun]);

  useEffect(() => {
    listProfiles()
      .then(setProfiles)
      .catch(() => setProfiles([]));
  }, []);

  useEffect(() => {
    if (!run) return;
    if (lastRunIterationRef.current === null || lastRunIterationRef.current !== run.iteration) {
      lastRunIterationRef.current = run.iteration;
      userPickedStepRef.current = false;
      setSelectedIteration(run.iteration);
    }
  }, [run]);

  const refreshRun = useCallback(async () => {
    await loadRun(true);
  }, [loadRun]);

  useEffect(() => {
    if (!run) return;
    if (run.status !== "QUEUED" && run.status !== "RUNNING") return;
    const timer = window.setInterval(() => {
      void loadRun(true);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [run, loadRun]);

  useEffect(() => {
    if (!run) return;
    const iterationSteps = run.steps.filter((step) => step.iteration === selectedIteration);
    if (
      userPickedStepRef.current &&
      selectedStepId &&
      iterationSteps.some((step) => step.id === selectedStepId)
    ) {
      return;
    }
    const running = iterationSteps.filter((step) => step.status === "RUNNING");
    let pick: StepSummary | null = null;
    if (running.length > 0) {
      pick = running[running.length - 1];
    } else if (iterationSteps.length > 0) {
      pick = iterationSteps[iterationSteps.length - 1];
    } else if (run.steps.length > 0) {
      pick = run.steps[run.steps.length - 1];
    }
    setSelectedStepId(pick ? pick.id : null);
  }, [run, selectedIteration, selectedStepId]);

  const iterationOptions = useMemo(() => {
    if (!run) return [1];
    const max = maxIteration(run.steps, run.iteration);
    return Array.from({ length: max }, (_, index) => index + 1);
  }, [run]);

  const handleSelectStep = (step: StepSummary) => {
    userPickedStepRef.current = true;
    if (step.iteration !== selectedIteration) {
      setSelectedIteration(step.iteration);
    }
    setSelectedStepId(step.id);
    setActiveTab("logs");
  };

  const handleCancel = async () => {
    if (!run) return;
    if (!window.confirm("确认中止该任务？当前正在执行的节点将被终止。")) return;
    setHeaderFeedback(null);
    setCanceling(true);
    try {
      await cancelRun(run.id, "用户中止");
      setHeaderFeedback({ kind: "success", message: "任务已中止" });
      await refreshRun();
    } catch (err) {
      setHeaderFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setCanceling(false);
    }
  };

  const handleQuickProceedNext = async () => {
    if (!run || proceeding) return;
    setHeaderFeedback(null);
    setProceeding(true);
    try {
      await proceedNext(run.id);
      userPickedStepRef.current = false;
      setSelectedStepId(null);
      setSelectedIteration(run.iteration);
      setActiveTab("logs");
      setHeaderFeedback({ kind: "success", message: "已启动下一步" });
      await refreshRun();
    } catch (err) {
      setHeaderFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setProceeding(false);
    }
  };

  const handleDownloadReport = () => {
    if (!run) return;
    const link = document.createElement("a");
    link.href = runReportUrl(run.id, "markdown");
    link.download = `${run.id}_report.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
  };

  const handleOpenInOrca = async (mode: "worktree" | "diff") => {
    if (!run || openingOrca) return;
    setHeaderFeedback(null);
    setOpeningOrca(mode);
    try {
      const result = await openInOrca(run.id, { mode });
      const suffix = result.degraded
        ? "（已自动注册/降级打开该工作区）"
        : "";
      setHeaderFeedback({
        kind: "success",
        message:
          mode === "diff"
            ? `已在 Orca 以 Diff 模式打开变更文件${suffix}`
            : `已在 Orca 打开 Worktree${suffix}`,
      });
    } catch (err) {
      setHeaderFeedback({
        kind: "error",
        message: `在 Orca 打开失败：${describeError(err)}`,
      });
    } finally {
      setOpeningOrca(null);
    }
  };

  const handleCleanupWorktree = async () => {
    if (!run) return;
    setHeaderFeedback(null);
    setCleaning(true);
    try {
      await cleanupWorktree(run.id);
      setHeaderFeedback({ kind: "success", message: "Worktree 已清理" });
      await refreshRun();
    } catch (err) {
      setHeaderFeedback({ kind: "error", message: describeError(err) });
    } finally {
      setCleaning(false);
    }
  };

  if (loading && !run) {
    return (
      <div className="card">
        <div className="card-body inline-loading">
          <IconSpinner size={18} /> 正在加载任务详情…
        </div>
      </div>
    );
  }

  if (!run) {
    return (
      <div className="card">
        <div className="card-body empty-state">
          <IconAlert size={28} />
          <strong>无法加载任务 {runId}</strong>
          <span className="muted">{error ?? "任务不存在或已被删除"}</span>
          <Link to="/" className="btn btn-secondary">
            <IconArrowLeft size={14} /> 返回任务列表
          </Link>
        </div>
      </div>
    );
  }

  const showDecisionBar = run.status === "WAITING_HUMAN" || run.status === "AUTO_PASSED";
  const showDecomposeConfirm = run.status === "WAITING_DECOMPOSE_CONFIRM";
  const showStepAdvance = run.status === "WAITING_NEXT_STEP" && Boolean(run.next_stage);
  const decomposeQuestionCount = run.latest_decompose?.open_questions?.length ?? 0;
  const decomposeRiskCount = run.latest_decompose?.risks?.length ?? 0;
  const canCleanup =
    run.status !== "RUNNING" && run.status !== "QUEUED" && Boolean(run.worktree_path);

  return (
    <div className="page-run-detail">
      <div className="breadcrumb">
        <Link to="/" className="breadcrumb-link">
          <IconArrowLeft size={14} /> 任务列表
        </Link>
        <span className="muted">/</span>
        <span className="mono">{run.id}</span>
      </div>

      <section className="card run-header">
        <div className="run-header-top">
          <div className="run-header-main">
            <div className="run-title-row">
              <h1>{run.title}</h1>
              <StatusBadge status={run.status} />
              {run.source_type === "jira" ? (
                <span className="source-cell">
                  <span className="badge tone-blue badge-compact">Jira</span>
                  <code>{run.source_key}</code>
                </span>
              ) : (
                <span className="badge tone-slate badge-compact">手动</span>
              )}
            </div>
            <div className="run-meta-grid">
              <div className="run-meta-item">
                <span>Run ID</span>
                <code>{run.id}</code>
              </div>
              <div className="run-meta-item">
                <span>仓库</span>
                <strong>{run.repo_id}</strong>
              </div>
              <div className="run-meta-item">
                <span>基准分支 ← 特性分支</span>
                <code>
                  {run.base_branch}
                  {run.feature_branch ? ` ← ${run.feature_branch}` : ""}
                </code>
              </div>
              <div className="run-meta-item">
                <span>当前阶段</span>
                <strong>
                  {run.current_stage ?? "—"}
                  {run.status === "RUNNING" && (
                    <IconSpinner size={12} style={{ marginLeft: 6 }} />
                  )}
                </strong>
              </div>
              <div className="run-meta-item">
                <span>风险分</span>
                {run.risk_score === null || run.risk_score === undefined ? (
                  <span className="muted">—</span>
                ) : (
                  <span className={`risk-badge ${riskTone(run.risk_score)}`}>
                    {run.risk_score}
                  </span>
                )}
              </div>
              <div className="run-meta-item">
                <span>执行模式</span>
                <strong>{executionModeLabel(run.execution_mode)}</strong>
              </div>
              <div className="run-meta-item">
                <span>自动合并</span>
                <strong>{run.auto_merge ? "开启" : "关闭"}</strong>
              </div>
              <div className="run-meta-item">
                <span>耗时</span>
                <strong>{formatDuration(run.duration_ms)}</strong>
              </div>
              <div className="run-meta-item">
                <span>创建时间</span>
                <span>{formatDateTime(run.created_at)}</span>
              </div>
              {run.worktree_path && (
                <div className="run-meta-item run-meta-wide">
                  <span>Worktree 路径</span>
                  <code>{run.worktree_path}</code>
                </div>
              )}
            </div>
          </div>
          <div className="run-header-actions">
            <label className="iteration-select">
              <span>迭代轮次</span>
              <select
                value={selectedIteration}
                onChange={(event) => {
                  userPickedStepRef.current = false;
                  setSelectedIteration(Number(event.target.value));
                }}
              >
                {[...iterationOptions].reverse().map((value) => (
                  <option key={value} value={value}>
                    第 {value} 轮{value === run.iteration ? "（当前）" : ""}
                  </option>
                ))}
              </select>
            </label>
            {run.worktree_path && (
              <>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => void handleOpenInOrca("worktree")}
                  disabled={openingOrca !== null}
                  title="调用 orca CLI 在 Orca 中打开该 Run 的 Worktree 目录"
                >
                  {openingOrca === "worktree" ? (
                    <IconSpinner size={14} />
                  ) : (
                    <IconExternal size={14} />
                  )}
                  在 Orca 打开
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => void handleOpenInOrca("diff")}
                  disabled={openingOrca !== null}
                  title="调用 orca file open-changed --mode diff 在 Orca 中查看该 Run 的变更文件"
                >
                  {openingOrca === "diff" ? (
                    <IconSpinner size={14} />
                  ) : (
                    <IconFile size={14} />
                  )}
                  在 Orca 查看 Diff
                </button>
              </>
            )}
            <button
              type="button"
              className="btn btn-secondary"
              onClick={handleDownloadReport}
              title="下载包含需求、拆解、Diff、验证、审查、门禁与人工记录的 Markdown 归档报告"
            >
              <IconDownload size={14} />
              导出归档报告
            </button>
            {canCancelStatus(run.status) && (
              <button
                type="button"
                className="btn btn-danger-outline"
                onClick={() => void handleCancel()}
                disabled={canceling}
              >
                {canceling ? <IconSpinner size={14} /> : <IconStop size={14} />}
                中止任务
              </button>
            )}
            {canCleanup && (
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => void handleCleanupWorktree()}
                disabled={cleaning}
              >
                {cleaning ? <IconSpinner size={14} /> : <IconTrash size={14} />}
                清理 Worktree
              </button>
            )}
          </div>
        </div>

        {run.group && (
          <div className="run-group-banner">
            <div className="run-group-banner-title">
              <span className="group-banner-icon">
                <IconLayers size={15} />
              </span>
              <span>
                所属跨仓任务组：<strong>{run.group.title}</strong>
              </span>
              <code>{run.group.id}</code>
            </div>
            <div className="group-sibling-tags">
              {run.group.runs.map((sibling) => (
                <Link
                  key={sibling.id}
                  to={`/runs/${encodeURIComponent(sibling.id)}`}
                  className={`group-sibling-tag ${
                    sibling.id === run.id ? "current" : ""
                  }`}
                  title={`${sibling.id} · ${sibling.status}`}
                >
                  <span className="mono">{sibling.repo_id}</span>
                  <StatusBadge status={sibling.status} compact showDot={false} />
                </Link>
              ))}
            </div>
          </div>
        )}

        {run.error_message && (
          <div className="alert alert-error">
            <IconAlert size={15} />
            <span>{run.error_message}</span>
          </div>
        )}
        {headerFeedback && (
          <div
            className={`alert ${
              headerFeedback.kind === "success" ? "alert-success" : "alert-error"
            }`}
          >
            {headerFeedback.kind === "success" ? (
              <IconCheck size={15} />
            ) : (
              <IconAlert size={15} />
            )}
            <span>{headerFeedback.message}</span>
          </div>
        )}
      </section>

      <section className="card pipeline-card">
        <div className="card-header">
          <h3>流水线进度</h3>
          <span className="badge tone-slate badge-compact">第 {selectedIteration} 轮</span>
        </div>
        <div className="card-body">
          <StageTimeline
            run={run}
            iteration={selectedIteration}
            selectedStepId={selectedStepId}
            onSelectStep={handleSelectStep}
            onRequestRetry={(step) => setRetryTarget(step)}
            onProceedNext={showStepAdvance ? handleQuickProceedNext : undefined}
            advancingNext={proceeding}
          />
        </div>
      </section>

      <OrcaSessionBar
        runId={run.id}
        steps={run.steps}
        selectedStepId={selectedStepId}
        onRefresh={refreshRun}
      />

      {showDecomposeConfirm && (
        <DecomposeConfirmBar
          run={run}
          profiles={profiles}
          onUpdated={async (switchToLogs) => {
            if (switchToLogs) {
              userPickedStepRef.current = false;
              setSelectedStepId(null);
              setSelectedIteration(run.iteration);
              setActiveTab("logs");
            }
            await refreshRun();
          }}
          onOpenDecomposeTab={() => setActiveTab("decompose")}
        />
      )}

      {showStepAdvance && (
        <StepAdvanceBar run={run} profiles={profiles} onUpdated={refreshRun} />
      )}

      {showDecisionBar && (
        <HumanDecisionBar run={run} profiles={profiles} onUpdated={refreshRun} />
      )}

      <div className="tabs-wrapper">
        <div className="tabs-bar" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "logs"}
            className={`tab ${activeTab === "logs" ? "active" : ""}`}
            onClick={() => setActiveTab("logs")}
          >
            <IconTerminal size={15} /> 实时日志
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "decompose"}
            className={`tab ${activeTab === "decompose" ? "active" : ""}`}
            onClick={() => setActiveTab("decompose")}
          >
            <IconFile size={15} /> 需求与拆解
            {decomposeQuestionCount > 0 && (
              <span className="tab-count-badge tone-amber">
                {decomposeQuestionCount} 待确认
              </span>
            )}
            {decomposeRiskCount > 0 && (
              <span className="tab-count-badge tone-red">
                {decomposeRiskCount} 风险
              </span>
            )}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "diff"}
            className={`tab ${activeTab === "diff" ? "active" : ""}`}
            onClick={() => setActiveTab("diff")}
          >
            <IconFile size={15} /> 代码 Diff &amp; 验证
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "review"}
            className={`tab ${activeTab === "review" ? "active" : ""}`}
            onClick={() => setActiveTab("review")}
          >
            <IconShield size={15} /> 审查与门禁
          </button>
        </div>

        <div className="tab-panel">
          {activeTab === "logs" && (
            <LogTerminal
              runId={run.id}
              steps={run.steps}
              selectedStepId={selectedStepId}
              onSelectStepId={(stepId) => {
                userPickedStepRef.current = true;
                const matched = run.steps.find((step) => step.id === stepId);
                if (matched && matched.iteration !== selectedIteration) {
                  setSelectedIteration(matched.iteration);
                }
                setSelectedStepId(stepId);
              }}
            />
          )}
          {activeTab === "decompose" && (
            <DecomposeTab
              run={run}
              iteration={selectedIteration}
              onUpdated={refreshRun}
            />
          )}
          {activeTab === "diff" && (
            <DiffTab run={run} iteration={selectedIteration} />
          )}
          {activeTab === "review" && (
            <ReviewGateTab run={run} iteration={selectedIteration} />
          )}
        </div>
      </div>

      <HumanActionsPanel actions={run.human_actions} />

      {retryTarget && (
        <StepRetryModal
          runId={run.id}
          step={retryTarget}
          profiles={profiles}
          onClose={() => setRetryTarget(null)}
          onSuccess={(response) => {
            setRetryTarget(null);
            userPickedStepRef.current = true;
            if (response.step) {
              if (response.step.iteration !== selectedIteration) {
                setSelectedIteration(response.step.iteration);
              }
              setSelectedStepId(response.step.id);
            }
            setActiveTab("logs");
            void refreshRun();
          }}
        />
      )}
    </div>
  );
}
