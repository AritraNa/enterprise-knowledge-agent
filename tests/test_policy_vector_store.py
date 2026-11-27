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


class _FixedDocumentEmbeddings:
    def embed_documents(self, texts):
        return [[0.1] for _ in texts]


class _WriteResult:
    def consume(self):
        return None


class _WriteSession:
    def __init__(self):
        self.queries: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute_write(self, callback):
        callback(self)

    def run(self, query, **parameters):
        self.queries.append(query)
        return _WriteResult()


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

    def test_reindex_clears_old_chunks_before_writing_same_hash(self):
        session = _WriteSession()
        store = PolicyVectorStore.__new__(PolicyVectorStore)
        store.driver = _Driver(session)
        store._embeddings = _FixedDocumentEmbeddings()
        document = Document(
            page_content="Customer Rights\nRight to Access",
            metadata={
                "source_document": "privacy.docx",
                "source_id": "privacy.docx",
                "source_path": "/tmp/privacy.docx",
                "page": 0,
                "section": "Customer Rights",
                "start_index": 0,
                "chunk_number": 1,
            },
        )

        store.replace_source([document], source_hash="abc123")

        self.assertEqual(len(session.queries), 4)
        self.assertIn("MERGE (document:PolicyDocument", session.queries[0])
        self.assertIn("DETACH DELETE chunk", session.queries[1])
        self.assertIn("MERGE (chunk:PolicyChunk", session.queries[2])


if __name__ == "__main__":
    unittest.main()
