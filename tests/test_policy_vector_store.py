import unittest

from langchain_core.documents import Document

from app.retrieval.policy_vector_store import PolicyVectorStore


class _UnavailableEmbeddings:
    def embed_query(self, query: str) -> list[float]:
        raise ConnectionError("embedding service unavailable")


class _Result:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def data(self) -> list[dict]:
        return self._rows


class _Session:
    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.queries: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def run(self, query: str, **parameters) -> _Result:
        self.queries.append(query)
        return _Result(self.rows)


class _Driver:
    def __init__(self, session: _Session):
        self._session = session

    def session(self) -> _Session:
        return self._session


class _UnavailableDocumentEmbeddings:
    def embed_documents(self, texts):
        raise ConnectionError("embedding service unavailable")


class _SessionMustNotOpen:
    def __enter__(self):
        raise AssertionError("Graph mutation must not start before embeddings succeed")


class _DriverMustNotOpen:
    def session(self):
        return _SessionMustNotOpen()


class PolicyVectorStoreFallbackTests(unittest.TestCase):
    def test_keyword_retrieval_survives_embedding_connection_failure(self):
        row = {
            "id": "hunter-service-schedule",
            "content": "Third service: 10,000 km or 12 months, whichever is earlier.",
            "source_document": "Hunter 350 Owner's Manual",
            "source_id": "hunter-manual",
            "source_path": "hunter.pdf",
            "page": 82,
            "section": "Maintenance schedule",
            "start_index": 0,
            "chunk_number": 1,
            "policy_type": "Manual",
            "owner_department": None,
            "effective_date": None,
            "version": "1",
            "status": "active",
            "score": 4.2,
        }
        session = _Session([row])
        store = PolicyVectorStore.__new__(PolicyVectorStore)
        store.driver = _Driver(session)
        store._embeddings = _UnavailableEmbeddings()

        results = store.search_with_scores("Hunter third service", limit=5)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0].metadata["page"], 82)
        self.assertEqual(results[0][1], 1.0)
        self.assertEqual(len(session.queries), 1)
        self.assertIn("fulltext.queryNodes", session.queries[0])

    def test_failed_embedding_does_not_create_or_supersede_document(self):
        store = PolicyVectorStore.__new__(PolicyVectorStore)
        store.driver = _DriverMustNotOpen()
        store._embeddings = _UnavailableDocumentEmbeddings()
        document = Document(
            page_content="Policy text",
            metadata={
                "source_document": "policy.txt",
                "source_id": "policy.txt",
                "source_path": "/tmp/policy.txt",
                "page": 1,
                "section": "Policy",
                "start_index": 0,
                "chunk_number": 1,
            },
        )

        with self.assertRaises(ConnectionError):
            store.replace_source([document], source_hash="abc123")


if __name__ == "__main__":
    unittest.main()
