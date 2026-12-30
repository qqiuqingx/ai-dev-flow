import os
import sys
import tempfile
from pathlib import Path

# 避免导入 app.main（模块级 app 实例）时在仓库内创建 data/ 目录
_DEFAULT_TEST_DATA = tempfile.mkdtemp(prefix="ai-dev-flow-test-default-")
os.environ.setdefault("AI_DEV_FLOW_DATA_DIR", _DEFAULT_TEST_DATA)

BACKEND_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for path in (str(BACKEND_DIR), str(TESTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def client(data_dir):
    application = create_app(data_dir)
    with TestClient(application, base_url="http://127.0.0.1") as test_client:
        test_client.headers.update({"X-API-Token": application.state.api_token})
        response = test_client.put(
            "/api/v1/settings",
            json={
                "notifications": {
                    "macos_desktop": {"enabled": False},
                    "smtp": {"enabled": False},
                    "webhook": {"enabled": False},
                }
            },
        )
        assert response.status_code == 200, response.text
        yield test_client


@pytest.fixture
def make_git_repo(tmp_path):
    import subprocess

    def _make(name="repo", base_branch="main"):
        repo = tmp_path / name
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "init", "-b", base_branch],
            cwd=str(repo),
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test User"], cwd=str(repo), check=True
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"],
            cwd=str(repo),
            check=True,
        )
        (repo / "src").mkdir(exist_ok=True)
        (repo / "src" / "feature.py").write_text('VALUE = "base"\n', encoding="utf-8")
        (repo / "README.md").write_text("# temp repo\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True
        )
        subprocess.run(
            ["git", "commit", "-m", "initial commit"],
            cwd=str(repo),
            check=True,
            capture_output=True,
        )
        return repo

    return _make
