"""Persistent records for templates, generated drafts, and reviewer feedback."""

from app.security.access import scope_key, can_read, require_resource, source_dependencies, dependencies_readable

import json
import os
import sqlite3
from pathlib import Path
from threading import RLock
from time import time
from uuid import uuid4


class DraftStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = str(db_path or os.getenv("APP_STATE_DB_PATH", "data/state/agent.db"))
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA busy_timeout=30000")
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS draft_templates (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, stored_path TEXT NOT NULL,
                fields_json TEXT NOT NULL, created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS generated_drafts (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, template_id TEXT,
                query_text TEXT NOT NULL, body TEXT NOT NULL, citations_json TEXT NOT NULL,
                needs_review INTEGER NOT NULL, stored_path TEXT, created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS draft_feedback (
                id TEXT PRIMARY KEY, draft_id TEXT NOT NULL, correction TEXT NOT NULL,
                reason TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL,
                approved_at REAL,
                FOREIGN KEY (draft_id) REFERENCES generated_drafts(id)
            );
            """
        )

        self._connection.execute("BEGIN IMMEDIATE")
        for table in ("generated_drafts", "draft_feedback"):
            columns = {row["name"] for row in self._connection.execute(f"PRAGMA table_info({table})")}
            if "owner_scope" not in columns:
                self._connection.execute(f"ALTER TABLE {table} ADD COLUMN owner_scope TEXT")
            if table == "generated_drafts" and "sources_json" not in columns:
                self._connection.execute("ALTER TABLE generated_drafts ADD COLUMN sources_json TEXT")
        self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def add_template(self, name: str, path: Path, fields: list[str]) -> dict:
        resource_id = path.stem.rsplit("--", 1)[-1]
        require_resource(resource_id)
        record = {"id": resource_id, "name": name, "stored_path": str(path), "fields": fields}
        with self._lock:
            self._connection.execute(
                "INSERT INTO draft_templates VALUES (?, ?, ?, ?, ?)",
                (record["id"], name, str(path), json.dumps(fields), time()),
            )
            self._connection.commit()
        return record

    def templates(self) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM draft_templates ORDER BY created_at DESC"
            ).fetchall()
        return [self._template(row) for row in rows if can_read(Path(row["stored_path"]).stem.rsplit("--", 1)[-1])]

    def template(self, template_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM draft_templates WHERE id = ?", (template_id,)
            ).fetchone()
        return self._template(row) if row and can_read(Path(row["stored_path"]).stem.rsplit("--", 1)[-1]) else None

    @staticmethod
    def _template(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "name": row["name"], "stored_path": row["stored_path"],
                "fields": json.loads(row["fields_json"])}

    def add_draft(
        self, *, kind: str, template_id: str | None, query_text: str,
        body: str, citations: list[dict], needs_review: bool,
        stored_path: Path | None = None, draft_id: str | None = None,
    ) -> dict:
        record = {
            "id": draft_id or uuid4().hex, "kind": kind, "template_id": template_id,
            "query_text": query_text, "body": body, "citations": citations,
            "sources": source_dependencies(),
            "needs_review": needs_review, "stored_path": str(stored_path) if stored_path else None,
        }
        with self._lock:
            self._connection.execute(
                "INSERT INTO generated_drafts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (record["id"], kind, template_id, query_text, body,
                 json.dumps(citations), int(needs_review), record["stored_path"], time(), scope_key(), json.dumps(record["sources"])),
            )
            self._connection.commit()
        return record

    def draft(self, draft_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM generated_drafts WHERE id = ? AND owner_scope = ?", (draft_id, scope_key())
            ).fetchone()
        if not row:
            return None
        sources = json.loads(row["sources_json"]) if row["sources_json"] is not None else None
        if not dependencies_readable(sources):
            return None
        return {"sources": sources, "id": row["id"], "kind": row["kind"], "template_id": row["template_id"],
                "query_text": row["query_text"], "body": row["body"],
                "citations": json.loads(row["citations_json"]),
                "needs_review": bool(row["needs_review"]), "stored_path": row["stored_path"]}

    def add_feedback(self, draft_id: str, correction: str, reason: str) -> dict:
        if self.draft(draft_id) is None:
            raise KeyError("Draft not found")
        feedback_id = uuid4().hex
        with self._lock:
            self._connection.execute(
                "INSERT INTO draft_feedback(id, draft_id, correction, reason, status, created_at, owner_scope) "
                "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                (feedback_id, draft_id, correction, reason, time(), scope_key()),
            )
            self._connection.commit()
        return self.feedback(feedback_id)

    def feedback(self, feedback_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM draft_feedback WHERE id = ? AND owner_scope = ?", (feedback_id, scope_key())
            ).fetchone()
        return dict(row) if row and self.draft(row["draft_id"]) is not None else None

    def feedback_list(self, status: str | None = None) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM draft_feedback WHERE (? IS NULL OR status = ?) AND owner_scope = ? "
                "ORDER BY created_at DESC", (status, status, scope_key())
            ).fetchall()
        return [dict(row) for row in rows if self.draft(row["draft_id"]) is not None]

    def approve_feedback(self, feedback_id: str) -> dict:
        if self.feedback(feedback_id) is None:
            raise KeyError("Feedback not found")
        with self._lock:
            self._connection.execute(
                "UPDATE draft_feedback SET status = 'approved', approved_at = ? "
                "WHERE id = ? AND owner_scope = ? AND status = 'pending'", (time(), feedback_id, scope_key())
            )
            self._connection.commit()
        return self.feedback(feedback_id)
