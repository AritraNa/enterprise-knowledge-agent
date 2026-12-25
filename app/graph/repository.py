from app.models.employee import Employee
from app.models.source_record import SourceRecord

from app.models.ingestion_job import IngestionJob


class EmployeeRepository:

    def __init__(self, driver):
        self.driver = driver

    def upsert_employee(
        self,
        employee: Employee,
        source_record: SourceRecord,
        job: IngestionJob,
    ):

        query = """
        MERGE (e:Employee {id: $employee_id})
        SET
            e.employee_id = $employee_id,
            e.name = $name,
            e.email = $email,
            e.department_id = $department_id,
            e.job_title = $job_title,
            e.location = $location,
            e.manager_id = $manager_id,
            e.skills = $skills,
            e.experience_summary = $experience_summary,
            e.experience_years = $experience_years,
            e.salary = $salary,
            e.salary_lpa = $salary_lpa

        MERGE (d:Department {id: $department_id})
        SET d.name = $department_name

        MERGE (e)-[:WORKS_FOR]->(d)

        MERGE (s:SourceRecord {id: $source_id})
        SET
            s.source_file = $source_file,
            s.sheet_name = $sheet_name,
            s.row_number = $row_number

        MERGE (j:IngestionJob {id: $job_id})
        MERGE (s)-[:PROCESSED_IN]->(j)
        MERGE (e)-[:DERIVED_FROM]->(s)

        RETURN e, d, s, j
        """

        with self.driver.session() as session:
            result = session.run(
                query,
                employee_id=employee.id,
                name=employee.name,
                email=str(employee.email) if employee.email else None,
                department_id=employee.department_id,
                department_name=employee.department_name,
                job_title=employee.job_title,
                location=employee.location,
                manager_id=employee.manager_id,
                skills=employee.skills,
                experience_summary=employee.experience_summary,
                experience_years=employee.experience_years,
                source_id=source_record.id,
                source_file=source_record.source_file,
                sheet_name=source_record.sheet_name,
                row_number=source_record.row_number,
                salary=employee.salary,
                salary_lpa=employee.salary_lpa,
                job_id=job.id,
            )

            employee_node = result.single()
            session.run(
                "MATCH (e:Employee {id: $employee_id})-[relationship:HAS_SKILL]->() "
                "DELETE relationship",
                employee_id=employee.id,
            ).consume()
            if employee.skills:
                session.run(
                    """
                    MATCH (e:Employee {id: $employee_id})
                    UNWIND $skills AS skill_name
                    MERGE (skill:Skill {normalized_name: toLower(skill_name)})
                    SET skill.name = skill_name
                    MERGE (e)-[:HAS_SKILL]->(skill)
                    """,
                    employee_id=employee.id,
                    skills=employee.skills,
                ).consume()
            return employee_node

    def rebuild_reporting_lines(self) -> None:
        """Link only managers that exist in the freshly imported directory."""
        query = """
        OPTIONAL MATCH (:Employee)-[relationship:REPORTS_TO]->(:Employee)
        DELETE relationship
        WITH 1 AS ignored
        MATCH (employee:Employee)
        WHERE employee.manager_id IS NOT NULL
        MATCH (manager:Employee {
            id: CASE WHEN employee.manager_id STARTS WITH 'emp_' THEN employee.manager_id
                     ELSE 'emp_' + employee.manager_id END
        })
        MERGE (employee)-[:REPORTS_TO]->(manager)
        """
        with self.driver.session() as session:
            session.run(query).consume()

    def import_batch(
        self,
        records: list[tuple[Employee, SourceRecord]],
        job: IngestionJob,
        search_rows: dict[str, tuple[str, list[float]]] | None = None,
    ) -> None:
        """Replace current employee properties and relationships atomically."""
        rows = []
        for employee, source_record in records:
            search_content, embedding = (search_rows or {}).get(
                employee.id, (None, None)
            )
            rows.append(
                {
                    "employee_id": employee.id,
                    "org_id": employee.org_id, "resource_id": employee.resource_id,
                    "public_id": employee.public_id or employee.id,
                    "external_id": employee.employee_id,
                    "logical_id": f"{employee.org_id}:{employee.public_id}" if employee.org_id else None,
                    "ingested_at": job.started_at.isoformat(),
                    "name": employee.name,
                    "email": str(employee.email) if employee.email else None,
                    "department_id": employee.department_id,
                    "department_name": employee.department_name,
                    "job_title": employee.job_title,
                    "location": employee.location,
                    "manager_id": employee.manager_id,
                    "skills": employee.skills,
                    "experience_summary": employee.experience_summary,
                    "experience_years": employee.experience_years,
                    "salary": employee.salary,
                    "salary_lpa": employee.salary_lpa,
                    "source_id": source_record.id,
                    "source_file": source_record.source_file,
                    "sheet_name": source_record.sheet_name,
                    "row_number": source_record.row_number,
                    "search_content": search_content,
                    "embedding": embedding,
                }
            )

        upsert_query = """
        MERGE (job:IngestionJob {id: $job_id})
        SET job.source_file = $source_file, job.source_hash = $source_hash,
            job.status = $job_status, job.started_at = $started_at,
            job.completed_at = $completed_at
        WITH job
        UNWIND $rows AS row
        MERGE (employee:Employee {id: row.employee_id})
        SET employee.org_id = row.org_id, employee.resource_id = row.resource_id,
            employee.employee_id = row.external_id, employee.public_id = row.public_id,
            employee.logical_id = row.logical_id, employee.ingested_at = row.ingested_at,
            employee.name = row.name, employee.email = row.email,
            employee.department_id = row.department_id,
            employee.job_title = row.job_title,
            employee.location = row.location,
            employee.manager_id = row.manager_id,
            employee.skills = row.skills,
            employee.experience_summary = row.experience_summary,
            employee.experience_years = row.experience_years,
            employee.salary = row.salary, employee.salary_lpa = row.salary_lpa
        FOREACH (_ IN CASE WHEN row.embedding IS NULL THEN [] ELSE [1] END |
            SET employee.search_content = row.search_content,
                employee.embedding = row.embedding)
        WITH employee, row, job
        OPTIONAL MATCH (employee)-[old_department:WORKS_FOR]->(:Department)
        DELETE old_department
        WITH employee, row, job
        MERGE (department:Department {id: row.department_id})
        SET department.name = row.department_name
        MERGE (employee)-[:WORKS_FOR]->(department)
        MERGE (source:SourceRecord {id: row.source_id})
        SET source.source_file = row.source_file,
            source.sheet_name = row.sheet_name,
            source.row_number = row.row_number
        MERGE (source)-[:PROCESSED_IN]->(job)
        MERGE (employee)-[:DERIVED_FROM]->(source)
        WITH employee, row
        OPTIONAL MATCH (employee)-[old_skill:HAS_SKILL]->(:Skill)
        DELETE old_skill
        WITH employee, row
        FOREACH (skill_name IN row.skills |
            MERGE (skill:Skill {normalized_name: toLower(skill_name)})
            SET skill.name = skill_name
            MERGE (employee)-[:HAS_SKILL]->(skill))
        """
        reporting_query = """
        OPTIONAL MATCH (changed:Employee)-[relationship:REPORTS_TO]->(:Employee)
        WHERE changed.id IN $employee_ids
        DELETE relationship
        WITH 1 AS ignored
        MATCH (employee:Employee)
        WHERE employee.id IN $employee_ids AND employee.manager_id IS NOT NULL
        MATCH (manager:Employee)
        WHERE manager.id = employee.manager_id OR
              (employee.org_id IS NULL AND manager.id = 'emp_' + employee.manager_id)
        MERGE (employee)-[:REPORTS_TO]->(manager)
        """

        def write_import(transaction) -> None:
            transaction.run(
                upsert_query,
                rows=rows,
                job_id=job.id,
                source_file=job.source_file,
                source_hash=job.source_hash,
                job_status=job.status,
                started_at=job.started_at.isoformat(),
                completed_at=(
                    job.completed_at.isoformat() if job.completed_at else None
                ),
            ).consume()
            transaction.run(reporting_query, employee_ids=[row["employee_id"] for row in rows]).consume()

        with self.driver.session() as session:
            session.execute_write(write_import)


class IngestionJobRepository:
    def __init__(self, driver):
        self.driver = driver

    def create(self, job: IngestionJob):
        query = """
        MERGE (j:IngestionJob {id: $id})
        SET j.source_file = $source_file,
            j.source_hash = $source_hash,
            j.status = $status,
            j.started_at = $started_at,
            j.completed_at = $completed_at
        RETURN j
        """

        with self.driver.session() as session:
            result = session.run(
                query,
            id=job.id,
            source_file=job.source_file,
            source_hash=job.source_hash,
                status=job.status,
                started_at=job.started_at.isoformat(),
                completed_at=(
                    job.completed_at.isoformat() if job.completed_at else None
                ),
            )

            return result.single()

    def complete(self, job: IngestionJob):
        query = """
        MATCH (j:IngestionJob {id: $id})
        SET j.status = $status, j.completed_at = $completed_at
        RETURN j
        """
        with self.driver.session() as session:
            return session.run(
                query,
                id=job.id,
                status=job.status,
                completed_at=job.completed_at.isoformat() if job.completed_at else None,
            ).single()
