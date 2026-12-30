import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createRun,
  createRunGroup,
  describeError,
  fetchJiraIssue,
  fetchMyJiraIssues,
  getSettings,
  listProfiles,
  listRepos,
} from "../api/client";
import type {
  AgentProfile,
  AgentStage,
  ExecutionMode,
  MyJiraIssue,
  RequirementSpec,
  RepoConfig,
  RunSummary,
  Settings,
} from "../api/types";
import {
  AGENT_STAGES,
  AGENT_STAGE_LABELS,
  EXECUTION_MODES,
  EXECUTION_MODE_HINTS,
  EXECUTION_MODE_LABELS,
  formatJsonShort,
} from "../utils/format";
import {
  IconAlert,
  IconChevronRight,
  IconRefresh,
  IconSearch,
  IconSpinner,
  IconX,
} from "./Icons";

interface NewRunDrawerProps {
  open: boolean;
  onClose: () => void;
  onCreated: (run: RunSummary) => void;
}

type SourceType = "jira" | "manual";
type RepoMode = "single" | "multi";

interface MultiRepoSelection {
  selected: boolean;
  baseBranch: string;
}

const JIRA_TYPE_PILLS: Array<{ label: string; value: string }> = [
  { label: "全部未完成", value: "" },
  { label: "故事", value: "故事" },
  { label: "任务", value: "任务" },
  { label: "事务", value: "事务" },
  { label: "缺陷", value: "缺陷" },
];

function availableProfiles(profiles: AgentProfile[], stage: AgentStage): AgentProfile[] {
  return profiles.filter(
    (profile) => profile.enabled && profile.supported_stages.includes(stage),
  );
}

export function NewRunDrawer({ open, onClose, onCreated }: NewRunDrawerProps) {
  const [sourceType, setSourceType] = useState<SourceType>("manual");
  const [jiraKey, setJiraKey] = useState("");
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [preview, setPreview] = useState<RequirementSpec | null>(null);

  const [myIssues, setMyIssues] = useState<MyJiraIssue[]>([]);
  const [myIssuesMe, setMyIssuesMe] = useState("");
  const [myIssuesLoading, setMyIssuesLoading] = useState(false);
  const [myIssuesError, setMyIssuesError] = useState<string | null>(null);
  const [typeFilter, setTypeFilter] = useState("");
  const [projectChoice, setProjectChoice] = useState("");
  const [customProject, setCustomProject] = useState("");
  const [keywordFilter, setKeywordFilter] = useState("");
  const [includeDevOwner, setIncludeDevOwner] = useState(true);
  const [includeDone, setIncludeDone] = useState(false);
  const myIssuesRequestRef = useRef(0);

  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [manualKey, setManualKey] = useState("");

  const [repos, setRepos] = useState<RepoConfig[]>([]);
  const [profiles, setProfiles] = useState<AgentProfile[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [metaLoading, setMetaLoading] = useState(false);
  const [metaError, setMetaError] = useState<string | null>(null);

  const [repoMode, setRepoMode] = useState<RepoMode>("single");
  const [repoId, setRepoId] = useState("");
  const [baseBranch, setBaseBranch] = useState("");
  const [multiSelections, setMultiSelections] = useState<
    Record<string, MultiRepoSelection>
  >({});
  const [stageAgents, setStageAgents] = useState<Record<AgentStage, string>>({
    decompose: "",
    implement: "",
    review: "",
  });
  const [riskThreshold, setRiskThreshold] = useState("");
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("step_by_step");
  const [autoMerge, setAutoMerge] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const loadMeta = useCallback(async () => {
    setMetaLoading(true);
    setMetaError(null);
    try {
      const [repoList, profileList, currentSettings] = await Promise.all([
        listRepos(),
        listProfiles(),
        getSettings(),
      ]);
      setRepos(repoList);
      setProfiles(profileList);
      setSettings(currentSettings);
      const selections: Record<string, MultiRepoSelection> = {};
      for (const repo of repoList) {
        selections[repo.id] = {
          selected: false,
          baseBranch: repo.default_base_branch || "",
        };
      }
      setMultiSelections(selections);
      const firstRepo = repoList[0];
      const nextRepoId = firstRepo ? firstRepo.id : "";
      setRepoId(nextRepoId);
      setBaseBranch(firstRepo ? firstRepo.default_base_branch : "");
      const defaults = currentSettings.default_stage_agents ?? ({} as Record<AgentStage, string>);
      const nextAgents = {} as Record<AgentStage, string>;
      for (const stage of AGENT_STAGES) {
        const candidates = availableProfiles(profileList, stage);
        const preferred = defaults[stage];
        const validPreferred = candidates.find((item) => item.id === preferred);
        nextAgents[stage] = validPreferred?.id ?? candidates[0]?.id ?? "";
      }
      setStageAgents(nextAgents);
      const defaultMode = currentSettings.workflow?.default_execution_mode;
      setExecutionMode(EXECUTION_MODES.includes(defaultMode) ? defaultMode : "step_by_step");
      setAutoMerge(Boolean(currentSettings.gate?.default_auto_merge));
    } catch (error) {
      setMetaError(describeError(error));
    } finally {
      setMetaLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setSourceType("manual");
    setJiraKey("");
    setPreview(null);
    setPreviewError(null);
    setMyIssues([]);
    setMyIssuesMe("");
    setMyIssuesLoading(false);
    setMyIssuesError(null);
    setTypeFilter("");
    setProjectChoice("");
    setCustomProject("");
    setKeywordFilter("");
    setIncludeDevOwner(true);
    setIncludeDone(false);
    myIssuesRequestRef.current += 1;
    setTitle("");
    setDescription("");
    setManualKey("");
    setRiskThreshold("");
    setRepoMode("single");
    setMultiSelections({});
    setExecutionMode("step_by_step");
    setSubmitError(null);
    void loadMeta();
  }, [open, loadMeta]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose, submitting]);

  const selectedRepo = useMemo(
    () => repos.find((item) => item.id === repoId) ?? null,
    [repos, repoId],
  );

  const stageOptions = useMemo(() => {
    const result = {} as Record<AgentStage, AgentProfile[]>;
    for (const stage of AGENT_STAGES) {
      result[stage] = availableProfiles(profiles, stage);
    }
    return result;
  }, [profiles]);

  const handleRepoChange = (nextRepoId: string) => {
    setRepoId(nextRepoId);
    const repo = repos.find((item) => item.id === nextRepoId);
    setBaseBranch(repo ? repo.default_base_branch : "");
  };

  const effectiveProject =
    projectChoice === "__custom__" ? customProject.trim() : projectChoice;

  const loadMyIssues = useCallback(async () => {
    const requestSeq = myIssuesRequestRef.current + 1;
    myIssuesRequestRef.current = requestSeq;
    setMyIssuesLoading(true);
    setMyIssuesError(null);
    try {
      const data = await fetchMyJiraIssues({
        project: effectiveProject || undefined,
        types: typeFilter || undefined,
        include_done: includeDone,
        include_dev_owner: includeDevOwner,
        keyword: keywordFilter.trim() || undefined,
        limit: 50,
      });
      if (myIssuesRequestRef.current !== requestSeq) return;
      setMyIssues(data.items ?? []);
      setMyIssuesMe(data.me ?? "");
    } catch (error) {
      if (myIssuesRequestRef.current !== requestSeq) return;
      setMyIssues([]);
      setMyIssuesError(describeError(error));
    } finally {
      if (myIssuesRequestRef.current === requestSeq) {
        setMyIssuesLoading(false);
      }
    }
  }, [effectiveProject, typeFilter, includeDone, includeDevOwner, keywordFilter]);

  useEffect(() => {
    if (!open || sourceType !== "jira") return;
    const delay = keywordFilter.trim() ? 250 : 0;
    const timer = window.setTimeout(() => {
      void loadMyIssues();
    }, delay);
    return () => window.clearTimeout(timer);
  }, [open, sourceType, loadMyIssues, keywordFilter]);

  const handlePreviewJira = async (keyOverride?: string) => {
    const key = (keyOverride ?? jiraKey).trim();
    if (!key) {
      setPreviewError("请输入 Jira 单号，例如 PROJ-1234");
      return;
    }
    setJiraKey(key);
    setPreviewLoading(true);
    setPreviewError(null);
    try {
      const spec = await fetchJiraIssue(key);
      setPreview(spec);
      setTitle(spec.title || "");
      setDescription(spec.description || "");
      setJiraKey(spec.source_key || key);
    } catch (error) {
      setPreview(null);
      setPreviewError(describeError(error));
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleSelectMyIssue = async (issue: MyJiraIssue) => {
    setJiraKey(issue.source_key);
    await handlePreviewJira(issue.source_key);
  };

  const switchRepoMode = (mode: RepoMode) => {
    setRepoMode(mode);
    if (mode === "multi" && repoId) {
      setMultiSelections((prev) => {
        const existing = prev[repoId];
        if (existing?.selected) return prev;
        const repo = repos.find((item) => item.id === repoId);
        return {
          ...prev,
          [repoId]: {
            selected: true,
            baseBranch: existing?.baseBranch ?? repo?.default_base_branch ?? "",
          },
        };
      });
    }
  };

  const toggleMultiRepo = (repo: RepoConfig, selected: boolean) => {
    setMultiSelections((prev) => {
      const existing = prev[repo.id];
      return {
        ...prev,
        [repo.id]: {
          selected,
          baseBranch:
            existing?.baseBranch || repo.default_base_branch || "",
        },
      };
    });
  };

  const updateMultiBaseBranch = (repoIdValue: string, nextBranch: string) => {
    setMultiSelections((prev) => ({
      ...prev,
      [repoIdValue]: {
        selected: prev[repoIdValue]?.selected ?? true,
        baseBranch: nextBranch,
      },
    }));
  };

  const handleSubmit = async () => {
    setSubmitError(null);
    const selectedMultiRepos = repos.filter(
      (repo) => multiSelections[repo.id]?.selected,
    );
    if (repoMode === "single" && !repoId) {
      setSubmitError("请选择目标仓库（如列表为空，请先前往“系统配置 → 仓库配置”注册仓库）");
      return;
    }
    if (repoMode === "multi" && selectedMultiRepos.length === 0) {
      setSubmitError("请至少勾选一个跨仓联动的目标仓库");
      return;
    }
    if (sourceType === "jira" && !jiraKey.trim()) {
      setSubmitError("请输入 Jira 单号");
      return;
    }
    if (sourceType === "manual") {
      if (!title.trim()) {
        setSubmitError("请填写需求标题");
        return;
      }
      if (!description.trim()) {
        setSubmitError("请填写需求描述");
        return;
      }
    }
    for (const stage of AGENT_STAGES) {
      if (!stageAgents[stage]) {
        setSubmitError(`请为「${AGENT_STAGE_LABELS[stage]}」选择可用的 Agent Profile`);
        return;
      }
    }
    let riskValue: number | null = null;
    if (riskThreshold.trim()) {
      const parsed = Number(riskThreshold);
      if (!Number.isInteger(parsed) || parsed < 0 || parsed > 100) {
        setSubmitError("风险分上限必须是 0~100 的整数");
        return;
      }
      riskValue = parsed;
    }
    setSubmitting(true);
    try {
      const commonPayload = {
        source_type: sourceType,
        source_key:
          sourceType === "jira" ? jiraKey.trim() : manualKey.trim() || undefined,
        title: title.trim() || undefined,
        description: description.trim() || undefined,
        execution_mode: executionMode,
        pause_after_decompose: executionMode === "pause_after_decompose",
        auto_merge: autoMerge,
        risk_threshold: riskValue,
      };
      if (repoMode === "multi") {
        const group = await createRunGroup({
          ...commonPayload,
          repos: selectedMultiRepos.map((repo) => ({
            repo_id: repo.id,
            base_branch:
              (multiSelections[repo.id]?.baseBranch ?? "").trim() || undefined,
            stage_agents: stageAgents,
          })),
        });
        const firstRun = group.runs[0];
        if (firstRun) {
          onCreated(firstRun);
        } else {
          onClose();
        }
        return;
      }
      const created = await createRun({
        ...commonPayload,
        repo_id: repoId,
        base_branch: baseBranch.trim() || undefined,
        stage_agents: stageAgents,
      });
      onCreated(created);
    } catch (error) {
      setSubmitError(describeError(error));
    } finally {
      setSubmitting(false);
    }
  };

  if (!open) return null;

  return (
    <div
      className="drawer-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting) {
          onClose();
        }
      }}
    >
      <aside className="drawer" role="dialog" aria-modal="true">
        <div className="drawer-header">
          <div>
            <h2>新建任务</h2>
            <p className="muted small">创建需求研发流水线并立即进入调度队列</p>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            disabled={submitting}
            aria-label="关闭"
          >
            <IconX size={18} />
          </button>
        </div>

        <div className="drawer-body">
          {metaLoading && (
            <div className="inline-loading">
              <IconSpinner size={16} /> 正在加载仓库与 Agent 配置…
            </div>
          )}
          {metaError && (
            <div className="alert alert-error">
              <IconAlert size={16} /> {metaError}
            </div>
          )}

          <div className="segmented">
            <button
              type="button"
              className={sourceType === "jira" ? "active" : ""}
              onClick={() => setSourceType("jira")}
            >
              Jira 单号
            </button>
            <button
              type="button"
              className={sourceType === "manual" ? "active" : ""}
              onClick={() => setSourceType("manual")}
            >
              手动描述
            </button>
          </div>

          {sourceType === "jira" ? (
            <div className="form-section">
              <div className="jira-picker">
                <div className="jira-picker-head">
                  <div>
                    <strong>我的 Jira 任务 / 归属我的故事</strong>
                    <span className="muted small">
                      {myIssuesMe ? `当前用户：${myIssuesMe}` : "只读查询，点击任意条目回填"}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => void loadMyIssues()}
                    disabled={myIssuesLoading}
                  >
                    {myIssuesLoading ? (
                      <IconSpinner size={13} />
                    ) : (
                      <IconRefresh size={13} />
                    )}
                    刷新
                  </button>
                </div>
                <div className="pill-row">
                  {JIRA_TYPE_PILLS.map((pill) => (
                    <button
                      key={pill.label}
                      type="button"
                      className={`pill-btn${typeFilter === pill.value ? " active" : ""}`}
                      onClick={() => setTypeFilter(pill.value)}
                    >
                      {pill.label}
                    </button>
                  ))}
                </div>
                <div className="jira-filter-row">
                  <div className="field field-inline">
                    <label>项目</label>
                    <select
                      value={projectChoice}
                      onChange={(event) => setProjectChoice(event.target.value)}
                    >
                      <option value="">全部项目</option>
                      <option value="__custom__">自定义…</option>
                    </select>
                    {projectChoice === "__custom__" && (
                      <input
                        type="text"
                        className="mono"
                        value={customProject}
                        placeholder="项目 Key，如 PROJ"
                        onChange={(event) => setCustomProject(event.target.value)}
                      />
                    )}
                  </div>
                  <div className="field field-inline">
                    <label>关键词</label>
                    <input
                      type="text"
                      value={keywordFilter}
                      placeholder="单号或标题关键字"
                      onChange={(event) => setKeywordFilter(event.target.value)}
                    />
                  </div>
                </div>
                <div className="checkbox-group jira-picker-checks">
                  <label className="checkbox-inline">
                    <input
                      type="checkbox"
                      checked={includeDevOwner}
                      onChange={(event) => setIncludeDevOwner(event.target.checked)}
                    />
                    含开发负责人归属
                  </label>
                  <label className="checkbox-inline">
                    <input
                      type="checkbox"
                      checked={includeDone}
                      onChange={(event) => setIncludeDone(event.target.checked)}
                    />
                    含已完成
                  </label>
                </div>
                {myIssuesError && (
                  <div className="alert alert-error">
                    <IconAlert size={16} />
                    <span>{myIssuesError}</span>
                    <button
                      type="button"
                      className="btn btn-secondary btn-xs"
                      onClick={() => void loadMyIssues()}
                      disabled={myIssuesLoading}
                    >
                      重试
                    </button>
                  </div>
                )}
                {myIssuesLoading && myIssues.length === 0 ? (
                  <div className="inline-loading">
                    <IconSpinner size={15} /> 正在加载我的 Jira 任务…
                  </div>
                ) : myIssues.length === 0 ? (
                  myIssuesError ? null : (
                    <div className="muted small jira-picker-empty">暂无匹配的 Jira 任务</div>
                  )
                ) : (
                  <div className="jira-picker-list">
                    {myIssues.map((issue) => (
                      <button
                        type="button"
                        key={issue.source_key}
                        className={`jira-issue-row${
                          jiraKey.trim() === issue.source_key ? " selected" : ""
                        }`}
                        onClick={() => void handleSelectMyIssue(issue)}
                      >
                        <div className="jira-issue-main">
                          <span className="jira-issue-key mono">{issue.source_key}</span>
                          <span className="badge badge-compact tone-blue">
                            {issue.issue_type || "未知类型"}
                          </span>
                          <span className="badge badge-compact tone-slate">
                            {issue.status || "未知状态"}
                          </span>
                          {(issue.fix_versions ?? []).length > 0 && (
                            <span className="jira-issue-versions muted small">
                              {(issue.fix_versions ?? []).join(", ")}
                            </span>
                          )}
                        </div>
                        <div className="jira-issue-title">
                          {issue.title || "（无标题）"}
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="field">
                <label>Jira 单号</label>
                <div className="input-row">
                  <input
                    type="text"
                    value={jiraKey}
                    placeholder="如 PROJ-1234"
                    onChange={(event) => setJiraKey(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        void handlePreviewJira();
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="btn btn-secondary"
                    onClick={() => void handlePreviewJira()}
                    disabled={previewLoading}
                  >
                    {previewLoading ? <IconSpinner size={14} /> : <IconSearch size={14} />}
                    拉取预览
                  </button>
                </div>
                <p className="hint">
                  只读调用 Jira 接口回填标题与正文；拉取失败仍可手动填写后提交。
                </p>
              </div>
              {previewError && (
                <div className="alert alert-error">
                  <IconAlert size={16} />
                  <span>{previewError}</span>
                </div>
              )}
              {preview && (
                <div className="preview-card">
                  <div className="preview-card-head">
                    <span className="badge tone-blue">已回填</span>
                    <strong>{preview.title || "（无标题）"}</strong>
                  </div>
                  {preview.description && (
                    <div className="preview-block">
                      <span className="preview-label">需求正文</span>
                      <p className="jira-preview-description">
                        {preview.description.length > 400
                          ? `${preview.description.slice(0, 400)}…`
                          : preview.description}
                      </p>
                    </div>
                  )}
                  {preview.comments.length > 0 && (
                    <div className="preview-block">
                      <span className="preview-label">讨论评论</span>
                      <ul>
                        {preview.comments.slice(0, 4).map((comment, index) => (
                          <li key={index}>{comment}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                  <div className="preview-meta">
                    {Object.entries(preview.metadata ?? {})
                      .filter(([, value]) => value !== null && value !== undefined && value !== "")
                      .map(([key, value]) => (
                        <span className="meta-chip" key={key}>
                          {key}: {formatJsonShort(value)}
                        </span>
                      ))}
                  </div>
                </div>
              )}
              <div className="field">
                <label>标题（可选覆盖）</label>
                <input
                  type="text"
                  value={title}
                  placeholder="留空则使用 Jira 原标题"
                  onChange={(event) => setTitle(event.target.value)}
                />
              </div>
              <div className="field">
                <label>需求正文（可选覆盖）</label>
                <textarea
                  rows={5}
                  value={description}
                  placeholder="留空则使用 Jira 原正文"
                  onChange={(event) => setDescription(event.target.value)}
                />
              </div>
            </div>
          ) : (
            <div className="form-section">
              <div className="field">
                <label>
                  需求标题 <span className="required">*</span>
                </label>
                <input
                  type="text"
                  value={title}
                  maxLength={200}
                  placeholder="例如：订单查询接口新增渠道过滤参数"
                  onChange={(event) => setTitle(event.target.value)}
                />
              </div>
              <div className="field">
                <label>
                  需求描述 <span className="required">*</span>
                </label>
                <textarea
                  rows={6}
                  value={description}
                  placeholder="完整描述需求背景、验收标准与注意事项"
                  onChange={(event) => setDescription(event.target.value)}
                />
              </div>
              <div className="field">
                <label>需求标识（可选）</label>
                <input
                  type="text"
                  value={manualKey}
                  placeholder="用于分支命名，如 REQ-01；留空使用 manual"
                  onChange={(event) => setManualKey(event.target.value)}
                />
              </div>
            </div>
          )}

          <div className="form-section">
            <h4>目标仓库与流水线配置</h4>
            <div className="segmented repo-mode-switch">
              <button
                type="button"
                className={repoMode === "single" ? "active" : ""}
                onClick={() => switchRepoMode("single")}
              >
                单仓库
              </button>
              <button
                type="button"
                className={repoMode === "multi" ? "active" : ""}
                onClick={() => switchRepoMode("multi")}
              >
                多仓库联动（跨仓）
              </button>
            </div>
            {repoMode === "single" ? (
              <div className="field-row">
                <div className="field">
                  <label>
                    目标仓库 <span className="required">*</span>
                  </label>
                  <select value={repoId} onChange={(event) => handleRepoChange(event.target.value)}>
                    {repos.length === 0 && <option value="">暂无已注册仓库</option>}
                    {repos.map((repo) => (
                      <option key={repo.id} value={repo.id}>
                        {repo.name} ({repo.id})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>基准分支</label>
                  <input
                    type="text"
                    value={baseBranch}
                    placeholder={selectedRepo?.default_base_branch ?? "main"}
                    onChange={(event) => setBaseBranch(event.target.value)}
                  />
                </div>
              </div>
            ) : (
              <div className="multi-repo-box">
                <p className="hint">
                  勾选需要联动修改的仓库，并可为每个仓库独立微调基准分支（默认继承该仓库配置）。
                </p>
                {repos.length === 0 && (
                  <div className="muted small">暂无已注册仓库</div>
                )}
                {repos.map((repo) => {
                  const selection = multiSelections[repo.id] ?? {
                    selected: false,
                    baseBranch: repo.default_base_branch,
                  };
                  return (
                    <div
                      key={repo.id}
                      className={`multi-repo-row ${
                        selection.selected ? "selected" : ""
                      }`}
                    >
                      <label className="checkbox-inline">
                        <input
                          type="checkbox"
                          checked={selection.selected}
                          onChange={(event) =>
                            toggleMultiRepo(repo, event.target.checked)
                          }
                        />
                        <strong>{repo.name}</strong>
                        <code>{repo.id}</code>
                      </label>
                      {selection.selected && (
                        <input
                          type="text"
                          className="multi-repo-branch"
                          value={selection.baseBranch}
                          placeholder={`默认 ${repo.default_base_branch}`}
                          aria-label={`${repo.id} 基准分支`}
                          onChange={(event) =>
                            updateMultiBaseBranch(repo.id, event.target.value)
                          }
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            <div className="stage-agent-grid">
              {AGENT_STAGES.map((stage) => (
                <div className="field" key={stage}>
                  <label>{AGENT_STAGE_LABELS[stage]}</label>
                  <select
                    value={stageAgents[stage]}
                    onChange={(event) =>
                      setStageAgents((prev) => ({ ...prev, [stage]: event.target.value }))
                    }
                  >
                    {stageOptions[stage].length === 0 && (
                      <option value="">无可用 Profile</option>
                    )}
                    {stageOptions[stage].map((profile) => (
                      <option key={profile.id} value={profile.id}>
                        {profile.name} ({profile.id})
                      </option>
                    ))}
                  </select>
                </div>
              ))}
            </div>

            <div className="field">
              <label>风险分上限覆盖（可选）</label>
              <input
                type="number"
                min={0}
                max={100}
                value={riskThreshold}
                placeholder={
                  settings
                    ? `默认 ${settings.gate.risk_score_threshold}`
                    : "留空使用全局阈值"
                }
                onChange={(event) => setRiskThreshold(event.target.value)}
              />
            </div>

            <div className="field">
              <label>执行模式</label>
              <div className="execution-mode-grid">
                {EXECUTION_MODES.map((mode) => (
                  <label
                    key={mode}
                    className={`execution-mode-option ${
                      executionMode === mode ? "active" : ""
                    }`}
                  >
                    <input
                      type="radio"
                      name="execution-mode"
                      value={mode}
                      checked={executionMode === mode}
                      onChange={() => setExecutionMode(mode)}
                    />
                    <span>
                      <strong>{EXECUTION_MODE_LABELS[mode]}</strong>
                      <em>{EXECUTION_MODE_HINTS[mode]}</em>
                    </span>
                  </label>
                ))}
              </div>
              <p className="hint">
                默认跟随系统配置（workflow.default_execution_mode），可在此按任务覆盖。
              </p>
            </div>

            <div className="toggle-list">
              <label className="toggle-row">
                <input
                  type="checkbox"
                  checked={autoMerge}
                  onChange={(event) => setAutoMerge(event.target.checked)}
                />
                <span className="toggle-track" />
                <span>
                  <strong>门禁通过后自动本地合并</strong>
                  <em>默认策略关闭，开启后全部门禁通过将直接合并到本地基准分支</em>
                </span>
              </label>
            </div>
          </div>

          {submitError && (
            <div className="alert alert-error">
              <IconAlert size={16} />
              <span>{submitError}</span>
            </div>
          )}
        </div>

        <div className="drawer-footer">
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void handleSubmit()}
            disabled={submitting || metaLoading}
          >
            {submitting ? <IconSpinner size={14} /> : null}
            {repoMode === "multi" ? "创建跨仓任务组" : "创建并启动"}{" "}
            <IconChevronRight size={14} />
          </button>
        </div>
      </aside>
    </div>
  );
}
