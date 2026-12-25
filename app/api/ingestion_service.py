"""Index uploaded policy and employee sources."""
from hashlib import sha256
from pathlib import Path
from app.api.resources import services
from app.api.uploads import uploads
from app.graph.neo4j_client import Neo4jStore
from app.graph.repository import EmployeeRepository, IngestionJobRepository
from app.ingestion.document_importer import KnowledgeDocumentImporter
from app.ingestion.employee_importer import EmployeeImporter
from app.security.access import principal


class IngestionService:
    def policy(
        self,
        path: Path,
        source_name: str,
        policy_type: str | None = None,
        owner_department: str | None = None,
        effective_date: str | None = None,
        version: str | None = None,
    ) -> int:
        chunks = KnowledgeDocumentImporter().load(path, source_name=source_name)
        source_hash = sha256(path.read_bytes()).hexdigest()
        services._policy_vector_store.replace_source(
            chunks,
            source_hash=source_hash,
            resource_id=uploads.upload_id(path),
            org_id=principal().org_id,
            policy_type=policy_type or self.infer_policy_type(source_name),
            owner_department=owner_department,
            effective_date=effective_date,
            version=version,
        )
        return len(chunks)


    def infer_policy_type(self, filename: str) -> str:
        name = filename.casefold()
        for keyword, policy_type in {
            "travel": "Finance",
            "expense": "Finance",
            "hr": "HR",
            "leave": "HR",
            "cyber": "IT",
            "security": "IT",
            "procurement": "Procurement",
        }.items():
            if keyword in name:
                return policy_type
        return "General"


    def employees(self, path: Path) -> int:
        store = Neo4jStore()
        try:
            store.verify()
            store.init_schema()
            importer = EmployeeImporter(
                EmployeeRepository(store.driver),
                IngestionJobRepository(store.driver),
                services._employee_vector_store,
            )
            return importer.import_file(str(path))
        finally:
            store.close()


ingestion = IngestionService()
