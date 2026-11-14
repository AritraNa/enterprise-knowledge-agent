import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ingestion.employee_importer import EmployeeImporter
from app.models.employee import Employee
from app.models.source_record import SourceRecord


class _Repository:
    def __init__(self):
        self.imports = []

    def import_batch(self, records, job, search_rows):
        self.imports.append((records, job, search_rows))


class _JobRepository:
    def __init__(self):
        self.jobs = []

    def create(self, job):
        self.jobs.append(job.model_copy(deep=True))


class _FailingEmbeddings:
    def embed_documents(self, texts):
        raise ConnectionError("embedding unavailable")


class _VectorStore:
    embeddings = _FailingEmbeddings()


class EmployeeImporterTests(unittest.TestCase):
    def test_embedding_failure_does_not_write_partial_employee_graph(self):
        repository = _Repository()
        jobs = _JobRepository()
        employee = Employee(
            id="emp_1",
            employee_id="1",
            name="One",
            department_id="dept_it",
            department_name="IT",
        )
        source = SourceRecord(
            id="source-1", source_file="employees.xlsx", sheet_name="Employees", row_number=2
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "employees.xlsx"
            path.write_bytes(b"fixture")
            with patch(
                "app.ingestion.employee_importer.parse_employees",
                return_value=[(employee, source)],
            ):
                with self.assertRaises(ConnectionError):
                    EmployeeImporter(repository, jobs, _VectorStore()).import_file(
                        str(path)
                    )

        self.assertEqual(repository.imports, [])
        self.assertEqual(len(jobs.jobs), 1)
        self.assertEqual(jobs.jobs[0].status, "FAILED")


if __name__ == "__main__":
    unittest.main()
