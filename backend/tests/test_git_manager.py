import subprocess
from pathlib import Path

import pytest

from app.adapters import git_manager


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_worktree_commit_diff_and_merge_no_ff(make_git_repo, tmp_path):
    repo = make_git_repo("gm-repo")
    worktree = tmp_path / "worktrees" / "run_x"
    created = git_manager.create_worktree(
        str(repo), worktree, "main", "ai/PROJ-1234-001"
    )
    assert created == worktree
    assert (worktree / ".git").exists()

    (worktree / "src" / "feature.py").write_text('VALUE = "changed"\n', encoding="utf-8")
    (worktree / "pom.xml").write_text("<project/>\n", encoding="utf-8")
    info = git_manager.ensure_commit(
        worktree, "feat(PROJ-1234): demo", "main", "run_x", 1
    )
    assert info["committed"] is True
    assert info["commit_hash"]
    assert len(info["commits"]) == 1
    assert info["commits"][0]["message"] == "feat(PROJ-1234): demo"
    full_message = _git(worktree, "log", "-1", "--format=%B")
    assert "Run-ID: run_x" in full_message
    assert "Iteration: 1" in full_message

    diff = git_manager.collect_diff(
        worktree, "main", "ai/PROJ-1234-001", [r"pom\.xml$", r"(?i).*datasource.*"]
    )
    paths = {item["path"]: item for item in diff["files"]}
    assert "src/feature.py" in paths
    assert paths["src/feature.py"]["is_sensitive"] is False
    assert "pom.xml" in paths
    assert paths["pom.xml"]["is_sensitive"] is True
    assert diff["summary"]["sensitive_hits"] == ["pom.xml"]
    assert diff["summary"]["files_changed"] == 2
    assert len(diff["commits"]) == 1

    result = git_manager.merge_to_base(
        str(repo), "main", "ai/PROJ-1234-001", "no_ff", "merge demo"
    )
    assert result["strategy"] == "no_ff"
    assert result["commit_hash"]
    assert 'VALUE = "changed"' in (repo / "src" / "feature.py").read_text(encoding="utf-8")
    assert (repo / "pom.xml").exists()
    parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()
    assert len(parents) == 3

    assert git_manager.cleanup_worktree(str(repo), str(worktree)) is True
    assert not worktree.exists()
    assert str(worktree) not in _git(repo, "worktree", "list")


def test_ensure_commit_preserves_agent_commits(make_git_repo, tmp_path):
    repo = make_git_repo("gm-agent-commit")
    worktree = tmp_path / "wt"
    git_manager.create_worktree(str(repo), worktree, "main", "ai/test-002")
    (worktree / "src" / "feature.py").write_text('VALUE = "agent"\n', encoding="utf-8")
    _git(worktree, "add", "-A")
    _git(worktree, "-c", "user.name=Agent", "-c", "user.email=a@b", "commit", "-m", "agent commit")
    info = git_manager.ensure_commit(worktree, "auto message", "main", "run_y", 1)
    assert info["committed"] is False
    assert len(info["commits"]) == 1
    assert info["commits"][0]["message"] == "agent commit"


def test_merge_rejects_dirty_repo_and_conflicts(make_git_repo, tmp_path):
    repo = make_git_repo("gm-conflict")
    worktree = tmp_path / "wt-conflict"
    git_manager.create_worktree(str(repo), worktree, "main", "ai/test-003")
    (worktree / "src" / "feature.py").write_text('VALUE = "feature"\n', encoding="utf-8")
    git_manager.ensure_commit(worktree, "feature change", "main", "run_z", 1)

    # 脏工作区前置检查
    (repo / "README.md").write_text("# dirty\n", encoding="utf-8")
    with pytest.raises(git_manager.DirtyWorktreeError) as dirty_exc:
        git_manager.merge_to_base(str(repo), "main", "ai/test-003", "no_ff", "merge")
    assert "README.md" in dirty_exc.value.dirty_files
    _git(repo, "checkout", "--", "README.md")

    # 冲突检测 + 干净中止
    (repo / "src" / "feature.py").write_text('VALUE = "base-conflict"\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "conflict base")
    with pytest.raises(git_manager.MergeConflictError) as conflict_exc:
        git_manager.merge_to_base(str(repo), "main", "ai/test-003", "no_ff", "merge")
    assert "src/feature.py" in conflict_exc.value.conflict_files
    assert _git(repo, "status", "--porcelain") == ""
    assert (repo / "src" / "feature.py").read_text(encoding="utf-8") == 'VALUE = "base-conflict"\n'

    # squash 冲突也应恢复干净
    with pytest.raises(git_manager.MergeConflictError):
        git_manager.merge_to_base(str(repo), "main", "ai/test-003", "squash", "merge")
    assert _git(repo, "status", "--porcelain") == ""
    assert (repo / "src" / "feature.py").read_text(encoding="utf-8") == 'VALUE = "base-conflict"\n'


def test_validate_repo_and_missing_branch(make_git_repo, tmp_path):
    repo = make_git_repo("gm-validate")
    assert git_manager.validate_git_repo(str(repo)) is True
    assert git_manager.validate_git_repo(str(tmp_path / "missing"), raise_error=False) is False
    assert git_manager.branch_exists(str(repo), "main") is True
    assert git_manager.branch_exists(str(repo), "nope") is False
    with pytest.raises(git_manager.BranchNotFoundError):
        git_manager.create_worktree(str(repo), tmp_path / "wt-bad", "nope", "ai/x")
