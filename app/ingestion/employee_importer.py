from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from app.graph.repository import IngestionJobRepository
from app.graph.repository import EmployeeRepository
from app.ingestion.excel_parser import parse_employees
from app.models.ingestion_job import IngestionJob
from app.security.access import current_access, require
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
        access = current_access.get()
        if access:
            require("manage_employees")
            resource_id = Path(path).stem.rsplit("--", 1)[-1]
            departments = {d["name"].casefold(): d for d in access.repository.departments(access.principal.org_id)}
            for employee, source in records:
                department = departments.get(employee.department_name.strip().casefold())
                if not department:
                    raise ValueError(f"Create department '{employee.department_name}' in Settings before importing")
                department_id = department["id"]
                employee.department_name = department["name"]
                if not access.principal.admin and department_id not in access.principal.departments:
                    raise ValueError("This spreadsheet includes departments outside your access")
                prefix = f"{access.principal.org_id}:{resource_id}:"
                employee.public_id = employee.id
                employee.id = prefix + employee.id
                employee.manager_id = prefix + (employee.manager_id if employee.manager_id.startswith("emp_") else "emp_" + employee.manager_id) if employee.manager_id else None
                employee.department_id = department_id
                employee.org_id = access.principal.org_id
                employee.resource_id = resource_id
                source.id = prefix + source.id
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
