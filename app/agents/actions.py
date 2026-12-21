from app.security.access import scope_key, principal, source_dependencies, dependencies_readable

import json
import os
import sqlite3
from pathlib import Path
from threading import RLock
from time import time
from uuid import uuid4


READ_ONLY_TOOLS = {
    "search_policies",
    "search_employees",
    "list_policy_uploads",
    "compare_policy_versions",
}
APPROVAL_REQUIRED_TOOLS = {"delete_policy_upload"}
ALLOWED_TOOLS = READ_ONLY_TOOLS | APPROVAL_REQUIRED_TOOLS

AGENT_TOOL_SCHEMAS = [
    {
        "name": "search_policies",
        "description": "Search indexed company documents and return cited evidence.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_employees",
        "description": "Search non-sensitive employee directory information.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_policy_uploads",
        "description": "List uploaded knowledge documents and their upload IDs.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "compare_policy_versions",
        "description": "Compare two uploaded documents clause by clause.",
        "parameters": {
            "type": "object",
            "properties": {
                "older_upload_id": {"type": "string"},
                "newer_upload_id": {"type": "string"},
                "include_unchanged": {"type": "boolean"},
            },
            "required": ["older_upload_id", "newer_upload_id"],
        },
    },
    {
        "name": "delete_policy_upload",
        "description": "Delete one uploaded document and its graph records. Requires human approval.",
        "parameters": {
            "type": "object",
            "properties": {"upload_id": {"type": "string"}},
            "required": ["upload_id"],
        },
    },
]


class AgentActionStore:
    """Durable action queue and audit trail for allowlisted agent tools."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = str(
            db_path or os.getenv("APP_STATE_DB_PATH", "data/state/agent.db")
        )
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(
            self.db_path, check_same_thread=False, timeout=30
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA busy_timeout=30000")
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS agent_actions (
                id TEXT PRIMARY KEY,
                tool TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_by TEXT,
                approved_by TEXT,
                result_json TEXT,
                error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )"""
        )
        self._connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in self._connection.execute("PRAGMA table_info(agent_actions)")}
        if "owner_scope" not in columns:
            self._connection.execute("ALTER TABLE agent_actions ADD COLUMN owner_scope TEXT")
        if "sources_json" not in columns:
            self._connection.execute("ALTER TABLE agent_actions ADD COLUMN sources_json TEXT")
        self._connection.commit()

    def create(self, tool: str, arguments: dict, requested_by: str | None) -> dict:
        if tool not in ALLOWED_TOOLS:
            raise ValueError(f"Unsupported agent tool: {tool}")
        action_id = uuid4().hex
        now = time()
        status = "pending_approval" if tool in APPROVAL_REQUIRED_TOOLS else "approved"
        with self._lock:
            self._connection.execute(
                "INSERT INTO agent_actions VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?)",
                (
                    action_id, tool, json.dumps(arguments), status,
                    principal().user_id, now, now, scope_key(), "[]",
                ),
            )
            self._connection.commit()
        return self.get(action_id)

    def get(self, action_id: str) -> dict:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM agent_actions WHERE id = ? AND owner_scope = ?", (action_id, scope_key())
            ).fetchone()
        if row is None or not dependencies_readable(json.loads(row["sources_json"]) if row["sources_json"] is not None else None):
            raise KeyError(action_id)
        return self._decode(row)

    def list(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM agent_actions WHERE owner_scope = ? ORDER BY created_at DESC LIMIT ?",
                (scope_key(), max(1, min(limit, 500))),
            ).fetchall()
        return [self._decode(row) for row in rows if dependencies_readable(json.loads(row["sources_json"]) if row["sources_json"] is not None else None)]

    def approve(self, action_id: str, approved_by: str) -> dict:
        with self._lock:
            cursor = self._connection.execute(
                """UPDATE agent_actions SET status = 'approved', approved_by = ?,
                    updated_at = ? WHERE id = ? AND owner_scope = ? AND status = 'pending_approval'""",
                (principal().user_id, time(), action_id, scope_key()),
            )
            self._connection.commit()
        if cursor.rowcount != 1:
            action = self.get(action_id)
            raise ValueError(f"Action cannot be approved from status {action['status']}")
        return self.get(action_id)

    def complete(self, action_id: str, result: object) -> dict:
        return self._finish(action_id, "completed", result_json=json.dumps(result, default=str))

    def fail(self, action_id: str, error: str) -> dict:
        return self._finish(action_id, "failed", error=error)

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _finish(
        self,
        action_id: str,
        status: str,
        *,
        result_json: str | None = None,
        error: str | None = None,
    ) -> dict:
        with self._lock:
            self._connection.execute(
                """UPDATE agent_actions SET status = ?, result_json = ?, error = ?,
                    updated_at = ?, sources_json = ? WHERE id = ? AND owner_scope = ?""",
                (status, result_json, error, time(), json.dumps(source_dependencies()), action_id, scope_key()),
            )
            self._connection.commit()
        return self.get(action_id)

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict:
        item = dict(row)
        item.pop("sources_json", None)
        item["arguments"] = json.loads(item.pop("arguments_json"))
        raw_result = item.pop("result_json")
        item["result"] = json.loads(raw_result) if raw_result else None
        return item
