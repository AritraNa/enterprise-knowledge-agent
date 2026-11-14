import unittest
from datetime import UTC, datetime

from app.graph.repository import EmployeeRepository
from app.models.employee import Employee
from app.models.ingestion_job import IngestionJob
from app.models.source_record import SourceRecord


class _Result:
    def consume(self):
        return None


class _Transaction:
    def __init__(self):
        self.queries = []

    def run(self, query, **parameters):
        self.queries.append((query, parameters))
        return _Result()


class _Session:
    def __init__(self, transaction):
        self.transaction = transaction
        self.write_calls = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute_write(self, callback):
        self.write_calls += 1
        return callback(self.transaction)


class _Driver:
    def __init__(self):
        self.transaction = _Transaction()
        self.session_instance = _Session(self.transaction)

    def session(self):
        return self.session_instance


class EmployeeRepositoryTests(unittest.TestCase):
    def test_batch_import_replaces_current_relationships_in_one_transaction(self):
        driver = _Driver()
        repository = EmployeeRepository(driver)
        employee = Employee(
            id="emp_1",
            employee_id="1",
            name="One",
            department_id="dept_finance",
            department_name="Finance",
            skills=["Python"],
        )
        source = SourceRecord(
            id="source-1", source_file="employees.xlsx", sheet_name="Employees", row_number=2
        )
        job = IngestionJob(
            id="job-1",
            source_file="employees.xlsx",
            source_hash="hash",
            status="COMPLETED",
            started_at=datetime.now(UTC),
            completed_at=datetime.now(UTC),
        )

        repository.import_batch([(employee, source)], job)

        self.assertEqual(driver.session_instance.write_calls, 1)
        combined_queries = "\n".join(query for query, _ in driver.transaction.queries)
        self.assertIn("DELETE old_department", combined_queries)
        self.assertIn("DELETE old_skill", combined_queries)
        self.assertIn("DELETE relationship", combined_queries)


if __name__ == "__main__":
    unittest.main()
