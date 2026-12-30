"""基础配置：数据目录、日志目录、工作树目录等路径解析。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR_NAME = "data"


class AppConfig:
    def __init__(self, data_dir: Optional[Path] = None) -> None:
        if data_dir is None:
            env_dir = os.environ.get("AI_DEV_FLOW_DATA_DIR")
            data_dir = Path(env_dir) if env_dir else (ROOT_DIR / DEFAULT_DATA_DIR_NAME)
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.db_path = self.data_dir / "app.db"
        self.logs_dir = self.data_dir / "logs"
        self.worktrees_dir = self.data_dir / "worktrees"
        self.frontend_dist = ROOT_DIR / "frontend" / "dist"
        self.max_concurrency = int(os.environ.get("AI_DEV_FLOW_MAX_CONCURRENCY", "2") or 2)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
