"""Git Worktree 隔离、自动提交、Diff / 变更统计、本地安全合并与清理。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SENSITIVE_PATCH_LIMIT = 200000

# 仓库级合并锁：同一仓库（规范化绝对路径）的并发自动/人工合并严格串行
_REPO_LOCKS_GUARD = threading.Lock()
_REPO_MERGE_LOCKS: Dict[str, threading.Lock] = {}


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


def get_repo_merge_lock(repo_path: str) -> threading.Lock:
    key = str(Path(repo_path).expanduser().resolve())
    with _REPO_LOCKS_GUARD:
        lock = _REPO_MERGE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REPO_MERGE_LOCKS[key] = lock
        return lock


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


def get_head_commit(workdir: Path) -> str:
    """返回工作区当前 HEAD 的完整 commit SHA。"""
    proc = _git(Path(workdir), "rev-parse", "HEAD")
    return proc.stdout.strip()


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
    proc = _git(
        Path(workdir),
        "-c",
        "core.quotepath=false",
        "status",
        "--porcelain",
        check=True,
    )
    dirty: List[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        path = line[3:].strip()
        if path.startswith(".ai-dev-flow/"):
            continue
        # 重命名状态输出形如 "old -> new"，只要任一路径不在 .ai-dev-flow/ 就视为脏
        if " -> " in path:
            parts = [part.strip() for part in path.split(" -> ", 1)]
            if all(part.startswith(".ai-dev-flow/") for part in parts):
                continue
            path = parts[-1]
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


def _merge_base(
    workdir: Path, base_branch: str, head: Optional[str] = None
) -> str:
    target = head or "HEAD"
    proc = _git(workdir, "merge-base", base_branch, target, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise GitError(f"无法计算 merge-base（基准分支 {base_branch}）: {proc.stderr.strip()}")
    return proc.stdout.strip()


def collect_commits(
    workdir: Path, base_branch: str, head: Optional[str] = None
) -> List[Dict[str, Any]]:
    merge_base = _merge_base(workdir, base_branch, head)
    target = head or "HEAD"
    proc = _git(
        workdir,
        "log",
        "--format=%H%x1f%s%x1f%an%x1f%aI",
        f"{merge_base}..{target}",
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


def _parse_name_status_z(output: str) -> Dict[str, Dict[str, Optional[str]]]:
    """解析 `git diff -z --name-status` 输出（NUL 分隔，原始未转义路径）。"""
    mapping = {
        "A": "added",
        "M": "modified",
        "D": "deleted",
        "R": "renamed",
        "C": "copied",
        "T": "modified",
    }
    result: Dict[str, Dict[str, Optional[str]]] = {}
    tokens = output.split("\x00")
    index = 0
    while index < len(tokens):
        code = tokens[index]
        index += 1
        if not code:
            continue
        letter = code.strip()[:1].upper()
        if letter in ("R", "C"):
            if index + 1 >= len(tokens):
                break
            old_path = tokens[index]
            new_path = tokens[index + 1]
            index += 2
            if new_path:
                result[new_path] = {
                    "status": mapping.get(letter, "modified"),
                    "old_path": old_path or None,
                }
        else:
            if index >= len(tokens):
                break
            path = tokens[index]
            index += 1
            if path:
                result[path] = {
                    "status": mapping.get(letter, "modified"),
                    "old_path": None,
                }
    return result


def _parse_numstat_z(output: str) -> Dict[str, Dict[str, Any]]:
    """解析 `git diff -z --numstat` 输出。

    普通文件：`ins\tdel\tpath\0`；
    重命名/拷贝：`ins\tdel\t\0old_path\0new_path\0`（以新路径为 key）。
    """
    result: Dict[str, Dict[str, Any]] = {}
    tokens = output.split("\x00")
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        parts = token.split("\t", 2)
        if len(parts) < 3:
            continue
        ins_raw, del_raw, remainder = parts
        insertions = int(ins_raw) if ins_raw.isdigit() else 0
        deletions = int(del_raw) if del_raw.isdigit() else 0
        old_path: Optional[str] = None
        if remainder:
            path = remainder
        else:
            if index + 1 >= len(tokens):
                break
            old_path = tokens[index] or None
            path = tokens[index + 1]
            index += 2
        if not path:
            continue
        result[path] = {
            "insertions": insertions,
            "deletions": deletions,
            "old_path": old_path,
        }
    return result


def _status_map(
    workdir: Path, merge_base: str, head: Optional[str] = None
) -> Dict[str, Dict[str, Optional[str]]]:
    target = head or "HEAD"
    proc = _git(
        workdir,
        "-c",
        "core.quotepath=false",
        "diff",
        "-z",
        "--name-status",
        f"{merge_base}..{target}",
        check=False,
    )
    if proc.returncode != 0:
        return {}
    return _parse_name_status_z(proc.stdout)


def _numstat_map(
    workdir: Path, merge_base: str, head: Optional[str] = None
) -> Dict[str, Dict[str, Any]]:
    target = head or "HEAD"
    proc = _git(
        workdir,
        "-c",
        "core.quotepath=false",
        "diff",
        "-z",
        "--numstat",
        f"{merge_base}..{target}",
        check=False,
    )
    if proc.returncode != 0:
        return {}
    return _parse_numstat_z(proc.stdout)


def _match_sensitive_paths(candidates: List[str], compiled: List[re.Pattern]) -> List[str]:
    hits: List[str] = []
    for candidate in candidates:
        if not candidate:
            continue
        if any(regex.search(candidate) for regex in compiled):
            if candidate not in hits:
                hits.append(candidate)
    return hits


def collect_diff(
    workdir: Path,
    base_branch: str,
    feature_branch: Optional[str],
    sensitive_paths: Optional[List[str]],
) -> Dict[str, Any]:
    head_commit = get_head_commit(workdir)
    merge_base = _merge_base(workdir, base_branch, head_commit)
    statuses = _status_map(workdir, merge_base, head_commit)
    numstats = _numstat_map(workdir, merge_base, head_commit)

    # 以新路径为 key 合并 name-status 与 numstat，避免同一改动被重复计数
    records: Dict[str, Dict[str, Any]] = {}
    for path, info in statuses.items():
        records[path] = {
            "path": path,
            "status": info.get("status") or "modified",
            "old_path": info.get("old_path"),
            "insertions": 0,
            "deletions": 0,
        }
    for path, stat in numstats.items():
        record = records.get(path)
        if record is None:
            record = {
                "path": path,
                "status": "modified",
                "old_path": stat.get("old_path"),
                "insertions": 0,
                "deletions": 0,
            }
            records[path] = record
        elif record.get("old_path") is None and stat.get("old_path"):
            record["old_path"] = stat.get("old_path")
        record["insertions"] = int(stat.get("insertions", 0))
        record["deletions"] = int(stat.get("deletions", 0))

    compiled: List[re.Pattern] = []
    for pattern in sensitive_paths or []:
        try:
            compiled.append(re.compile(pattern, re.IGNORECASE))
        except re.error:
            continue

    files: List[Dict[str, Any]] = []
    sensitive_hits: List[str] = []
    for record in records.values():
        path = record["path"]
        old_path = record.get("old_path")
        candidates = [path]
        if old_path and old_path != path:
            candidates.append(old_path)
        matched = _match_sensitive_paths(candidates, compiled)
        is_sensitive = len(matched) > 0
        for hit in matched:
            if hit not in sensitive_hits:
                sensitive_hits.append(hit)

        pathspecs = [path]
        if old_path and old_path != path:
            pathspecs = [old_path, path]
        patch_proc = _git(
            workdir,
            "-c",
            "core.quotepath=false",
            "diff",
            "-M",
            f"{merge_base}..{head_commit}",
            "--",
            *pathspecs,
            check=False,
        )
        patch = patch_proc.stdout if patch_proc.returncode == 0 else ""
        if len(patch) > SENSITIVE_PATCH_LIMIT:
            patch = patch[:SENSITIVE_PATCH_LIMIT] + "\n... (patch truncated)"
        file_entry: Dict[str, Any] = {
            "path": path,
            "status": record["status"],
            "insertions": record["insertions"],
            "deletions": record["deletions"],
            "is_sensitive": is_sensitive,
            "sensitive_matches": matched,
            "patch": patch,
        }
        if old_path:
            file_entry["old_path"] = old_path
        files.append(file_entry)

    insertions_total = sum(int(record["insertions"]) for record in records.values())
    deletions_total = sum(int(record["deletions"]) for record in records.values())
    return {
        "base_branch": base_branch,
        "feature_branch": feature_branch,
        "merge_base": merge_base,
        "head_commit": head_commit,
        "commits": collect_commits(workdir, base_branch, head_commit),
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


def _cleanup_merge_state(repo: Path) -> None:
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


def _abort_merge(repo: Path, pre_head: str, strategy: str = "no_ff") -> None:
    if strategy == "no_ff":
        _git(repo, "merge", "--abort", check=False)
    else:
        # squash 合并不存在 MERGE_HEAD，使用 reset --merge 恢复本次合并状态
        reset_proc = _git(repo, "reset", "--merge", check=False)
        if reset_proc.returncode != 0:
            _git(repo, "reset", check=False)
            _git(repo, "checkout", "--", ".", check=False)
    head = _git(repo, "rev-parse", "HEAD", check=False).stdout.strip()
    # 仅当 HEAD 确实已推进（例如异常产生了提交）才回退，避免无条件破坏性 reset
    if head and head != pre_head:
        _git(repo, "reset", "--hard", pre_head, check=False)
    _cleanup_merge_state(repo)


def _resolve_commit(repo: Path, ref: str) -> str:
    if not ref or not isinstance(ref, str) or ref.startswith("-"):
        raise GitError("缺少有效的合并目标引用")
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
    commit = proc.stdout.strip()
    if proc.returncode != 0 or not commit:
        raise GitError(f"合并目标引用不存在或不是有效提交: {ref}")
    return commit


def _perform_merge(
    repo: Path,
    target_sha: str,
    strategy: str,
    commit_message: str,
    pre_head: str,
) -> Dict[str, Any]:
    identity = _identity_args(repo)
    if strategy == "no_ff":
        merge_message = (commit_message or "").strip()
        if merge_message:
            merge_args = ["merge", "--no-ff", "-m", commit_message, target_sha]
        else:
            merge_args = ["merge", "--no-ff", "--no-edit", target_sha]
        proc = _git_with_identity(repo, merge_args, identity, check=False)
        if proc.returncode != 0:
            conflicts = _collect_conflict_files(repo, proc.stderr + "\n" + proc.stdout)
            _abort_merge(repo, pre_head, "no_ff")
            if conflicts:
                raise MergeConflictError(conflicts, "本地合并发生冲突")
            raise GitError(f"本地合并失败: {proc.stderr.strip() or proc.stdout.strip()}")
        merge_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
        return {
            "strategy": "no_ff",
            "commit_hash": merge_commit,
            "base_head_before": pre_head,
        }

    proc = _git(repo, "merge", "--squash", target_sha, check=False)
    if proc.returncode != 0:
        conflicts = _collect_conflict_files(repo, proc.stderr + "\n" + proc.stdout)
        _abort_merge(repo, pre_head, "squash")
        if conflicts:
            raise MergeConflictError(conflicts, "本地合并发生冲突（squash）")
        raise GitError(f"本地 squash 合并失败: {proc.stderr.strip() or proc.stdout.strip()}")
    staged = _git(repo, "diff", "--cached", "--quiet", check=False)
    if staged.returncode == 0:
        _abort_merge(repo, pre_head, "squash")
        raise GitError("没有可合并的变更")
    commit_proc = _git_with_identity(
        repo,
        ["commit", "-m", commit_message],
        identity,
        check=False,
    )
    if commit_proc.returncode != 0:
        _abort_merge(repo, pre_head, "squash")
        raise GitError(f"squash 提交失败: {commit_proc.stderr.strip() or commit_proc.stdout.strip()}")
    merge_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return {
        "strategy": "squash",
        "commit_hash": merge_commit,
        "base_head_before": pre_head,
    }


def _create_temp_base_worktree(repo: Path, base_branch: str) -> Path:
    tmp_path = Path(tempfile.mkdtemp(prefix="ai-dev-flow-merge-"))
    try:
        tmp_path.rmdir()
    except OSError:
        shutil.rmtree(tmp_path, ignore_errors=True)
        raise GitError(f"无法创建临时合并 worktree 目录: {tmp_path}")
    proc = _git(repo, "worktree", "add", str(tmp_path), base_branch, check=False)
    if proc.returncode != 0:
        stderr = (proc.stderr or proc.stdout).strip()
        lowered = stderr.lower()
        if "already checked out" in lowered or "already checked out at" in lowered:
            raise GitError(
                f"基准分支 {base_branch} 已被其他 worktree 检出，无法创建临时合并 worktree: {stderr}"
            )
        shutil.rmtree(tmp_path, ignore_errors=True)
        raise GitError(f"创建临时合并 worktree 失败: {stderr}")
    return tmp_path


def _remove_temp_worktree(repo: Path, path: Path) -> None:
    _git(repo, "worktree", "remove", "--force", str(path), check=False)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    _git(repo, "worktree", "prune", check=False)


def merge_to_base(
    repo_path: str,
    base_branch: str,
    feature_branch: Optional[str] = None,
    strategy: str = "no_ff",
    commit_message: str = "",
    target_ref: Optional[str] = None,
) -> Dict[str, Any]:
    """将确切的 target_ref（推荐为已验证的 commit SHA）合并进 base_branch。

    - 同一仓库合并全程持有仓库级 threading.Lock，严格串行；
    - 若主工作区当前不在 base_branch，则通过临时 worktree 检出 base_branch 并在其中合并，
      绝不切换主工作区分支、不触碰主工作区未提交改动；
    - 若主工作区就在 base_branch，则要求工作区干净，失败时仅清理本次合并状态。
    """
    repo = Path(repo_path)
    validate_git_repo(repo_path)
    if strategy not in ("no_ff", "squash"):
        raise GitError(f"不支持的合并策略: {strategy}")
    if not base_branch or base_branch.startswith("-"):
        raise GitError(f"非法基准分支: {base_branch}")

    with get_repo_merge_lock(repo_path):
        if not branch_exists(repo_path, base_branch):
            raise BranchNotFoundError(f"分支不存在: {base_branch}")
        ref = target_ref if target_ref is not None else feature_branch
        target_sha = _resolve_commit(repo, ref or "")

        current_proc = _git(repo, "symbolic-ref", "--short", "HEAD", check=False)
        current_branch = current_proc.stdout.strip() if current_proc.returncode == 0 else ""

        if current_branch == base_branch:
            dirty = is_worktree_dirty(repo)
            if dirty:
                raise DirtyWorktreeError("目标仓库工作区存在未提交改动，无法合并", dirty)
            pre_head = get_head_commit(repo)
            result = _perform_merge(
                repo, target_sha, strategy, commit_message, pre_head
            )
            result.update(
                {
                    "base_branch": base_branch,
                    "merged_source_commit": target_sha,
                    "merged_via": "main_worktree",
                }
            )
            return result

        temp_worktree = _create_temp_base_worktree(repo, base_branch)
        try:
            pre_head = get_head_commit(temp_worktree)
            result = _perform_merge(
                temp_worktree, target_sha, strategy, commit_message, pre_head
            )
            result.update(
                {
                    "base_branch": base_branch,
                    "merged_source_commit": target_sha,
                    "merged_via": "temp_worktree",
                }
            )
            return result
        finally:
            _remove_temp_worktree(repo, temp_worktree)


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
