from access_fixtures import AuthenticatedTestCase
import unittest

from app.retrieval.employee_vector_store import EmployeeVectorStore


class _UnavailableEmbeddings:
    def embed_query(self, query: str) -> list[float]:
        raise ConnectionError("embedding service unavailable")


class _Result:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def data(self) -> list[dict]:
        return self._rows

    def single(self) -> dict | None:
        return self._rows[0] if self._rows else None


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


class EmployeeVectorStoreFallbackTests(AuthenticatedTestCase):
    def test_keyword_retrieval_survives_embedding_connection_failure(self):
        row = {
            "employee_id": "E-100",
            "department_id": "engineering",
            "department": "Engineering",
            "location": "Bengaluru",
            "job_title": "Backend Engineer",
            "salary": None,
            "salary_lpa": None,
            "skills": ["Python", "Neo4j"],
            "experience_years": 5.0,
            "content": (
                "Employee ID: E-100\nJob title: Backend Engineer\n"
                "Skills: Python, Neo4j"
            ),
            "score": 3.5,
        }
        session = _Session([row])
        store = EmployeeVectorStore.__new__(EmployeeVectorStore)
        store.driver = _Driver(session)
        store._embeddings = _UnavailableEmbeddings()

        results = store.search_with_scores("Python engineer", limit=5)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0].metadata["employee_id"], "E-100")
        self.assertEqual(results[0][1], 1.0)
        self.assertEqual(len(session.queries), 1)
        self.assertIn("fulltext.queryNodes", session.queries[0])

    def test_analytics_only_returns_salary_when_authorized(self):
        class _AnalyticsSession(_Session):
            def run(self, query: str, **parameters) -> _Result:
                self.queries.append(query)
                if "count(employee) AS total" in query:
                    return _Result([{"total": 3}])
                if "avg(employee.salary_lpa)" in query:
                    return _Result([{"label": "Engineering", "value": 12.5}])
                return _Result([{"label": "Engineering", "value": 3}])

        session = _AnalyticsSession([])
        store = EmployeeVectorStore.__new__(EmployeeVectorStore)
        store.driver = _Driver(session)

        public_result = store.analytics()
        authorized_result = store.analytics(include_salary=True)

        self.assertEqual(public_result["total_employees"], 3)
        self.assertEqual(public_result["salary_by_department"], [])
        self.assertEqual(
            authorized_result["salary_by_department"],
            [{"label": "Engineering", "value": 12.5}],
        )


if __name__ == "__main__":
    unittest.main()
