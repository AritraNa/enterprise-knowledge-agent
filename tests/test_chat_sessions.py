from access_fixtures import AuthenticatedTestCase
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.workflows.chat_sessions import ChatSessionStore


class ChatSessionStoreTests(AuthenticatedTestCase):
    def test_document_survives_restart_and_is_removed_with_chat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "state.db"
            upload = root / "proposal.pdf"
            upload.write_bytes(b"proposal")
            first = ChatSessionStore(db_path=path)
            first.set_document("compliance", "session-one", upload, "proposal.pdf")
            first.add_turn(
                "compliance", "session-one", "What changed?", "The proposal changed.",
                response={"document_name": "proposal.pdf", "citations": []},
            )
            first.close()

            second = ChatSessionStore(db_path=path)
            document = second.document("compliance", "session-one")
            turns = second.turns("compliance", "session-one")
            cleared = second.clear("compliance", "session-one")
            second.close()

            self.assertEqual(document["original_name"], "proposal.pdf")
            self.assertEqual(turns[0]["document_name"], "proposal.pdf")
            self.assertTrue(cleared)
            self.assertFalse(upload.exists())

    def test_replacing_document_removes_previous_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first_upload = root / "first.pdf"
            second_upload = root / "second.pdf"
            first_upload.write_bytes(b"first")
            second_upload.write_bytes(b"second")
            store = ChatSessionStore(db_path=root / "state.db")
            store.set_document("compliance", "session-one", first_upload, "first.pdf")
            store.set_document("compliance", "session-one", second_upload, "second.pdf")
            document = store.document("compliance", "session-one")
            store.close()

            self.assertFalse(first_upload.exists())
            self.assertTrue(second_upload.exists())
            self.assertEqual(document["original_name"], "second.pdf")

    def test_expired_document_is_pruned_with_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            upload = root / "proposal.pdf"
            upload.write_bytes(b"proposal")
            store = ChatSessionStore(db_path=root / "state.db", ttl_seconds=1)
            with patch("app.workflows.chat_sessions.time", return_value=1000):
                store.set_document("compliance", "session-one", upload, "proposal.pdf")
            with patch("app.workflows.chat_sessions.time", return_value=1002):
                document = store.document("compliance", "session-one")
            store.close()

            self.assertIsNone(document)
            self.assertFalse(upload.exists())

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
