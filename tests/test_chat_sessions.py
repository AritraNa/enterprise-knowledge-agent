import unittest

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


if __name__ == "__main__":
    unittest.main()
