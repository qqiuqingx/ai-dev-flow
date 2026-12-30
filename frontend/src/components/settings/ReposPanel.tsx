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
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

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
    const payload = {
      id: trimmedId,
      name: name.trim(),
      local_path: localPath.trim(),
      default_base_branch: baseBranch.trim(),
      verify_commands: splitLines(verifyCommandsText),
      sensitive_paths: splitLines(sensitivePathsText),
      env,
      timeout_sec: timeout,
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
        <label>仓库级环境变量</label>
        <EnvEditor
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
