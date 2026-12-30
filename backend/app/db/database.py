"""SQLite 连接、建表、初始化种子数据与基础仓储操作。"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..utils import json_dumps, json_loads, now_iso

DEFAULT_AGENT_PROFILES: List[Dict[str, Any]] = [
    {
        "id": "codex-cli",
        "name": "Codex CLI (本机)",
        "adapter_type": "cli",
        "supported_stages": ["decompose", "implement", "review"],
        "config": {
            "command": ["codex", "exec", "--full-auto", "--json"],
            "stdin_mode": "prompt",
            "timeout_sec": 900,
            "env": {},
        },
        "enabled": True,
    },
    {
        "id": "claude-cli",
        "name": "Claude CLI (本机)",
        "adapter_type": "cli",
        "supported_stages": ["decompose", "implement", "review"],
        "config": {
            "command": [
                "claude",
                "-p",
                "--dangerously-skip-permissions",
                "--output-format",
                "stream-json",
                "--verbose",
            ],
            "stdin_mode": "prompt",
            "timeout_sec": 900,
            "env": {},
        },
        "enabled": True,
    },
    {
        "id": "agy-cli",
        "name": "AGY CLI (本机)",
        "adapter_type": "cli",
        "supported_stages": ["decompose", "implement", "review"],
        "config": {
            "command": [
                "agy",
                "--dangerously-skip-permissions",
                "--output-format",
                "stream-json",
                "-p",
                "{prompt}",
            ],
            "stdin_mode": "none",
            "timeout_sec": 900,
            "env": {},
        },
        "enabled": True,
    },
    {
        "id": "orca-claude",
        "name": "Orca Worker · Claude",
        "adapter_type": "orca",
        "supported_stages": ["decompose", "implement", "review"],
        "config": {
            "agent": "claude",
            "model": "",
            "effort": "",
            "environment": "local",
            "on": "",
            "worktree": "",
            "keep_open": False,
            "poll_interval_sec": 2.0,
            "timeout_sec": 1800,
            "orca_bin": "",
            "caller_handle": "",
        },
        "enabled": True,
    },
    {
        "id": "orca-codex",
        "name": "Orca Worker · Codex",
        "adapter_type": "orca",
        "supported_stages": ["decompose", "implement", "review"],
        "config": {
            "agent": "codex",
            "model": "",
            "effort": "",
            "environment": "local",
            "on": "",
            "worktree": "",
            "keep_open": False,
            "poll_interval_sec": 2.0,
            "timeout_sec": 1800,
            "orca_bin": "",
            "caller_handle": "",
        },
        "enabled": True,
    },
    {
        "id": "deepseek-api",
        "name": "DeepSeek Chat API",
        "adapter_type": "openai_api",
        "supported_stages": ["decompose", "review"],
        "config": {
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-reasoner",
            "api_key_env": "DEEPSEEK_API_KEY",
            "temperature": 0.1,
            "timeout_sec": 300,
        },
        "enabled": True,
    },
]

DEFAULT_SETTINGS: Dict[str, Any] = {
    "workflow": {
        "default_execution_mode": "step_by_step",
    },
    "prompt_templates": {
        "global_guidelines": "",
        "global_review_checklist": [],
    },
    "default_stage_agents": {
        "decompose": "deepseek-api",
        "implement": "codex-cli",
        "review": "claude-cli",
    },
    "gate": {
        "risk_score_threshold": 25,
        "max_changed_files": 15,
        "max_changed_lines": 500,
        "max_questions": 3,
        "block_severities": ["blocker", "high"],
        "default_auto_merge": False,
    },
    "notifications": {
        "macos_desktop": {"enabled": True},
        "smtp": {
            "enabled": False,
            "host": "",
            "port": 465,
            "username": "",
            "password_env": "SMTP_PASSWORD",
            "to": [],
        },
        "webhook": {"enabled": False, "url": ""},
    },
    "jira": {
        "base_url": "http://jira.example.com",
        "no_proxy_hosts": ["jira.example.com"],
        "credential_source": "rbw",
        "rbw_entry": "jira-login",
        "me": "",
    },
}

SCHEMA_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY,
        source_type TEXT NOT NULL,
        source_key TEXT,
        title TEXT NOT NULL,
        repo_id TEXT NOT NULL,
        base_branch TEXT NOT NULL,
        feature_branch TEXT,
        worktree_path TEXT,
        status TEXT NOT NULL,
        current_stage TEXT,
        iteration INTEGER NOT NULL DEFAULT 1,
        risk_score INTEGER,
        risk_threshold INTEGER,
        auto_merge INTEGER NOT NULL DEFAULT 0,
        pause_after_decompose INTEGER NOT NULL DEFAULT 0,
        execution_mode TEXT NOT NULL DEFAULT 'auto',
        group_id TEXT,
        stage_agents_json TEXT NOT NULL,
        input_spec_json TEXT,
        error_message TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_steps (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES runs(id),
        stage TEXT NOT NULL,
        iteration INTEGER NOT NULL DEFAULT 1,
        attempt INTEGER NOT NULL DEFAULT 1,
        agent_profile_id TEXT,
        status TEXT NOT NULL,
        log_path TEXT,
        output_json TEXT,
        metrics_json TEXT,
        error_message TEXT,
        started_at TEXT,
        finished_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS human_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL REFERENCES runs(id),
        iteration INTEGER NOT NULL,
        action TEXT NOT NULL,
        comment TEXT,
        payload_json TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_profiles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        adapter_type TEXT NOT NULL,
        supported_stages_json TEXT NOT NULL,
        config_json TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS repos (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        local_path TEXT NOT NULL,
        default_base_branch TEXT NOT NULL,
        verify_commands_json TEXT NOT NULL,
        sensitive_paths_json TEXT NOT NULL,
        env_json TEXT NOT NULL,
        timeout_sec INTEGER NOT NULL DEFAULT 600,
        repo_guidelines TEXT NOT NULL DEFAULT '',
        review_checklist_json TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_groups (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        source_type TEXT NOT NULL,
        source_key TEXT,
        description TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS decompose_question_answers (
        run_id TEXT NOT NULL REFERENCES runs(id),
        step_id TEXT NOT NULL,
        question_id TEXT NOT NULL,
        question_text TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        answer TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (run_id, step_id, question_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
)

RUN_UPDATABLE_FIELDS = {
    "source_key",
    "title",
    "base_branch",
    "feature_branch",
    "worktree_path",
    "status",
    "current_stage",
    "iteration",
    "risk_score",
    "risk_threshold",
    "auto_merge",
    "pause_after_decompose",
    "execution_mode",
    "group_id",
    "stage_agents_json",
    "input_spec_json",
    "error_message",
    "updated_at",
    "finished_at",
}

STEP_UPDATABLE_FIELDS = {
    "status",
    "log_path",
    "output_json",
    "metrics_json",
    "error_message",
    "started_at",
    "finished_at",
    "agent_profile_id",
}


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self.init_schema()
        self.seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> int:
        with self._write_lock:
            conn = self._connect()
            try:
                cur = conn.execute(sql, params)
                conn.commit()
                return cur.lastrowid
            finally:
                conn.close()

    def fetchone(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def fetchall(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._write_lock:
            conn = self._connect()
            try:
                for statement in SCHEMA_STATEMENTS:
                    conn.execute(statement)
                self._ensure_column(conn, "runs", "risk_threshold", "INTEGER")
                self._ensure_column(
                    conn, "runs", "execution_mode", "TEXT NOT NULL DEFAULT 'auto'"
                )
                self._ensure_column(
                    conn, "repos", "timeout_sec", "INTEGER NOT NULL DEFAULT 600"
                )
                self._ensure_column(
                    conn, "repos", "repo_guidelines", "TEXT NOT NULL DEFAULT ''"
                )
                self._ensure_column(
                    conn, "repos", "review_checklist_json", "TEXT NOT NULL DEFAULT '[]'"
                )
                self._ensure_column(conn, "runs", "group_id", "TEXT")
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
        existing = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def seed_defaults(self) -> None:
        count = self.fetchone("SELECT COUNT(*) AS c FROM agent_profiles") or {"c": 0}
        if count["c"] == 0:
            for profile in DEFAULT_AGENT_PROFILES:
                self.create_profile(dict(profile))
        for key, value in DEFAULT_SETTINGS.items():
            existing = self.fetchone("SELECT key FROM settings WHERE key = ?", (key,))
            if existing is None:
                self.execute(
                    "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (key, json_dumps(value), now_iso()),
                )

    # ------------------------------------------------------------------
    # 启动恢复
    # ------------------------------------------------------------------
    def recover_interrupted(self) -> Dict[str, int]:
        """将意外退出遗留的 RUNNING/QUEUED 任务与节点标记为 FAILED。"""
        ts = now_iso()
        message = "Interrupted by server restart"
        with self._write_lock:
            conn = self._connect()
            try:
                cur_steps = conn.execute(
                    """
                    UPDATE run_steps
                       SET status = 'FAILED',
                           error_message = COALESCE(error_message, ?),
                           finished_at = COALESCE(finished_at, ?)
                     WHERE status IN ('RUNNING', 'PENDING')
                    """,
                    (message, ts),
                )
                cur_runs = conn.execute(
                    """
                    UPDATE runs
                       SET status = 'FAILED',
                           error_message = COALESCE(error_message, ?),
                           updated_at = ?,
                           finished_at = COALESCE(finished_at, ?)
                     WHERE status IN ('RUNNING', 'QUEUED')
                    """,
                    (message, ts, ts),
                )
                conn.commit()
                return {"runs": cur_runs.rowcount, "steps": cur_steps.rowcount}
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # Runs
    # ------------------------------------------------------------------
    def next_run_id(self) -> str:
        from datetime import datetime

        date_part = datetime.now().strftime("%Y%m%d")
        prefix = f"run_{date_part}_"
        with self._write_lock:
            rows = self.fetchall("SELECT id FROM runs WHERE id LIKE ?", (prefix + "%",))
            max_seq = 0
            for row in rows:
                suffix = row["id"][len(prefix):]
                if suffix.isdigit():
                    max_seq = max(max_seq, int(suffix))
            return f"{prefix}{max_seq + 1:03d}"

    def create_run(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ts = now_iso()
        payload = {
            "id": data["id"],
            "source_type": data["source_type"],
            "source_key": data.get("source_key"),
            "title": data["title"],
            "repo_id": data["repo_id"],
            "base_branch": data["base_branch"],
            "feature_branch": data.get("feature_branch"),
            "worktree_path": data.get("worktree_path"),
            "status": data.get("status", "QUEUED"),
            "current_stage": data.get("current_stage", "fetch_input"),
            "iteration": data.get("iteration", 1),
            "risk_score": data.get("risk_score"),
            "risk_threshold": data.get("risk_threshold"),
            "auto_merge": 1 if data.get("auto_merge") else 0,
            "pause_after_decompose": 1 if data.get("pause_after_decompose") else 0,
            "execution_mode": data.get("execution_mode") or "auto",
            "group_id": data.get("group_id"),
            "stage_agents_json": json_dumps(data.get("stage_agents", {})),
            "input_spec_json": json_dumps(data.get("input_spec")) if data.get("input_spec") else None,
            "error_message": data.get("error_message"),
            "created_at": data.get("created_at", ts),
            "updated_at": ts,
            "finished_at": data.get("finished_at"),
        }
        columns = ", ".join(payload.keys())
        placeholders = ", ".join(["?"] * len(payload))
        self.execute(
            f"INSERT INTO runs ({columns}) VALUES ({placeholders})",
            tuple(payload.values()),
        )
        return self.get_run(payload["id"]) or payload

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        return self.fetchone("SELECT * FROM runs WHERE id = ?", (run_id,))

    def update_run(self, run_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        updates: Dict[str, Any] = {}
        for key, value in fields.items():
            if key not in RUN_UPDATABLE_FIELDS:
                raise ValueError(f"Unsupported run field: {key}")
            if key in ("auto_merge", "pause_after_decompose"):
                updates[key] = 1 if value else 0
            else:
                updates[key] = value
        updates.setdefault("updated_at", now_iso())
        assignments = ", ".join([f"{key} = ?" for key in updates])
        params = tuple(updates.values()) + (run_id,)
        self.execute(f"UPDATE runs SET {assignments} WHERE id = ?", params)
        return self.get_run(run_id)

    def list_runs(
        self,
        statuses: Optional[List[str]] = None,
        repo_id: Optional[str] = None,
        keyword: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        group_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        clauses: List[str] = []
        params: List[Any] = []
        if statuses:
            placeholders = ", ".join(["?"] * len(statuses))
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        if repo_id:
            clauses.append("repo_id = ?")
            params.append(repo_id)
        if group_id:
            clauses.append("group_id = ?")
            params.append(group_id)
        if keyword:
            like = f"%{keyword}%"
            clauses.append("(id LIKE ? OR COALESCE(source_key, '') LIKE ? OR title LIKE ?)")
            params.extend([like, like, like])
        where_clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total_row = self.fetchone(
            f"SELECT COUNT(*) AS c FROM runs {where_clause}", tuple(params)
        )
        total = int(total_row["c"]) if total_row else 0
        offset = (page - 1) * page_size
        rows = self.fetchall(
            f"SELECT * FROM runs {where_clause} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
            tuple(params) + (page_size, offset),
        )
        return rows, total

    # ------------------------------------------------------------------
    # Run groups（多仓库联动任务组）
    # ------------------------------------------------------------------
    def next_group_id(self) -> str:
        from datetime import datetime

        date_part = datetime.now().strftime("%Y%m%d")
        prefix = f"grp_{date_part}_"
        with self._write_lock:
            rows = self.fetchall(
                "SELECT id FROM run_groups WHERE id LIKE ?", (prefix + "%",)
            )
            max_seq = 0
            for row in rows:
                suffix = row["id"][len(prefix):]
                if suffix.isdigit():
                    max_seq = max(max_seq, int(suffix))
            return f"{prefix}{max_seq + 1:03d}"

    def create_run_group(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ts = now_iso()
        payload = {
            "id": data["id"],
            "title": data["title"],
            "source_type": data["source_type"],
            "source_key": data.get("source_key"),
            "description": data.get("description"),
            "created_at": data.get("created_at", ts),
            "updated_at": ts,
        }
        columns = ", ".join(payload.keys())
        placeholders = ", ".join(["?"] * len(payload))
        self.execute(
            f"INSERT INTO run_groups ({columns}) VALUES ({placeholders})",
            tuple(payload.values()),
        )
        return self.get_run_group(payload["id"]) or payload

    def get_run_group(self, group_id: str) -> Optional[Dict[str, Any]]:
        return self.fetchone("SELECT * FROM run_groups WHERE id = ?", (group_id,))

    def list_run_groups(self) -> List[Dict[str, Any]]:
        return self.fetchall(
            "SELECT * FROM run_groups ORDER BY created_at DESC, rowid DESC"
        )

    def list_runs_by_group(self, group_id: str) -> List[Dict[str, Any]]:
        return self.fetchall(
            "SELECT * FROM runs WHERE group_id = ? ORDER BY rowid ASC", (group_id,)
        )

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------
    def next_step_id(self) -> str:
        with self._write_lock:
            rows = self.fetchall("SELECT id FROM run_steps WHERE id LIKE 'step_%'")
            max_seq = 0
            for row in rows:
                suffix = row["id"][len("step_"):]
                if suffix.isdigit():
                    max_seq = max(max_seq, int(suffix))
            return f"step_{max_seq + 1:04d}"

    def create_step(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ts = now_iso()
        payload = {
            "id": data["id"],
            "run_id": data["run_id"],
            "stage": data["stage"],
            "iteration": data.get("iteration", 1),
            "attempt": data.get("attempt", 1),
            "agent_profile_id": data.get("agent_profile_id"),
            "status": data.get("status", "PENDING"),
            "log_path": data.get("log_path"),
            "output_json": json_dumps(data.get("output")) if data.get("output") is not None else None,
            "metrics_json": json_dumps(data.get("metrics")) if data.get("metrics") is not None else None,
            "error_message": data.get("error_message"),
            "started_at": data.get("started_at"),
            "finished_at": data.get("finished_at"),
        }
        columns = ", ".join(payload.keys())
        placeholders = ", ".join(["?"] * len(payload))
        self.execute(
            f"INSERT INTO run_steps ({columns}) VALUES ({placeholders})",
            tuple(payload.values()),
        )
        return self.get_step(payload["id"]) or payload

    def get_step(self, step_id: str) -> Optional[Dict[str, Any]]:
        return self.fetchone("SELECT * FROM run_steps WHERE id = ?", (step_id,))

    def update_step(self, step_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        updates: Dict[str, Any] = {}
        for raw_key, value in fields.items():
            key = raw_key
            if key == "output":
                key = "output_json"
            elif key == "metrics":
                key = "metrics_json"
            if key not in STEP_UPDATABLE_FIELDS:
                raise ValueError(f"Unsupported step field: {raw_key}")
            if key in ("output_json", "metrics_json"):
                updates[key] = json_dumps(value) if not isinstance(value, str) else value
            else:
                updates[key] = value
        if not updates:
            return self.get_step(step_id)
        assignments = ", ".join([f"{key} = ?" for key in updates])
        params = tuple(updates.values()) + (step_id,)
        self.execute(f"UPDATE run_steps SET {assignments} WHERE id = ?", params)
        return self.get_step(step_id)

    def list_steps(self, run_id: str) -> List[Dict[str, Any]]:
        return self.fetchall(
            "SELECT * FROM run_steps WHERE run_id = ? ORDER BY rowid ASC", (run_id,)
        )

    def next_attempt(self, run_id: str, stage: str, iteration: int) -> int:
        row = self.fetchone(
            "SELECT MAX(attempt) AS m FROM run_steps WHERE run_id = ? AND stage = ? AND iteration = ?",
            (run_id, stage, iteration),
        )
        return int(row["m"] or 0) + 1

    def find_latest_step(
        self, run_id: str, stage: str, iteration: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        if iteration is not None:
            return self.fetchone(
                """
                SELECT * FROM run_steps
                 WHERE run_id = ? AND stage = ? AND iteration = ?
                 ORDER BY rowid DESC LIMIT 1
                """,
                (run_id, stage, iteration),
            )
        return self.fetchone(
            """
            SELECT * FROM run_steps
             WHERE run_id = ? AND stage = ?
             ORDER BY rowid DESC LIMIT 1
            """,
            (run_id, stage),
        )

    def list_steps_by_status(self, run_id: str, statuses: List[str]) -> List[Dict[str, Any]]:
        placeholders = ", ".join(["?"] * len(statuses))
        return self.fetchall(
            f"SELECT * FROM run_steps WHERE run_id = ? AND status IN ({placeholders})",
            tuple([run_id] + statuses),
        )

    # ------------------------------------------------------------------
    # Human actions
    # ------------------------------------------------------------------
    def add_human_action(
        self,
        run_id: str,
        iteration: int,
        action: str,
        comment: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ts = now_iso()
        action_id = self.execute(
            """
            INSERT INTO human_actions (run_id, iteration, action, comment, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                iteration,
                action,
                comment,
                json_dumps(payload) if payload is not None else None,
                ts,
            ),
        )
        row = self.fetchone("SELECT * FROM human_actions WHERE id = ?", (action_id,))
        return row or {}

    def list_human_actions(self, run_id: str) -> List[Dict[str, Any]]:
        return self.fetchall(
            "SELECT * FROM human_actions WHERE run_id = ? ORDER BY id ASC", (run_id,)
        )

    # ------------------------------------------------------------------
    # Decompose Q&A 草稿
    # ------------------------------------------------------------------
    def list_decompose_qa(
        self, run_id: str, step_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        if step_id is not None:
            return self.fetchall(
                """
                SELECT * FROM decompose_question_answers
                 WHERE run_id = ? AND step_id = ?
                 ORDER BY rowid ASC
                """,
                (run_id, step_id),
            )
        return self.fetchall(
            """
            SELECT * FROM decompose_question_answers
             WHERE run_id = ?
             ORDER BY rowid ASC
            """,
            (run_id,),
        )

    def upsert_decompose_qa(
        self,
        run_id: str,
        step_id: str,
        items: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        ts = now_iso()
        with self._write_lock:
            conn = self._connect()
            try:
                for item in items:
                    conn.execute(
                        """
                        INSERT INTO decompose_question_answers
                            (run_id, step_id, question_id, question_text, status, answer, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(run_id, step_id, question_id) DO UPDATE SET
                            question_text = excluded.question_text,
                            status = excluded.status,
                            answer = excluded.answer,
                            updated_at = excluded.updated_at
                        """,
                        (
                            run_id,
                            step_id,
                            str(item["question_id"]),
                            str(item.get("question_text") or ""),
                            str(item.get("status") or "pending"),
                            str(item.get("answer") or ""),
                            ts,
                        ),
                    )
                conn.commit()
            finally:
                conn.close()
        return self.list_decompose_qa(run_id, step_id)

    # ------------------------------------------------------------------
    # Agent profiles
    # ------------------------------------------------------------------
    def create_profile(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ts = now_iso()
        self.execute(
            """
            INSERT INTO agent_profiles
                (id, name, adapter_type, supported_stages_json, config_json, enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["id"],
                data["name"],
                data["adapter_type"],
                json_dumps(data.get("supported_stages", [])),
                json_dumps(data.get("config", {})),
                1 if data.get("enabled", True) else 0,
                ts,
            ),
        )
        return self.get_profile(data["id"]) or data

    def get_profile(self, profile_id: str) -> Optional[Dict[str, Any]]:
        return self.fetchone("SELECT * FROM agent_profiles WHERE id = ?", (profile_id,))

    def list_profiles(self) -> List[Dict[str, Any]]:
        return self.fetchall("SELECT * FROM agent_profiles ORDER BY id ASC")

    def update_profile(self, profile_id: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        ts = now_iso()
        self.execute(
            """
            UPDATE agent_profiles
               SET name = ?, adapter_type = ?, supported_stages_json = ?,
                   config_json = ?, enabled = ?, updated_at = ?
             WHERE id = ?
            """,
            (
                data["name"],
                data["adapter_type"],
                json_dumps(data.get("supported_stages", [])),
                json_dumps(data.get("config", {})),
                1 if data.get("enabled", True) else 0,
                ts,
                profile_id,
            ),
        )
        return self.get_profile(profile_id)

    def delete_profile(self, profile_id: str) -> None:
        self.execute("DELETE FROM agent_profiles WHERE id = ?", (profile_id,))

    # ------------------------------------------------------------------
    # Repos
    # ------------------------------------------------------------------
    def create_repo(self, data: Dict[str, Any]) -> Dict[str, Any]:
        ts = now_iso()
        self.execute(
            """
            INSERT INTO repos
                (id, name, local_path, default_base_branch, verify_commands_json,
                 sensitive_paths_json, env_json, timeout_sec, repo_guidelines,
                 review_checklist_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["id"],
                data["name"],
                data["local_path"],
                data["default_base_branch"],
                json_dumps(data.get("verify_commands", [])),
                json_dumps(data.get("sensitive_paths", [])),
                json_dumps(data.get("env", {})),
                int(data.get("timeout_sec", 600)),
                str(data.get("repo_guidelines") or ""),
                json_dumps(data.get("review_checklist") or []),
                ts,
            ),
        )
        return self.get_repo(data["id"]) or data

    def get_repo(self, repo_id: str) -> Optional[Dict[str, Any]]:
        return self.fetchone("SELECT * FROM repos WHERE id = ?", (repo_id,))

    def list_repos(self) -> List[Dict[str, Any]]:
        return self.fetchall("SELECT * FROM repos ORDER BY id ASC")

    def update_repo(self, repo_id: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        ts = now_iso()
        self.execute(
            """
            UPDATE repos
               SET name = ?, local_path = ?, default_base_branch = ?,
                   verify_commands_json = ?, sensitive_paths_json = ?,
                   env_json = ?, timeout_sec = ?, repo_guidelines = ?,
                   review_checklist_json = ?, updated_at = ?
             WHERE id = ?
            """,
            (
                data["name"],
                data["local_path"],
                data["default_base_branch"],
                json_dumps(data.get("verify_commands", [])),
                json_dumps(data.get("sensitive_paths", [])),
                json_dumps(data.get("env", {})),
                int(data.get("timeout_sec", 600)),
                str(data.get("repo_guidelines") or ""),
                json_dumps(data.get("review_checklist") or []),
                ts,
                repo_id,
            ),
        )
        return self.get_repo(repo_id)

    def delete_repo(self, repo_id: str) -> None:
        self.execute("DELETE FROM repos WHERE id = ?", (repo_id,))

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def get_settings(self) -> Dict[str, Any]:
        rows = self.fetchall("SELECT key, value_json FROM settings")
        merged: Dict[str, Any] = {}
        stored = {row["key"]: json_loads(row["value_json"], {}) for row in rows}
        for key, default_value in DEFAULT_SETTINGS.items():
            merged[key] = stored.get(key, default_value)
        for key, value in stored.items():
            if key not in merged:
                merged[key] = value
        return merged

    def save_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        ts = now_iso()
        with self._write_lock:
            for key, value in settings.items():
                existing = self.fetchone("SELECT key FROM settings WHERE key = ?", (key,))
                if existing:
                    self.execute(
                        "UPDATE settings SET value_json = ?, updated_at = ? WHERE key = ?",
                        (json_dumps(value), ts, key),
                    )
                else:
                    self.execute(
                        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                        (key, json_dumps(value), ts),
                    )
        return self.get_settings()


def parse_profile_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "adapter_type": row["adapter_type"],
        "supported_stages": json_loads(row["supported_stages_json"], []),
        "config": json_loads(row["config_json"], {}),
        "enabled": bool(row["enabled"]),
        "updated_at": row["updated_at"],
    }


def parse_repo_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "local_path": row["local_path"],
        "default_base_branch": row["default_base_branch"],
        "verify_commands": json_loads(row["verify_commands_json"], []),
        "sensitive_paths": json_loads(row["sensitive_paths_json"], []),
        "env": json_loads(row["env_json"], {}),
        "timeout_sec": int(row.get("timeout_sec") or 600),
        "repo_guidelines": row.get("repo_guidelines") or "",
        "review_checklist": json_loads(row.get("review_checklist_json"), []) or [],
        "updated_at": row["updated_at"],
    }
