from app.security.access import scope_key, source_dependencies, dependencies_readable

import json
import logging
import os
import sqlite3
from pathlib import Path
from threading import RLock
from time import time
from typing import Any

logger = logging.getLogger(__name__)


class ChatSessionStore:
    """Bounded SQLite-backed conversation memory shared across API workers."""

    def __init__(
        self,
        *,
        max_turns: int | None = None,
        ttl_seconds: int | None = None,
        db_path: str | Path | None = None,
    ) -> None:
        self.max_turns = max_turns or int(os.getenv("CHAT_SESSION_MAX_TURNS", "6"))
        self.ttl_seconds = ttl_seconds or int(
            os.getenv("CHAT_SESSION_TTL_SECONDS", "3600")
        )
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
            """
            CREATE TABLE IF NOT EXISTS chat_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                collection TEXT NOT NULL,
                session_id TEXT NOT NULL,
                user_message TEXT NOT NULL,
                assistant_message TEXT NOT NULL,
                created_at REAL NOT NULL,
                last_used_at REAL NOT NULL
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS chat_turn_lookup "
            "ON chat_turns(collection, session_id, id)"
        )
        self._connection.execute(
            """CREATE TABLE IF NOT EXISTS session_documents (
                collection TEXT NOT NULL,
                session_id TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                original_name TEXT NOT NULL,
                last_used_at REAL NOT NULL,
                PRIMARY KEY (collection, session_id)
            )"""
        )
        self._connection.execute("BEGIN IMMEDIATE")
        columns = {
            row["name"] for row in self._connection.execute("PRAGMA table_info(chat_turns)")
        }
        if "response_json" not in columns:
            self._connection.execute("ALTER TABLE chat_turns ADD COLUMN response_json TEXT")
        if "sources_json" not in columns:
            self._connection.execute("ALTER TABLE chat_turns ADD COLUMN sources_json TEXT")
        self._connection.commit()

    def history(self, collection: str, session_id: str) -> list[dict[str, str]]:
        return [
            {"user": turn["user"], "assistant": turn["assistant"]}
            for turn in self.turns(collection, session_id)
        ]

    def turns(self, collection: str, session_id: str) -> list[dict[str, Any]]:
        """Return answer presentation data alongside conversation text."""
        collection = scope_key() + ":" + collection
        with self._lock:
            self._prune()
            now = time()
            rows = self._connection.execute(
                """
                SELECT id, user_message, assistant_message, response_json, sources_json FROM chat_turns
                WHERE collection = ? AND session_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (collection, session_id, self.max_turns),
            ).fetchall()
            if rows:
                self._connection.execute(
                    "UPDATE chat_turns SET last_used_at = ? "
                    "WHERE collection = ? AND session_id = ?",
                    (now, collection, session_id),
                )
                self._connection.commit()
            turns = []
            for row in reversed(rows):
                sources = json.loads(row["sources_json"]) if row["sources_json"] is not None else None
                if not dependencies_readable(sources):
                    continue
                response = json.loads(row["response_json"]) if row["response_json"] else {}
                turns.append(
                    {
                        "user": row["user_message"],
                        "assistant": row["assistant_message"],
                        "citations": response.get("citations", []),
                        "chart": response.get("chart"),
                        "document_name": response.get("document_name"),
                    }
                )
            return turns

    def add_turn(
        self,
        collection: str,
        session_id: str,
        user_message: str,
        assistant_message: str,
        response: dict[str, Any] | None = None,
    ) -> None:
        collection = scope_key() + ":" + collection
        with self._lock:
            self._prune()
            now = time()
            self._connection.execute(
                """INSERT INTO chat_turns(
                    collection, session_id, user_message, assistant_message,
                    created_at, last_used_at, response_json, sources_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    collection, session_id, user_message, assistant_message,
                    now, now, json.dumps(response) if response is not None else None,
                    json.dumps(source_dependencies()),
                ),
            )
            self._connection.execute(
                """DELETE FROM chat_turns
                WHERE collection = ? AND session_id = ? AND id NOT IN (
                    SELECT id FROM chat_turns
                    WHERE collection = ? AND session_id = ?
                    ORDER BY id DESC LIMIT ?
                )""",
                (collection, session_id, collection, session_id, self.max_turns),
            )
            self._connection.commit()

    def clear(self, collection: str, session_id: str) -> bool:
        collection = scope_key() + ":" + collection
        with self._lock:
            document = self._connection.execute(
                "SELECT stored_path FROM session_documents "
                "WHERE collection = ? AND session_id = ?",
                (collection, session_id),
            ).fetchone()
            cursor = self._connection.execute(
                "DELETE FROM chat_turns WHERE collection = ? AND session_id = ?",
                (collection, session_id),
            )
            self._connection.execute(
                "DELETE FROM session_documents WHERE collection = ? AND session_id = ?",
                (collection, session_id),
            )
            self._connection.commit()
            if document:
                self._remove_document(Path(document["stored_path"]))
            return cursor.rowcount > 0 or document is not None

    def document(self, collection: str, session_id: str) -> dict[str, str] | None:
        """Return the retained upload, refreshing its session lifetime."""
        collection = scope_key() + ":" + collection
        with self._lock:
            self._prune()
            row = self._connection.execute(
                "SELECT stored_path, original_name FROM session_documents "
                "WHERE collection = ? AND session_id = ?",
                (collection, session_id),
            ).fetchone()
            if not row:
                return None
            path = Path(row["stored_path"])
            if not path.is_file():
                self._connection.execute(
                    "DELETE FROM session_documents WHERE collection = ? AND session_id = ?",
                    (collection, session_id),
                )
                self._connection.commit()
                return None
            self._connection.execute(
                "UPDATE session_documents SET last_used_at = ? "
                "WHERE collection = ? AND session_id = ?",
                (time(), collection, session_id),
            )
            self._connection.commit()
            return {"stored_path": str(path), "original_name": row["original_name"]}

    def set_document(
        self, collection: str, session_id: str, stored_path: Path, original_name: str
    ) -> None:
        """Attach a successfully extracted upload to a session."""
        collection = scope_key() + ":" + collection
        with self._lock:
            self._prune()
            previous = self._connection.execute(
                "SELECT stored_path FROM session_documents "
                "WHERE collection = ? AND session_id = ?",
                (collection, session_id),
            ).fetchone()
            self._connection.execute(
                """INSERT INTO session_documents(
                    collection, session_id, stored_path, original_name, last_used_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(collection, session_id) DO UPDATE SET
                    stored_path = excluded.stored_path,
                    original_name = excluded.original_name,
                    last_used_at = excluded.last_used_at""",
                (collection, session_id, str(stored_path.resolve()), original_name, time()),
            )
            self._connection.commit()
            if previous and previous["stored_path"] != str(stored_path.resolve()):
                self._remove_document(Path(previous["stored_path"]))

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _prune(self) -> None:
        expired = self._connection.execute(
            "SELECT stored_path FROM session_documents WHERE last_used_at < ?",
            (time() - self.ttl_seconds,),
        ).fetchall()
        self._connection.execute(
            "DELETE FROM session_documents WHERE last_used_at < ?",
            (time() - self.ttl_seconds,),
        )
        self._connection.execute(
            "DELETE FROM chat_turns WHERE last_used_at < ?",
            (time() - self.ttl_seconds,),
        )
        self._connection.commit()
        for row in expired:
            self._remove_document(Path(row["stored_path"]))

    @staticmethod
    def _remove_document(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Unable to remove expired chat document %s", path)
