import { useCallback, useEffect, useState } from "react";
import {
  createRepo,
  deleteRepo,
  describeError,
  listRepos,
  updateRepo,
} from "../../api/client";
import type { RepoConfig } from "../../api/types";
import { EnvEditor } from "../EnvEditor";
import {
  IconAlert,
  IconCheck,
  IconEdit,
  IconPlus,
  IconRefresh,
  IconSpinner,
  IconTrash,
} from "../Icons";
import { Modal } from "../Modal";

function splitLines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

interface VerifyTemplate {
  id: string;
  label: string;
  commands: string[];
  env: Record<string, string>;
  timeout_sec: number;
}

const VERIFY_COMMAND_TEMPLATES: VerifyTemplate[] = [
  {
    id: "jdk8-maven-test-compile",
    label: "JDK8 + Maven 3.6 test-compile",
    commands: ["mvn test-compile"],
    env: {
      JAVA_HOME: "/Library/Java/JavaVirtualMachines/jdk1.8.0.jdk/Contents/Home",
    },
    timeout_sec: 600,
  },
  {
    id: "maven-test",
    label: "Maven test",
    commands: ["mvn test"],
    env: {},
    timeout_sec: 900,
  },
  {
    id: "node-vite-build",
    label: "Node / Vite build",
    commands: ["npm run build"],
    env: {},
    timeout_sec: 600,
  },
  {
    id: "python-pytest",
    label: "Python pytest",
    commands: [".venv/bin/pytest"],
    env: {},
    timeout_sec: 600,
  },
  {
    id: "go-test",
    label: "Go test",
    commands: ["go test ./..."],
    env: {},
    timeout_sec: 900,
  },
];

const COMMON_REVIEW_CHECKS = [
  "多库数据源路由核对",
  "DDL 变更核对",
  "异步任务 ThreadLocal/MDC 日志上下文核对",
];

function RepoFormModal({
  repo,
  onClose,
  onSaved,
}: {
  repo: RepoConfig | null;
  onClose: () => void;
  onSaved: () => Promise<void> | void;
}) {
  const isEdit = repo !== null;
  const [id, setId] = useState(repo?.id ?? "");
  const [name, setName] = useState(repo?.name ?? "");
  const [localPath, setLocalPath] = useState(repo?.local_path ?? "");
  const [baseBranch, setBaseBranch] = useState(repo?.default_base_branch ?? "main");
  const [verifyCommandsText, setVerifyCommandsText] = useState(
    (repo?.verify_commands ?? []).join("\n"),
  );
  const [sensitivePathsText, setSensitivePathsText] = useState(
    (repo?.sensitive_paths ?? []).join("\n"),
  );
  const [env, setEnv] = useState<Record<string, string>>(repo?.env ?? {});
  const [timeoutSec, setTimeoutSec] = useState(String(repo?.timeout_sec ?? 600));
  const [repoGuidelines, setRepoGuidelines] = useState(repo?.repo_guidelines ?? "");
  const [reviewChecklistText, setReviewChecklistText] = useState(
    (repo?.review_checklist ?? []).join("\n"),
  );
  const [selectedTemplate, setSelectedTemplate] = useState("");
  const [envEditorKey, setEnvEditorKey] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const applyTemplate = (append: boolean) => {
    const template = VERIFY_COMMAND_TEMPLATES.find(
      (item) => item.id === selectedTemplate,
    );
    if (!template) return;
    if (append) {
      const current = splitLines(verifyCommandsText);
      const merged = [...current];
      for (const command of template.commands) {
        if (!merged.includes(command)) merged.push(command);
      }
      setVerifyCommandsText(merged.join("\n"));
    } else {
      setVerifyCommandsText(template.commands.join("\n"));
    }
    if (Object.keys(template.env).length > 0) {
      setEnv((prev) => ({ ...prev, ...template.env }));
      setEnvEditorKey((value) => value + 1);
    }
    setTimeoutSec(String(template.timeout_sec));
  };

  const addChecklistItem = (item: string) => {
    const current = splitLines(reviewChecklistText);
    if (current.includes(item)) return;
    setReviewChecklistText([...current, item].join("\n"));
  };

  const handleSubmit = async () => {
    setError(null);
    const trimmedId = id.trim();
    if (!/^[a-z0-9][a-z0-9_-]{1,63}$/.test(trimmedId)) {
      setError("ID 必须匹配 ^[a-z0-9][a-z0-9_-]{1,63}$（小写字母、数字、_、-）");
      return;
    }
    if (!name.trim()) {
      setError("请填写仓库名称");
      return;
    }
    if (!localPath.trim()) {
      setError("请填写本地 Git 仓库根目录路径");
      return;
    }
    if (!baseBranch.trim()) {
      setError("请填写默认基准分支");
      return;
    }
    const timeout = Number(timeoutSec);
    if (!Number.isInteger(timeout) || timeout < 1 || timeout > 86400) {
      setError("验证超时必须是 1~86400 的整数（秒）");
      return;
    }
    if (repoGuidelines.length > 20000) {
      setError("仓库规范长度不能超过 20000 字符");
      return;
    }
    const reviewChecklist = splitLines(reviewChecklistText);
    if (reviewChecklist.length > 50) {
      setError("自定义审查 Checklist 最多允许 50 条");
      return;
    }
    const payload = {
      id: trimmedId,
      name: name.trim(),
      local_path: localPath.trim(),
      default_base_branch: baseBranch.trim(),
      verify_commands: splitLines(verifyCommandsText),
      sensitive_paths: splitLines(sensitivePathsText),
      env,
      timeout_sec: timeout,
      repo_guidelines: repoGuidelines,
      review_checklist: reviewChecklist,
    };
    setSubmitting(true);
    try {
      if (isEdit && repo) {
        await updateRepo(repo.id, payload);
      } else {
        await createRepo(payload);
      }
      await onSaved();
      onClose();
    } catch (err) {
      setError(describeError(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      title={isEdit ? `编辑仓库配置 · ${repo?.id}` : "注册新仓库"}
      onClose={onClose}
      busy={submitting}
      width={660}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void handleSubmit()}
            disabled={submitting}
          >
            {submitting ? <IconSpinner size={14} /> : <IconCheck size={14} />}
            {isEdit ? "保存修改" : "注册仓库"}
          </button>
        </>
      }
    >
      <div className="field-row">
        <div className="field">
          <label>
            仓库 ID <span className="required">*</span>
          </label>
          <input
            type="text"
            value={id}
            disabled={isEdit}
            placeholder="如 demo-service"
            onChange={(event) => setId(event.target.value)}
          />
        </div>
        <div className="field">
          <label>
            名称 <span className="required">*</span>
          </label>
          <input
            type="text"
            value={name}
            placeholder="显示名称"
            onChange={(event) => setName(event.target.value)}
          />
        </div>
      </div>

      <div className="field">
        <label>
          本地仓库根目录 <span className="required">*</span>
        </label>
        <input
          type="text"
          className="mono"
          value={localPath}
          placeholder="/path/to/workspace/demo-service"
          onChange={(event) => setLocalPath(event.target.value)}
        />
        <p className="hint">必须是存在的 Git 仓库根目录，否则保存时返回 412 PRECONDITION_FAILED。</p>
      </div>

      <div className="field-row">
        <div className="field">
          <label>
            默认基准分支 <span className="required">*</span>
          </label>
          <input
            type="text"
            value={baseBranch}
            placeholder="main / dev"
            onChange={(event) => setBaseBranch(event.target.value)}
          />
        </div>
        <div className="field">
          <label>验证命令超时（秒）</label>
          <input
            type="number"
            min={1}
            max={86400}
            value={timeoutSec}
            onChange={(event) => setTimeoutSec(event.target.value)}
          />
        </div>
      </div>

      <div className="field">
        <label>验证命令模板库</label>
        <div className="template-picker-row">
          <select
            value={selectedTemplate}
            onChange={(event) => setSelectedTemplate(event.target.value)}
          >
            <option value="">选择常用验证命令模板…</option>
            {VERIFY_COMMAND_TEMPLATES.map((template) => (
              <option key={template.id} value={template.id}>
                {template.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => applyTemplate(false)}
            disabled={!selectedTemplate}
          >
            覆盖填充
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => applyTemplate(true)}
            disabled={!selectedTemplate}
          >
            追加填充
          </button>
        </div>
        <p className="hint">
          一键填充对应 verify_commands，并同步建议的环境变量（如 JAVA_HOME）与验证超时时间。
        </p>
      </div>

      <div className="field-row">
        <div className="field">
          <label>验证命令（每行一条，shell 执行）</label>
          <textarea
            rows={4}
            className="mono"
            value={verifyCommandsText}
            placeholder={"mvn test-compile\nnpm run build"}
            onChange={(event) => setVerifyCommandsText(event.target.value)}
          />
        </div>
        <div className="field">
          <label>敏感路径正则（每行一条）</label>
          <textarea
            rows={4}
            className="mono"
            value={sensitivePathsText}
            placeholder={"(?i).*datasource.*\n(?i).*\\.sql$\npom\\.xml$"}
            onChange={(event) => setSensitivePathsText(event.target.value)}
          />
        </div>
      </div>

      <div className="field">
        <label>仓库规范（repo_guidelines）</label>
        <textarea
          rows={4}
          value={repoGuidelines}
          placeholder={"如：遵循 AGENTS.md；多库查询必须显式路由数据源；异步任务需传递 MDC 日志上下文"}
          onChange={(event) => setRepoGuidelines(event.target.value)}
        />
        <p className="hint">将注入该仓库的拆解、实现与审查 Prompt，作为团队规范约束。</p>
      </div>

      <div className="field">
        <label>自定义审查 Checklist（每行一条）</label>
        <div className="checklist-quick-row">
          {COMMON_REVIEW_CHECKS.map((item) => (
            <button
              key={item}
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={() => addChecklistItem(item)}
            >
              + {item}
            </button>
          ))}
        </div>
        <textarea
          rows={4}
          value={reviewChecklistText}
          placeholder={"多库数据源路由核对\nDDL 变更核对\n异步任务 ThreadLocal/MDC 日志上下文核对"}
          onChange={(event) => setReviewChecklistText(event.target.value)}
        />
        <p className="hint">审查阶段将逐项核对并在审查报告 checklist_results 中输出结论。</p>
      </div>

      <div className="field">
        <label>仓库级环境变量</label>
        <EnvEditor
          key={`${isEdit ? repo?.id ?? "edit" : "new"}-${envEditorKey}`}
          initialValue={env}
          onChange={setEnv}
          keyPlaceholder="如 JAVA_HOME"
          valuePlaceholder="环境变量值"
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

export function ReposPanel() {
  const [repos, setRepos] = useState<RepoConfig[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [modal, setModal] = useState<{ repo: RepoConfig | null } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const items = await listRepos();
      setRepos(items);
      setError(null);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleDelete = async (repo: RepoConfig) => {
    if (!window.confirm(`确认删除仓库配置「${repo.name} (${repo.id})」？`)) return;
    setError(null);
    setNotice(null);
    try {
      await deleteRepo(repo.id);
      setNotice(`已删除仓库 ${repo.id}`);
      await load();
    } catch (err) {
      setError(describeError(err));
    }
  };

  return (
    <div className="settings-panel">
      <div className="panel-toolbar">
        <div className="muted small">
          共 {repos.length} 个已注册仓库 · Worktree 基于基准分支隔离创建，合并时校验工作区与冲突
        </div>
        <div className="panel-toolbar-actions">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void load()}
            disabled={loading}
          >
            {loading ? <IconSpinner size={13} /> : <IconRefresh size={13} />} 刷新
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => setModal({ repo: null })}
          >
            <IconPlus size={13} /> 注册仓库
          </button>
        </div>
      </div>

      {error && (
        <div className="alert alert-error">
          <IconAlert size={15} /> {error}
        </div>
      )}
      {notice && (
        <div className="alert alert-success">
          <IconCheck size={15} /> {notice}
        </div>
      )}

      {loading && repos.length === 0 && (
        <div className="card">
          <div className="card-body inline-loading">
            <IconSpinner size={16} /> 正在加载仓库配置…
          </div>
        </div>
      )}

      {!loading && repos.length === 0 && (
        <div className="card">
          <div className="card-body empty-state compact">
            <strong>尚未注册任何仓库</strong>
            <span className="muted small">点击右上角「注册仓库」配置目标 Git 仓库、验证命令与敏感路径规则</span>
          </div>
        </div>
      )}

      <div className="config-list">
        {repos.map((repo) => (
          <div className="config-card" key={repo.id}>
            <div className="config-card-head">
              <div className="config-card-title">
                <strong>{repo.name}</strong>
                <code>{repo.id}</code>
                <span className="badge tone-slate badge-compact">
                  默认分支 {repo.default_base_branch}
                </span>
                <span className="badge tone-slate badge-compact">
                  超时 {repo.timeout_sec ?? 600}s
                </span>
              </div>
              <div className="config-card-actions">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => setModal({ repo })}
                >
                  <IconEdit size={13} /> 编辑
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm danger-text"
                  onClick={() => void handleDelete(repo)}
                >
                  <IconTrash size={13} /> 删除
                </button>
              </div>
            </div>
            <div className="config-card-body">
              <div className="config-summary mono small">
                <span>local_path: {repo.local_path}</span>
                <span>
                  verify_commands:{" "}
                  {repo.verify_commands.length > 0
                    ? `${repo.verify_commands.length} 条`
                    : "未配置"}
                </span>
                <span>
                  sensitive_paths: {repo.sensitive_paths.length} 条 · env:{" "}
                  {Object.keys(repo.env ?? {}).length} 项
                </span>
              </div>
              {repo.verify_commands.length > 0 && (
                <div className="chip-row">
                  <span className="muted small">验证命令</span>
                  {repo.verify_commands.map((command, index) => (
                    <code className="code-chip" key={index}>
                      {command}
                    </code>
                  ))}
                </div>
              )}
              {repo.sensitive_paths.length > 0 && (
                <div className="chip-row">
                  <span className="muted small">敏感路径</span>
                  {repo.sensitive_paths.map((pattern, index) => (
                    <code className="code-chip sensitive" key={index}>
                      {pattern}
                    </code>
                  ))}
                </div>
              )}
              {repo.repo_guidelines && (
                <div className="chip-row">
                  <span className="muted small">仓库规范</span>
                  <span className="small muted">
                    {repo.repo_guidelines.length > 120
                      ? `${repo.repo_guidelines.slice(0, 120)}…`
                      : repo.repo_guidelines}
                  </span>
                </div>
              )}
              {(repo.review_checklist ?? []).length > 0 && (
                <div className="chip-row">
                  <span className="muted small">审查 Checklist</span>
                  {(repo.review_checklist ?? []).map((item, index) => (
                    <code className="code-chip" key={index}>
                      {item}
                    </code>
                  ))}
                </div>
              )}
            </div>
          </div>
        ))}
      </div>

      {modal && (
        <RepoFormModal
          key={modal.repo?.id ?? "new"}
          repo={modal.repo}
          onClose={() => setModal(null)}
          onSaved={async () => {
            setNotice(modal.repo ? "仓库配置已更新" : "仓库已注册");
            await load();
          }}
        />
      )}
    </div>
  );
}
