from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from app.graph.repository import IngestionJobRepository
from app.graph.repository import EmployeeRepository
from app.ingestion.excel_parser import parse_employees
from app.models.ingestion_job import IngestionJob
from app.retrieval.employee_vector_store import EmployeeVectorStore, employee_to_document


class EmployeeImporter:
    def __init__(
        self,
        repository: EmployeeRepository,
        job_repository: IngestionJobRepository,
        vector_store: EmployeeVectorStore | None = None,
    ):
        self.repository = repository
        self.job_repository = job_repository
        self.vector_store = vector_store

    def import_file(self, path: str):
        job = IngestionJob(
            id=f"job_{uuid4()}",
            source_file=path,
            source_hash=sha256(Path(path).read_bytes()).hexdigest(),
            status="RUNNING",
            started_at=datetime.now(timezone.utc),
        )

        records = parse_employees(path)
        search_rows: dict[str, tuple[str, list[float]]] = {}
        try:
            if self.vector_store and records:
                employees = [employee for employee, _ in records]
                documents = [employee_to_document(employee) for employee in employees]
                vectors = self.vector_store.embeddings.embed_documents(
                    [document.page_content for document in documents]
                )
                search_rows = {
                    employee.id: (document.page_content, vector)
                    for employee, document, vector in zip(
                        employees, documents, vectors, strict=True
                    )
                }

            job.status = "COMPLETED"
            job.completed_at = datetime.now(timezone.utc)
            self.repository.import_batch(records, job, search_rows)
        except Exception:
            # The employee graph transaction is atomic. Persist only the failed
            # job audit record when validation, embedding, or graph writing fails.
            job.status = "FAILED"
            job.completed_at = datetime.now(timezone.utc)
            try:
                self.job_repository.create(job)
            except Exception:
                # Preserve the original ingestion failure; job auditing must not
                # hide the cause that prevented the import.
                pass
            raise

        return len(records)
