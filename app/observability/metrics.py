from app.security.access import current_access, principal

import os
import sqlite3
from pathlib import Path
from threading import RLock
from time import time


class MetricsStore:
    """Persist request and RAG latency metrics without storing prompt content."""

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
            """CREATE TABLE IF NOT EXISTS performance_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                route TEXT NOT NULL,
                method TEXT NOT NULL,
                status_code INTEGER NOT NULL,
                duration_ms REAL NOT NULL,
                ttft_ms REAL,
                evidence_count INTEGER,
                error_type TEXT
            )"""
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS performance_event_time "
            "ON performance_events(created_at DESC)"
        )
        self._connection.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in self._connection.execute("PRAGMA table_info(performance_events)")}
        if "org_id" not in columns:
            self._connection.execute("ALTER TABLE performance_events ADD COLUMN org_id TEXT")
        self._connection.commit()

    def record(
        self,
        *,
        route: str,
        method: str,
        status_code: int,
        duration_ms: float,
        ttft_ms: float | None = None,
        evidence_count: int | None = None,
        error_type: str | None = None,
    ) -> None:
        with self._lock:
            self._connection.execute(
                """INSERT INTO performance_events(
                    created_at, route, method, status_code, duration_ms,
                    ttft_ms, evidence_count, error_type, org_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    time(), route, method, status_code, round(duration_ms, 3),
                    ttft_ms, evidence_count, error_type,
                    principal().org_id if current_access.get() else None,
                ),
            )
            self._connection.commit()

    def recent(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM performance_events WHERE org_id = ? ORDER BY id DESC LIMIT ?",
                (principal().org_id, max(1, min(limit, 1000))),
            ).fetchall()
            return [dict(row) for row in rows]

    def summary(self, hours: int = 24) -> dict:
        since = time() - (max(1, min(hours, 24 * 90)) * 3600)
        with self._lock:
            row = self._connection.execute(
                """SELECT COUNT(*) AS requests,
                    SUM(CASE WHEN status_code >= 500 THEN 1 ELSE 0 END) AS errors,
                    AVG(duration_ms) AS average_duration_ms,
                    AVG(ttft_ms) AS average_ttft_ms,
                    MAX(duration_ms) AS maximum_duration_ms
                FROM performance_events WHERE created_at >= ? AND org_id = ?""",
                (since, principal().org_id),
            ).fetchone()
            routes = self._connection.execute(
                """SELECT route, COUNT(*) AS requests,
                    AVG(duration_ms) AS average_duration_ms,
                    SUM(CASE WHEN status_code >= 500 THEN 1 ELSE 0 END) AS errors
                FROM performance_events WHERE created_at >= ? AND org_id = ?
                GROUP BY route ORDER BY requests DESC""",
                (since, principal().org_id),
            ).fetchall()
        result = dict(row) if row else {}
        for key in (
            "requests",
            "errors",
            "average_duration_ms",
            "average_ttft_ms",
            "maximum_duration_ms",
        ):
            if result.get(key) is None:
                result[key] = 0
        result["hours"] = hours
        result["routes"] = [dict(route) for route in routes]
        return result

    def close(self) -> None:
        with self._lock:
            self._connection.close()
