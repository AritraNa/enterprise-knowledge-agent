import json
import os
import sqlite3
from pathlib import Path
from threading import RLock
from time import time
from typing import Any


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
        columns = {
            row["name"] for row in self._connection.execute("PRAGMA table_info(chat_turns)")
        }
        if "response_json" not in columns:
            self._connection.execute("ALTER TABLE chat_turns ADD COLUMN response_json TEXT")
        self._connection.commit()

    def history(self, collection: str, session_id: str) -> list[dict[str, str]]:
        return [
            {"user": turn["user"], "assistant": turn["assistant"]}
            for turn in self.turns(collection, session_id)
        ]

    def turns(self, collection: str, session_id: str) -> list[dict[str, Any]]:
        """Return answer presentation data alongside conversation text."""
        with self._lock:
            self._prune()
            now = time()
            rows = self._connection.execute(
                """
                SELECT id, user_message, assistant_message, response_json FROM chat_turns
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
                response = json.loads(row["response_json"]) if row["response_json"] else {}
                turns.append(
                    {
                        "user": row["user_message"],
                        "assistant": row["assistant_message"],
                        "citations": response.get("citations", []),
                        "chart": response.get("chart"),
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
        with self._lock:
            self._prune()
            now = time()
            self._connection.execute(
                """INSERT INTO chat_turns(
                    collection, session_id, user_message, assistant_message,
                    created_at, last_used_at, response_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    collection, session_id, user_message, assistant_message,
                    now, now, json.dumps(response) if response is not None else None,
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
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM chat_turns WHERE collection = ? AND session_id = ?",
                (collection, session_id),
            )
            self._connection.commit()
            return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _prune(self) -> None:
        self._connection.execute(
            "DELETE FROM chat_turns WHERE last_used_at < ?",
            (time() - self.ttl_seconds,),
        )
        self._connection.commit()
