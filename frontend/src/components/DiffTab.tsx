import { useEffect, useState } from "react";
import {
  ApiError,
  describeError,
  getDiff,
  getVerifyArtifact,
} from "../api/client";
import type { DiffFile, DiffResponse, RunDetail, VerifyResult } from "../api/types";
import {
  formatDateTime,
  formatDuration,
  shortHash,
} from "../utils/format";
import {
  IconAlert,
  IconCheck,
  IconFile,
  IconSpinner,
  IconTerminal,
  IconX,
} from "./Icons";

interface DiffTabProps {
  run: RunDetail;
  iteration: number;
}

const FILE_STATUS_LABELS: Record<string, string> = {
  added: "新增",
  modified: "修改",
  deleted: "删除",
  renamed: "重命名",
  copied: "复制",
};

function exitBadge(code: number | null | undefined) {
  if (code === 0) {
    return (
      <span className="exit-badge ok">
        <IconCheck size={13} /> 退出码 0 · 通过
      </span>
    );
  }
  if (code === null || code === undefined) {
    return <span className="exit-badge neutral">未执行</span>;
  }
  return (
    <span className="exit-badge fail">
      <IconX size={13} /> 退出码 {code} · 失败
    </span>
  );
}

function DiffPatch({ patch }: { patch: string }) {
  const lines = patch ? patch.split("\n") : [];
  if (lines.length === 0) {
    return <div className="muted small patch-empty">（无文本 Patch，可能为二进制或空改动）</div>;
  }
  return (
    <div className="diff-viewer">
      {lines.map((line, index) => {
        let cls = "diff-line";
        if (line.startsWith("@@")) cls += " diff-hunk";
        else if (
          line.startsWith("diff --git") ||
          line.startsWith("index ") ||
          line.startsWith("+++") ||
          line.startsWith("---")
        ) {
          cls += " diff-meta";
        } else if (line.startsWith("+")) {
          cls += " diff-add";
        } else if (line.startsWith("-")) {
          cls += " diff-del";
        }
        const marker = line.startsWith("+")
          ? "+"
          : line.startsWith("-")
            ? "-"
            : line.startsWith("@@")
              ? "@"
              : " ";
        return (
          <div key={index} className={cls}>
            <span className="diff-gutter">{marker}</span>
            <span className="diff-text">{line || " "}</span>
          </div>
        );
      })}
    </div>
  );
}

export function DiffTab({ run, iteration }: DiffTabProps) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [verify, setVerify] = useState<VerifyResult | null>(null);
  const [diff, setDiff] = useState<DiffResponse | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      setLoading(true);
      setError(null);
      try {
        const [verifyResult, diffResult] = await Promise.allSettled([
          getVerifyArtifact(run.id, iteration),
          getDiff(run.id, iteration),
        ]);
        if (cancelled) return;
        if (verifyResult.status === "fulfilled") {
          setVerify(verifyResult.value.content);
        } else if (
          verifyResult.reason instanceof ApiError &&
          verifyResult.reason.status === 404
        ) {
          setVerify(null);
        } else {
          throw verifyResult.reason;
        }
        if (diffResult.status === "fulfilled") {
          setDiff(diffResult.value);
        } else if (
          diffResult.reason instanceof ApiError &&
          diffResult.reason.status === 404
        ) {
          setDiff(null);
        } else {
          throw diffResult.reason;
        }
        setSelectedFile(null);
      } catch (err) {
        if (!cancelled) setError(describeError(err));
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [run.id, iteration, run.updated_at]);

  if (loading && !verify && !diff) {
    return (
      <div className="card">
        <div className="card-body inline-loading">
          <IconSpinner size={16} /> 正在加载验证结果与 Diff…
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="alert alert-error">
        <IconAlert size={16} /> {error}
      </div>
    );
  }

  if (!verify && !diff) {
    return (
      <div className="card">
        <div className="card-body empty-state compact">
          <IconFile size={26} />
          <strong>该轮次尚未生成验证与 Diff 结果</strong>
          <span className="muted small">编码实现与构建验证完成后可在此查看变更内容</span>
        </div>
      </div>
    );
  }

  const files = diff?.files ?? [];
  const visibleFiles = selectedFile
    ? files.filter((item) => item.path === selectedFile)
    : files;

  return (
    <div className="tab-content diff-tab">
      <div className="two-col-grid">
        <div className="card">
          <div className="card-header">
            <h3>
              <IconTerminal size={16} /> 构建与测试验证
            </h3>
            {verify && exitBadge(verify.exit_code)}
          </div>
          <div className="card-body">
            {!verify ? (
              <p className="muted">该轮次暂无验证结果。</p>
            ) : (
              <>
                <div className="verify-summary-row">
                  <div>
                    <span className="muted small">总耗时</span>
                    <strong>{formatDuration(verify.duration_ms)}</strong>
                  </div>
                  <div>
                    <span className="muted small">命令数</span>
                    <strong>{verify.commands.length}</strong>
                  </div>
                  {verify.timed_out && (
                    <span className="badge tone-red badge-compact">执行超时</span>
                  )}
                  {verify.cancelled && (
                    <span className="badge tone-gray badge-compact">已取消</span>
                  )}
                </div>
                {verify.commands.length === 0 ? (
                  <p className="muted small">仓库未配置验证命令，已跳过验证。</p>
                ) : (
                  <div className="verify-command-list">
                    {verify.commands.map((item, index) => (
                      <div className="verify-command" key={index}>
                        <div className="verify-command-head">
                          <code className="command-text">{item.command}</code>
                          {exitBadge(item.exit_code)}
                        </div>
                        <span className="muted small">
                          耗时 {formatDuration(item.duration_ms)}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
                {verify.diff_summary && (
                  <div className="mini-stats">
                    <span>
                      变更文件 <strong>{String(verify.diff_summary.files_changed ?? "—")}</strong>
                    </span>
                    <span>
                      变更行数 <strong>{String(verify.diff_summary.changed_lines ?? "—")}</strong>
                    </span>
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3>提交记录</h3>
            <span className="badge tone-slate badge-compact">
              {diff?.commits.length ?? 0} 个提交
            </span>
          </div>
          <div className="card-body">
            {!diff ? (
              <p className="muted">暂无 Diff 数据。</p>
            ) : diff.commits.length === 0 ? (
              <p className="muted small">当前分支相对基准分支没有新增提交。</p>
            ) : (
              <div className="commit-list">
                {diff.commits.map((commit) => (
                  <div className="commit-item" key={commit.hash}>
                    <code className="commit-hash" title={commit.hash}>
                      {shortHash(commit.hash)}
                    </code>
                    <div className="commit-body">
                      <strong>{commit.message}</strong>
                      <span className="muted small">
                        {commit.author} · {formatDateTime(commit.committed_at)}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            )}
            {diff && (
              <div className="diff-stat-row">
                <div className="diff-stat">
                  <span className="muted small">文件变更</span>
                  <strong>{diff.summary.files_changed}</strong>
                </div>
                <div className="diff-stat add">
                  <span className="muted small">新增行</span>
                  <strong>+{diff.summary.insertions}</strong>
                </div>
                <div className="diff-stat del">
                  <span className="muted small">删除行</span>
                  <strong>-{diff.summary.deletions}</strong>
                </div>
                <div className="diff-stat sensitive">
                  <span className="muted small">敏感命中</span>
                  <strong>{diff.summary.sensitive_hits.length}</strong>
                </div>
              </div>
            )}
            {diff && diff.summary.sensitive_hits.length > 0 && (
              <div className="alert alert-warning" style={{ marginTop: 12 }}>
                <IconAlert size={15} />
                <span>
                  命中敏感路径：{diff.summary.sensitive_hits.join("、")}
                </span>
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="card diff-card">
        <div className="card-header">
          <h3>代码 Diff &amp; 文件变更</h3>
          {diff && (
            <span className="mono small muted">
              {diff.base_branch} ← {diff.feature_branch ?? "—"}
            </span>
          )}
        </div>
        {!diff ? (
          <div className="card-body">
            <p className="muted">该轮次暂无 Diff 数据。</p>
          </div>
        ) : files.length === 0 ? (
          <div className="card-body">
            <p className="muted">无文件改动。</p>
          </div>
        ) : (
          <div className="diff-layout">
            <aside className="file-list">
              <button
                type="button"
                className={`file-item ${selectedFile === null ? "active" : ""}`}
                onClick={() => setSelectedFile(null)}
              >
                <span className="file-path">
                  <IconFile size={13} /> 全部文件
                </span>
                <span className="file-count">{files.length}</span>
              </button>
              {files.map((file) => (
                <button
                  type="button"
                  key={file.path}
                  className={`file-item ${
                    selectedFile === file.path ? "active" : ""
                  } ${file.is_sensitive ? "is-sensitive" : ""}`}
                  onClick={() => setSelectedFile(file.path)}
                  title={file.path}
                >
                  <span className="file-path">
                    {file.is_sensitive && <IconAlert size={12} className="sensitive-icon" />}
                    {file.path}
                  </span>
                  <span className="file-meta">
                    <span className="status-chip">{FILE_STATUS_LABELS[file.status] ?? file.status}</span>
                    <span className="additions">+{file.insertions}</span>
                    <span className="deletions">-{file.deletions}</span>
                  </span>
                </button>
              ))}
            </aside>
            <div className="diff-panels">
              {visibleFiles.map((file: DiffFile) => (
                <div className="diff-file-block" key={file.path}>
                  <div className="diff-file-head">
                    <div className="diff-file-title">
                      <code>{file.path}</code>
                      {file.is_sensitive && (
                        <span className="badge tone-red badge-compact">
                          <IconAlert size={11} /> 敏感路径
                        </span>
                      )}
                    </div>
                    <span className="file-meta">
                      <span className="status-chip">
                        {FILE_STATUS_LABELS[file.status] ?? file.status}
                      </span>
                      <span className="additions">+{file.insertions}</span>
                      <span className="deletions">-{file.deletions}</span>
                    </span>
                  </div>
                  <DiffPatch patch={file.patch} />
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
