from access_fixtures import AuthenticatedTestCase
import tempfile
import unittest
from pathlib import Path

from app.agents.actions import AgentActionStore
from app.observability.metrics import MetricsStore
from app.workflows.chat_sessions import ChatSessionStore


class PersistentOperationsTests(AuthenticatedTestCase):
    def test_chat_history_survives_store_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            first = ChatSessionStore(db_path=path)
            first.add_turn("policies", "session", "Question", "Answer")
            first.close()
            second = ChatSessionStore(db_path=path)
            history = second.history("policies", "session")
            second.close()

        self.assertEqual(history, [{"user": "Question", "assistant": "Answer"}])

    def test_metrics_are_aggregated(self):
        store = MetricsStore(":memory:")
        store.record(route="/health", method="GET", status_code=200, duration_ms=12)
        store.record(route="/ask", method="POST", status_code=500, duration_ms=30)

        summary = store.summary(24)

        self.assertEqual(summary["requests"], 2)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(len(summary["routes"]), 2)

    def test_sensitive_agent_action_requires_approval(self):
        store = AgentActionStore(":memory:")
        action = store.create(
            "delete_policy_upload", {"upload_id": "abc123"}, "agent"
        )

        self.assertEqual(action["status"], "pending_approval")
        approved = store.approve(action["id"], "administrator")
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["approved_by"], "administrator")


if __name__ == "__main__":
    unittest.main()
