"""Git Worktree 隔离、自动提交、Diff / 变更统计、本地安全合并与清理。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SENSITIVE_PATCH_LIMIT = 200000


class GitError(Exception):
    pass


class RepositoryInvalidError(GitError):
    pass


class BranchNotFoundError(GitError):
    pass


class DirtyWorktreeError(GitError):
    def __init__(self, message: str, dirty_files: Optional[List[str]] = None) -> None:
        super().__init__(message)
        self.dirty_files = dirty_files or []


class MergeConflictError(GitError):
    def __init__(self, conflict_files: List[str], message: str = "merge conflict") -> None:
        super().__init__(message)
        self.conflict_files = conflict_files


def _run(
    args: List[str],
    cwd: Path,
    check: bool = True,
    timeout: int = 120,
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("LC_ALL", "C")
    proc = subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    if check and proc.returncode != 0:
        raise GitError(
            f"git 命令失败: {' '.join(args)} (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc


def _git(repo_path: Path, *args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess:
    return _run(["git", "-C", str(repo_path), *args], repo_path, check=check, timeout=timeout)


def _git_with_identity(
    repo_path: Path,
    sub_args: List[str],
    identity: List[str],
    check: bool = False,
) -> subprocess.CompletedProcess:
    return _run(
        ["git", "-C", str(repo_path), *identity, *sub_args],
        repo_path,
        check=check,
    )


def _identity_args(repo_path: Path) -> List[str]:
    email = _git(repo_path, "config", "user.email", check=False).stdout.strip()
    if email:
        return []
    name = _git(repo_path, "config", "user.name", check=False).stdout.strip() or "ai-dev-flow"
    return ["-c", f"user.name={name}", "-c", "user.email=ai-dev-flow@local"]


def validate_git_repo(local_path: str, raise_error: bool = True) -> bool:
    path = Path(local_path).expanduser()
    error = None
    if not path.exists() or not path.is_dir():
        error = f"仓库路径不存在: {local_path}"
    else:
        try:
            proc = _run(["git", "-C", str(path), "rev-parse", "--show-toplevel"], path, check=False)
            if proc.returncode != 0:
                error = f"路径不是 Git 仓库: {local_path}"
            else:
                toplevel = Path(proc.stdout.strip()).resolve()
                if toplevel != path.resolve():
                    error = f"路径不是 Git 仓库根目录: {local_path}"
                else:
                    inside = _run(
                        ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
                        path,
                        check=False,
                    )
                    if inside.returncode != 0 or inside.stdout.strip() != "true":
                        error = f"路径不是有效的 Git 工作区: {local_path}"
        except (OSError, subprocess.SubprocessError) as exc:
            error = f"检测 Git 仓库失败: {exc}"
    if error and raise_error:
        raise RepositoryInvalidError(error)
    return error is None


def branch_exists(repo_path: str, branch: str) -> bool:
    path = Path(repo_path)
    if not branch or branch.startswith("-"):
        return False
    proc = _git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    return proc.returncode == 0


def create_worktree(
    repo_path: str,
    worktree_path: Path,
    base_branch: str,
    branch_name: str,
) -> Path:
    repo = Path(repo_path)
    validate_git_repo(repo_path)
    if not branch_exists(repo_path, base_branch):
        raise BranchNotFoundError(f"分支不存在: {base_branch}")
    worktree_path = Path(worktree_path)
    if worktree_path.exists() and any(worktree_path.iterdir()):
        raise GitError(f"Worktree 目录已存在且非空: {worktree_path}")
    worktree_path.parent.mkdir(parents=True, exist_ok=True)
    if worktree_path.exists():
        worktree_path.rmdir()
    _git(repo, "worktree", "add", "-b", branch_name, str(worktree_path), base_branch)
    _ensure_ai_dev_flow_excluded(worktree_path)
    return worktree_path


def ensure_worktree(
    repo_path: str,
    worktree_path: Path,
    base_branch: str,
    branch_name: str,
) -> Path:
    """幂等创建 Worktree：若目录或分支已存在则复用，避免重试时重复创建失败。"""
    worktree_path = Path(worktree_path)
    if worktree_path.exists() and (worktree_path / ".git").exists():
        _ensure_ai_dev_flow_excluded(worktree_path)
        return worktree_path
    repo = Path(repo_path)
    validate_git_repo(repo_path)
    if branch_exists(repo_path, branch_name):
        worktree_path.parent.mkdir(parents=True, exist_ok=True)
        if worktree_path.exists():
            try:
                worktree_path.rmdir()
            except OSError:
                pass
        _git(repo, "worktree", "add", str(worktree_path), branch_name)
        _ensure_ai_dev_flow_excluded(worktree_path)
        return worktree_path
    return create_worktree(repo_path, worktree_path, base_branch, branch_name)


def _ensure_ai_dev_flow_excluded(worktree_path: Path) -> None:
    proc = _git(worktree_path, "rev-parse", "--git-path", "info/exclude", check=False)
    if proc.returncode != 0:
        return
    exclude_path = Path(proc.stdout.strip())
    if not exclude_path.is_absolute():
        exclude_path = (worktree_path / exclude_path).resolve()
    try:
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
        if ".ai-dev-flow/" not in existing:
            with open(exclude_path, "a", encoding="utf-8") as handle:
                if existing and not existing.endswith("\n"):
                    handle.write("\n")
                handle.write(".ai-dev-flow/\n")
    except OSError:
        pass


def is_worktree_dirty(workdir: Path) -> List[str]:
    proc = _git(workdir, "status", "--porcelain", check=True)
    dirty: List[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip()
        if path.startswith(".ai-dev-flow/"):
            continue
        dirty.append(path)
    return dirty


def ensure_commit(
    workdir: Path,
    message: str,
    base_branch: str,
    run_id: str,
    iteration: int,
) -> Dict[str, Any]:
    """若存在未提交改动则自动提交；Agent 已自行提交时保留其提交记录。"""
    dirty = is_worktree_dirty(workdir)
    committed = False
    commit_hash: Optional[str] = None
    if dirty:
        _git(workdir, "add", "-A", "--", ".")
        staged = _git(workdir, "diff", "--cached", "--quiet", check=False)
        if staged.returncode != 0:
            full_message = f"{message}\n\nRun-ID: {run_id}\nIteration: {iteration}"
            identity = _identity_args(workdir)
            proc = _git_with_identity(
                workdir,
                ["commit", "-m", full_message],
                identity,
                check=False,
            )
            if proc.returncode != 0:
                raise GitError(f"自动提交失败: {proc.stderr.strip() or proc.stdout.strip()}")
            committed = True
            commit_hash = _git(workdir, "rev-parse", "HEAD").stdout.strip()
    commits = collect_commits(workdir, base_branch)
    if commit_hash is None and commits:
        commit_hash = commits[-1]["hash"]
    return {"committed": committed, "commit_hash": commit_hash, "commits": commits}


def _merge_base(workdir: Path, base_branch: str) -> str:
    proc = _git(workdir, "merge-base", base_branch, "HEAD", check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise GitError(f"无法计算 merge-base（基准分支 {base_branch}）: {proc.stderr.strip()}")
    return proc.stdout.strip()


def collect_commits(workdir: Path, base_branch: str) -> List[Dict[str, Any]]:
    merge_base = _merge_base(workdir, base_branch)
    proc = _git(
        workdir,
        "log",
        "--format=%H%x1f%s%x1f%an%x1f%aI",
        f"{merge_base}..HEAD",
        check=False,
    )
    commits: List[Dict[str, Any]] = []
    if proc.returncode != 0:
        return commits
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f")
        while len(parts) < 4:
            parts.append("")
        commits.append(
            {
                "hash": parts[0],
                "message": parts[1],
                "author": parts[2],
                "committed_at": parts[3],
            }
        )
    commits.reverse()  # 时间正序
    return commits


def _status_map(workdir: Path, merge_base: str) -> Dict[str, str]:
    statuses: Dict[str, str] = {}
    proc = _git(
        workdir,
        "diff",
        "--name-status",
        f"{merge_base}..HEAD",
        check=False,
    )
    if proc.returncode != 0:
        return statuses
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        code = parts[0].strip()
        name = parts[-1].strip()
        letter = code[0] if code else "M"
        mapping = {
            "A": "added",
            "M": "modified",
            "D": "deleted",
            "R": "renamed",
            "C": "copied",
            "T": "modified",
        }
        statuses[name] = mapping.get(letter, "modified")
    return statuses


def collect_diff(
    workdir: Path,
    base_branch: str,
    feature_branch: Optional[str],
    sensitive_paths: Optional[List[str]],
) -> Dict[str, Any]:
    merge_base = _merge_base(workdir, base_branch)
    statuses = _status_map(workdir, merge_base)

    numstat_proc = _git(workdir, "diff", "--numstat", f"{merge_base}..HEAD", check=False)
    file_stats: List[Tuple[str, int, int]] = []
    seen = set()
    if numstat_proc.returncode == 0:
        for line in numstat_proc.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            ins_raw, del_raw = parts[0], parts[1]
            path = "\t".join(parts[2:])
            if path.startswith('"') and path.endswith('"'):
                path = path[1:-1]
            insertions = int(ins_raw) if ins_raw.isdigit() else 0
            deletions = int(del_raw) if del_raw.isdigit() else 0
            file_stats.append((path, insertions, deletions))
            seen.add(path)
    for path in statuses:
        if path not in seen:
            file_stats.append((path, 0, 0))

    compiled: List[re.Pattern] = []
    for pattern in sensitive_paths or []:
        try:
            compiled.append(re.compile(pattern, re.IGNORECASE))
        except re.error:
            continue

    files: List[Dict[str, Any]] = []
    for path, insertions, deletions in file_stats:
        is_sensitive = any(regex.search(path) for regex in compiled)
        patch_proc = _git(workdir, "diff", f"{merge_base}..HEAD", "--", path, check=False)
        patch = patch_proc.stdout if patch_proc.returncode == 0 else ""
        if len(patch) > SENSITIVE_PATCH_LIMIT:
            patch = patch[:SENSITIVE_PATCH_LIMIT] + "\n... (patch truncated)"
        files.append(
            {
                "path": path,
                "status": statuses.get(path, "modified"),
                "insertions": insertions,
                "deletions": deletions,
                "is_sensitive": is_sensitive,
                "patch": patch,
            }
        )

    insertions_total = sum(item[1] for item in file_stats)
    deletions_total = sum(item[2] for item in file_stats)
    sensitive_hits = [item["path"] for item in files if item["is_sensitive"]]
    return {
        "base_branch": base_branch,
        "feature_branch": feature_branch,
        "merge_base": merge_base,
        "commits": collect_commits(workdir, base_branch),
        "summary": {
            "files_changed": len(files),
            "insertions": insertions_total,
            "deletions": deletions_total,
            "changed_lines": insertions_total + deletions_total,
            "sensitive_hits": sensitive_hits,
        },
        "files": files,
    }


def _collect_conflict_files(repo: Path, stderr_text: str = "") -> List[str]:
    conflicts: List[str] = []
    proc = _git(repo, "diff", "--name-only", "--diff-filter=U", check=False)
    for line in proc.stdout.splitlines():
        if line.strip() and line.strip() not in conflicts:
            conflicts.append(line.strip())
    unmerged = _git(repo, "ls-files", "--unmerged", check=False)
    for line in unmerged.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            path = parts[-1].strip()
            if path and path not in conflicts:
                conflicts.append(path)
    for match in re.finditer(r"Merge conflict in (.+)", stderr_text or ""):
        path = match.group(1).strip()
        if path and path not in conflicts:
            conflicts.append(path)
    return conflicts


def _abort_merge(repo: Path, pre_head: str) -> None:
    _git(repo, "merge", "--abort", check=False)
    head = _git(repo, "rev-parse", "HEAD", check=False).stdout.strip()
    if head != pre_head:
        _git(repo, "reset", "--hard", pre_head, check=False)
    # 清理可能遗留的 MERGE_MSG / MERGE_HEAD
    for name in ("MERGE_HEAD", "MERGE_MSG", "SQUASH_MSG"):
        git_path = _git(repo, "rev-parse", "--git-path", name, check=False)
        path_str = git_path.stdout.strip()
        if git_path.returncode == 0 and path_str:
            candidate = Path(path_str)
            if not candidate.is_absolute():
                candidate = (repo / candidate).resolve()
            try:
                if candidate.exists():
                    candidate.unlink()
            except OSError:
                pass


def merge_to_base(
    repo_path: str,
    base_branch: str,
    feature_branch: str,
    strategy: str,
    commit_message: str,
) -> Dict[str, Any]:
    repo = Path(repo_path)
    validate_git_repo(repo_path)
    if strategy not in ("no_ff", "squash"):
        raise GitError(f"不支持的合并策略: {strategy}")
    dirty = is_worktree_dirty(repo)
    if dirty:
        raise DirtyWorktreeError("目标仓库工作区存在未提交改动，无法合并", dirty)
    current_proc = _git(repo, "symbolic-ref", "--short", "HEAD", check=False)
    current_branch = current_proc.stdout.strip() if current_proc.returncode == 0 else ""
    if current_branch != base_branch:
        _git(repo, "checkout", base_branch)
    pre_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    identity = _identity_args(repo)

    if strategy == "no_ff":
        proc = _git(repo, "merge", "--no-ff", "--no-edit", feature_branch, check=False)
        if proc.returncode != 0:
            conflicts = _collect_conflict_files(repo, proc.stderr + "\n" + proc.stdout)
            _abort_merge(repo, pre_head)
            if conflicts:
                raise MergeConflictError(conflicts, "本地合并发生冲突")
            raise GitError(f"本地合并失败: {proc.stderr.strip() or proc.stdout.strip()}")
        merge_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
        return {
            "strategy": "no_ff",
            "base_branch": base_branch,
            "commit_hash": merge_commit,
            "base_head_before": pre_head,
        }

    proc = _git(repo, "merge", "--squash", feature_branch, check=False)
    if proc.returncode != 0:
        conflicts = _collect_conflict_files(repo, proc.stderr + "\n" + proc.stdout)
        _git(repo, "reset", "--hard", pre_head, check=False)
        _abort_merge(repo, pre_head)
        if conflicts:
            raise MergeConflictError(conflicts, "本地合并发生冲突（squash）")
        raise GitError(f"本地 squash 合并失败: {proc.stderr.strip() or proc.stdout.strip()}")
    staged = _git(repo, "diff", "--cached", "--quiet", check=False)
    if staged.returncode == 0:
        _abort_merge(repo, pre_head)
        raise GitError("没有可合并的变更")
    commit_proc = _git_with_identity(
        repo,
        ["commit", "-m", commit_message],
        identity,
        check=False,
    )
    if commit_proc.returncode != 0:
        _git(repo, "reset", "--hard", pre_head, check=False)
        _abort_merge(repo, pre_head)
        raise GitError(f"squash 提交失败: {commit_proc.stderr.strip() or commit_proc.stdout.strip()}")
    merge_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return {
        "strategy": "squash",
        "base_branch": base_branch,
        "commit_hash": merge_commit,
        "base_head_before": pre_head,
    }


def cleanup_worktree(repo_path: Optional[str], worktree_path: Optional[str]) -> bool:
    if not worktree_path:
        return True
    path = Path(worktree_path)
    repo_exists = bool(repo_path) and Path(str(repo_path)).exists() and validate_git_repo(str(repo_path), raise_error=False)
    if path.exists():
        if repo_exists:
            _git(Path(str(repo_path)), "worktree", "remove", "--force", str(path), check=False)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    if repo_exists:
        _git(Path(str(repo_path)), "worktree", "prune", check=False)
    return not path.exists()


def delete_branch(repo_path: str, branch_name: str) -> None:
    if not branch_name:
        return
    _git(Path(repo_path), "branch", "-D", branch_name, check=False)
