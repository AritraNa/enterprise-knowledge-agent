import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.workflows.chat_sessions import ChatSessionStore


class ChatSessionStoreTests(unittest.TestCase):
    def test_history_is_isolated_and_bounded(self):
        store = ChatSessionStore(max_turns=2, ttl_seconds=60, db_path=":memory:")
        store.add_turn("policies", "one", "q1", "a1")
        store.add_turn("policies", "one", "q2", "a2")
        store.add_turn("policies", "one", "q3", "a3")
        store.add_turn("policies", "two", "other", "answer")

        self.assertEqual(
            store.history("policies", "one"),
            [
                {"user": "q2", "assistant": "a2"},
                {"user": "q3", "assistant": "a3"},
            ],
        )
        self.assertEqual(
            store.history("policies", "two"),
            [{"user": "other", "assistant": "answer"}],
        )

    def test_clear_removes_only_selected_session(self):
        store = ChatSessionStore(max_turns=2, ttl_seconds=60, db_path=":memory:")
        store.add_turn("policies", "one", "q", "a")
        store.add_turn("employees", "one", "q", "a")

        self.assertTrue(store.clear("policies", "one"))
        self.assertEqual(store.history("policies", "one"), [])
        self.assertEqual(len(store.history("employees", "one")), 1)

    def test_turns_restore_citations_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            first = ChatSessionStore(db_path=path)
            first.add_turn(
                "policies", "one", "Question", "Answer [1]",
                response={
                    "citations": [
                        {
                            "citation_id": 1,
                            "source_document": "privacy.docx",
                            "section": "Customer Rights",
                            "page": None,
                        }
                    ],
                    "chart": None,
                },
            )
            first.close()
            second = ChatSessionStore(db_path=path)
            turns = second.turns("policies", "one")
            second.close()

        self.assertEqual(turns[0]["assistant"], "Answer [1]")
        self.assertEqual(turns[0]["citations"][0]["section"], "Customer Rights")
        self.assertEqual(turns[0]["chart"], None)

    def test_existing_session_database_gets_response_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            connection = sqlite3.connect(path)
            connection.execute(
                """CREATE TABLE chat_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    collection TEXT NOT NULL, session_id TEXT NOT NULL,
                    user_message TEXT NOT NULL, assistant_message TEXT NOT NULL,
                    created_at REAL NOT NULL, last_used_at REAL NOT NULL
                )"""
            )
            connection.commit()
            connection.close()
            store = ChatSessionStore(db_path=path)
            store.add_turn("policies", "one", "Question", "Answer")
            turns = store.turns("policies", "one")
            store.close()

        self.assertEqual(turns[0]["citations"], [])


if __name__ == "__main__":
    unittest.main()
