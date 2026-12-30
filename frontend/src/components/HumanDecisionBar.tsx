import { useMemo, useState } from "react";
import { ApiError, describeError, submitAction } from "../api/client";
import type { AgentProfile, RunDetail } from "../api/types";
import { IconAlert, IconCheck, IconMerge, IconRotate, IconSpinner, IconX } from "./Icons";

interface HumanDecisionBarProps {
  run: RunDetail;
  profiles: AgentProfile[];
  onUpdated: () => Promise<void> | void;
}

interface Feedback {
  kind: "error" | "success";
  message: string;
  conflictFiles?: string[];
  dirtyFiles?: string[];
}

function toStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

export function HumanDecisionBar({ run, profiles, onUpdated }: HumanDecisionBarProps) {
  const [mergeStrategy, setMergeStrategy] = useState<"no_ff" | "squash">("no_ff");
  const [mergeComment, setMergeComment] = useState("");
  const [changeComment, setChangeComment] = useState("");
  const [overrideAgent, setOverrideAgent] = useState("");
  const [rejectComment, setRejectComment] = useState("");
  const [busy, setBusy] = useState<"merge" | "changes" | "reject" | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const implementProfiles = useMemo(
    () =>
      profiles.filter(
        (profile) =>
          profile.enabled && profile.supported_stages.includes("implement"),
      ),
    [profiles],
  );

  const waitingHuman = run.status === "WAITING_HUMAN";
  const gate = run.latest_gate;
  const conflictFiles = gate?.merge_conflict_files ?? [];

  const handleError = (err: unknown) => {
    if (err instanceof ApiError && err.status === 409) {
      const conflicts = toStringArray(err.details?.conflict_files);
      const dirty = toStringArray(err.details?.dirty_files);
      setFeedback({
        kind: "error",
        message: describeError(err),
        conflictFiles: conflicts.length > 0 ? conflicts : undefined,
        dirtyFiles: dirty.length > 0 ? dirty : undefined,
      });
      return;
    }
    setFeedback({ kind: "error", message: describeError(err) });
  };

  const handleApproveMerge = async () => {
    setFeedback(null);
    setBusy("merge");
    try {
      await submitAction(run.id, {
        action: "approve_merge",
        comment: mergeComment.trim() || undefined,
        merge_strategy: mergeStrategy,
      });
      setMergeComment("");
      setFeedback({ kind: "success", message: "已批准并完成本地合并" });
      await onUpdated();
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(null);
    }
  };

  const handleRequestChanges = async () => {
    setFeedback(null);
    if (!changeComment.trim()) {
      setFeedback({ kind: "error", message: "打回重做必须填写修改意见" });
      return;
    }
    setBusy("changes");
    try {
      const response = (await submitAction(run.id, {
        action: "request_changes",
        comment: changeComment.trim(),
        override_implement_agent: overrideAgent || undefined,
      })) as { iteration?: number };
      setChangeComment("");
      setFeedback({
        kind: "success",
        message: `已打回实现，进入第 ${response?.iteration ?? run.iteration + 1} 轮迭代`,
      });
      await onUpdated();
    } catch (err) {
      handleError(err);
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
      handleError(err);
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className={`human-panel ${waitingHuman ? "waiting" : "passed"}`}>
      <div className="human-panel-head">
        <div className="human-panel-title">
          <span className={`human-icon ${waitingHuman ? "waiting" : "passed"}`}>
            {waitingHuman ? <IconAlert size={20} /> : <IconCheck size={20} />}
          </span>
          <div>
            <h2>{waitingHuman ? "需要人工决策" : "门禁已通过，等待人工确认合并"}</h2>
            <p className="muted small">
              {waitingHuman
                ? gate?.summary ?? "硬门禁命中或风险分超阈值，请审查后决定合并、打回或拒绝"
                : "全部门禁规则通过，可批准合并到本地基准分支，或附意见打回继续优化"}
            </p>
          </div>
        </div>
        {run.risk_score !== null && (
          <span className={`risk-badge large ${run.risk_score > 50 ? "risk-high" : ""}`}>
            风险分 {run.risk_score}
          </span>
        )}
      </div>

      {conflictFiles.length > 0 && (
        <div className="alert alert-warning">
          <IconAlert size={15} />
          <span>上次自动合并存在冲突文件：{conflictFiles.join("、")}</span>
        </div>
      )}

      {feedback && (
        <div className={`alert ${feedback.kind === "success" ? "alert-success" : "alert-error"}`}>
          {feedback.kind === "success" ? <IconCheck size={15} /> : <IconAlert size={15} />}
          <div>
            <span>{feedback.message}</span>
            {feedback.conflictFiles && feedback.conflictFiles.length > 0 && (
              <div className="conflict-files">
                冲突文件（已干净中止合并）：{feedback.conflictFiles.join("、")}
              </div>
            )}
            {feedback.dirtyFiles && feedback.dirtyFiles.length > 0 && (
              <div className="conflict-files">
                目标仓库未提交文件：{feedback.dirtyFiles.join("、")}
              </div>
            )}
          </div>
        </div>
      )}

      <div className="human-actions-grid">
        <div className="human-action-card approve">
          <div className="human-action-head">
            <IconMerge size={14} /> 批准并本地合并
          </div>
          <div className="field">
            <label>合并策略</label>
            <select
              value={mergeStrategy}
              onChange={(event) =>
                setMergeStrategy(event.target.value as "no_ff" | "squash")
              }
              disabled={busy !== null}
            >
              <option value="no_ff">--no-ff（保留完整提交历史）</option>
              <option value="squash">--squash（压缩为单个提交）</option>
            </select>
          </div>
          <div className="field">
            <label>合并备注（可选）</label>
            <input
              type="text"
              value={mergeComment}
              maxLength={10000}
              placeholder="填写审批说明"
              onChange={(event) => setMergeComment(event.target.value)}
              disabled={busy !== null}
            />
          </div>
          <button
            type="button"
            className="btn btn-primary btn-block"
            onClick={() => void handleApproveMerge()}
            disabled={busy !== null}
          >
            {busy === "merge" ? <IconSpinner size={14} /> : <IconMerge size={14} />}
            批准并本地合并
          </button>
        </div>

        <div className="human-action-card changes">
          <div className="human-action-head">
            <IconRotate size={14} /> 附意见打回重做
          </div>
          <div className="field">
            <label>
              修改意见 <span className="required">*</span>
            </label>
            <textarea
              rows={3}
              value={changeComment}
              maxLength={10000}
              placeholder="说明需要修复的问题与补充要求，将注入下一轮 implement 节点"
              onChange={(event) => setChangeComment(event.target.value)}
              disabled={busy !== null}
            />
          </div>
          <div className="field">
            <label>下一轮实现 Agent（可选覆盖）</label>
            <select
              value={overrideAgent}
              onChange={(event) => setOverrideAgent(event.target.value)}
              disabled={busy !== null}
            >
              <option value="">
                沿用当前实现 Agent
                {run.stage_agents?.implement ? `（${run.stage_agents.implement}）` : ""}
              </option>
              {implementProfiles.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.name} ({profile.id})
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            className="btn btn-warning btn-block"
            onClick={() => void handleRequestChanges()}
            disabled={busy !== null}
          >
            {busy === "changes" ? <IconSpinner size={14} /> : <IconRotate size={14} />}
            附意见打回重做（第 {run.iteration + 1} 轮）
          </button>
        </div>

        <div className="human-action-card reject">
          <div className="human-action-head">
            <IconX size={14} /> 拒绝关闭
          </div>
          <div className="field">
            <label>拒绝原因（可选）</label>
            <input
              type="text"
              value={rejectComment}
              maxLength={10000}
              placeholder="填写拒绝或关闭原因"
              onChange={(event) => setRejectComment(event.target.value)}
              disabled={busy !== null}
            />
          </div>
          <p className="muted small">
            拒绝后任务进入终态 REJECTED，不再继续执行；Worktree 可在任务头部手动清理。
          </p>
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
