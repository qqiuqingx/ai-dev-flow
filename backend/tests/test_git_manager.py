import os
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


def test_collect_diff_rename_sensitive_and_non_ascii_paths(make_git_repo, tmp_path):
    repo = make_git_repo("gm-rename-cn")
    (repo / "db").mkdir()
    (repo / "db" / "old.sql").write_text("SELECT 1;\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add sensitive sql")

    worktree = tmp_path / "wt-rename-cn"
    git_manager.create_worktree(str(repo), worktree, "main", "ai/rename-cn")
    # 重命名 .sql -> .txt（敏感路径必须同时匹配 old_path）
    _git(worktree, "mv", "db/old.sql", "db/new.txt")
    # 普通中文文件名
    (worktree / "中文文件.txt").write_text("中文内容\n", encoding="utf-8")
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-m", "rename and add chinese file")

    diff = git_manager.collect_diff(
        worktree, "main", "ai/rename-cn", [r"(?i).*\.sql$"]
    )
    # 2 个实际改动不能被 name-status/numstat 重复计成 4 个
    assert diff["summary"]["files_changed"] == 2
    files = {item["path"]: item for item in diff["files"]}
    assert set(files) == {"db/new.txt", "中文文件.txt"}

    renamed = files["db/new.txt"]
    assert renamed["status"] == "renamed"
    assert renamed.get("old_path") == "db/old.sql"
    assert renamed["is_sensitive"] is True
    assert "db/old.sql" in diff["summary"]["sensitive_hits"]
    assert renamed["patch"]
    assert "rename from db/old.sql" in renamed["patch"]
    assert "rename to db/new.txt" in renamed["patch"]

    chinese = files["中文文件.txt"]
    assert chinese["is_sensitive"] is False
    assert chinese["patch"]
    assert "中文内容" in chinese["patch"]
    assert diff["summary"]["insertions"] == 1
    assert diff["summary"]["deletions"] == 0
    assert diff["head_commit"] == _git(worktree, "rev-parse", "HEAD")
    assert git_manager.get_head_commit(worktree) == _git(worktree, "rev-parse", "HEAD")


def test_merge_to_base_preserves_main_worktree_on_other_branch_with_dirty_files(
    make_git_repo, tmp_path
):
    repo = make_git_repo("gm-safe-merge")
    worktree = tmp_path / "wt-safe"
    git_manager.create_worktree(str(repo), worktree, "main", "ai/safe")
    (worktree / "src" / "feature.py").write_text('VALUE = "merged"\n', encoding="utf-8")
    git_manager.ensure_commit(worktree, "feature change", "main", "run_safe", 1)
    feature_sha = _git(worktree, "rev-parse", "HEAD")

    # 主工作区切到另一个分支并制造未提交改动
    _git(repo, "checkout", "-b", "feature-local")
    (repo / "README.md").write_text("# local dirty work\n", encoding="utf-8")

    result = git_manager.merge_to_base(
        str(repo), "main", feature_sha, "no_ff", "merge safe"
    )
    assert result["merged_source_commit"] == feature_sha
    assert result["merged_via"] == "temp_worktree"
    # 主工作区分支与未提交改动保持原样
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "feature-local"
    assert (repo / "README.md").read_text(encoding="utf-8") == "# local dirty work\n"
    assert "README.md" in _git(repo, "status", "--porcelain")
    # main 分支已包含合并结果
    assert 'VALUE = "merged"' in _git(repo, "show", "main:src/feature.py")
    # 临时 worktree 已清理
    worktrees = _git(repo, "worktree", "list").splitlines()
    assert len(worktrees) == 2
    assert all("ai-dev-flow-merge-" not in line for line in worktrees)


def test_concurrent_merges_on_same_repo_are_serialized(make_git_repo, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    repo = make_git_repo("gm-concurrent")
    wt1 = tmp_path / "wt-c1"
    wt2 = tmp_path / "wt-c2"
    git_manager.create_worktree(str(repo), wt1, "main", "ai/c1")
    git_manager.create_worktree(str(repo), wt2, "main", "ai/c2")
    (wt1 / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (wt2 / "src" / "b.py").write_text("B = 1\n", encoding="utf-8")
    git_manager.ensure_commit(wt1, "c1", "main", "run_c1", 1)
    git_manager.ensure_commit(wt2, "c2", "main", "run_c2", 1)
    sha1 = _git(wt1, "rev-parse", "HEAD")
    sha2 = _git(wt2, "rev-parse", "HEAD")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            git_manager.merge_to_base, str(repo), "main", sha1, "no_ff", "merge c1"
        )
        f2 = pool.submit(
            git_manager.merge_to_base, str(repo), "main", sha2, "no_ff", "merge c2"
        )
        r1 = f1.result()
        r2 = f2.result()

    assert r1["merged_source_commit"] == sha1
    assert r2["merged_source_commit"] == sha2
    assert _git(repo, "show", "main:src/a.py").strip() == "A = 1"
    assert _git(repo, "show", "main:src/b.py").strip() == "B = 1"
    assert _git(repo, "status", "--porcelain") == ""


def _clear_git_identity(repo, monkeypatch):
    for key in ("user.name", "user.email"):
        subprocess.run(
            ["git", "-C", str(repo), "config", "--local", "--unset", key],
            capture_output=True,
            text=True,
        )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    env = subprocess.run(
        ["git", "-C", str(repo), "config", "user.email"],
        capture_output=True,
        text=True,
        env=os.environ,
    )
    assert env.stdout.strip() == ""


def test_merge_to_base_no_ff_without_git_identity(make_git_repo, tmp_path, monkeypatch):
    repo = make_git_repo("gm-no-identity")
    worktree = tmp_path / "wt-no-identity"
    git_manager.create_worktree(str(repo), worktree, "main", "ai/no-identity")
    (worktree / "src" / "feature.py").write_text(
        'VALUE = "no identity"\n', encoding="utf-8"
    )
    git_manager.ensure_commit(worktree, "feature change", "main", "run_noid", 1)
    feature_sha = _git(worktree, "rev-parse", "HEAD")

    _clear_git_identity(repo, monkeypatch)

    result = git_manager.merge_to_base(
        str(repo),
        "main",
        target_ref=feature_sha,
        strategy="no_ff",
        commit_message="merge without identity",
    )
    assert result["strategy"] == "no_ff"
    assert result["commit_hash"]
    assert result["merged_source_commit"] == feature_sha
    assert 'VALUE = "no identity"' in (repo / "src" / "feature.py").read_text(
        encoding="utf-8"
    )
    subject = _git(repo, "log", "-1", "--format=%s")
    assert subject == "merge without identity"
    identify = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%an <%ae>"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert identify == "ai-dev-flow <ai-dev-flow@local>"


@pytest.mark.parametrize("message", ["", "   "])
def test_merge_to_base_no_ff_empty_commit_message_falls_back_to_no_edit(
    make_git_repo, tmp_path, message
):
    repo = make_git_repo("gm-empty-msg-%d" % len(message))
    worktree = tmp_path / ("wt-empty-msg-%d" % len(message))
    git_manager.create_worktree(str(repo), worktree, "main", "ai/empty-msg")
    (worktree / "src" / "feature.py").write_text(
        'VALUE = "empty message"\n', encoding="utf-8"
    )
    git_manager.ensure_commit(worktree, "feature change", "main", "run_empty", 1)
    feature_sha = _git(worktree, "rev-parse", "HEAD")

    result = git_manager.merge_to_base(
        str(repo),
        "main",
        target_ref=feature_sha,
        strategy="no_ff",
        commit_message=message,
    )
    assert result["strategy"] == "no_ff"
    assert result["commit_hash"]
    assert result["merged_source_commit"] == feature_sha
    assert 'VALUE = "empty message"' in (repo / "src" / "feature.py").read_text(
        encoding="utf-8"
    )
    subject = _git(repo, "log", "-1", "--format=%s")
    assert subject.startswith("Merge commit")
