import logging
import os
import re

from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from neo4j import GraphDatabase

from app.models.employee import Employee
from app.security.access import employee_predicate, query_parameters, current_access, record_source, record_capability
from app.retrieval.embedding_utils import create_embeddings


logger = logging.getLogger(__name__)


class EmployeeVectorStore:
    """Persistent employee retrieval backed by a Neo4j vector index."""

    INDEX_NAME = "employee_embedding_index"
    INDEX_LABEL = "Employee"
    EMBEDDING_PROPERTY = "embedding"

    def __init__(self, driver=None):
        self.driver = driver or GraphDatabase.driver(
            os.environ["NEO4J_URI"],
            auth=(os.environ["NEO4J_USERNAME"], os.environ["NEO4J_PASSWORD"]),
        )
        self.dimensions = int(os.getenv("EMBEDDING_DIMENSIONS", "768"))
        self._embeddings: OpenAIEmbeddings | None = None
        self._ensure_vector_index()

    @property
    def embeddings(self) -> OpenAIEmbeddings:
        if self._embeddings is None:
            self._embeddings = create_embeddings()
        return self._embeddings

    def upsert_employees(self, employees: list[Employee]) -> None:
        if not employees:
            return

        documents = [employee_to_document(employee) for employee in employees]
        vectors = self.embeddings.embed_documents(
            [document.page_content for document in documents]
        )
        rows = [
            {"id": employee.id, "content": document.page_content, "embedding": vector}
            for employee, document, vector in zip(
                employees, documents, vectors, strict=True
            )
        ]
        query = """
        UNWIND $rows AS row
        MATCH (employee:Employee {id: row.id})
        SET employee.search_content = row.content,
            employee.embedding = row.embedding
        """
        with self.driver.session() as session:
            session.run(query, rows=rows).consume()

    def analytics(self, *, include_salary: bool = False) -> dict:
        """Return chart-ready workforce aggregates without exposing records."""
        access = current_access.get()
        include_salary = bool(include_salary and access and access.principal.can("view_compensation"))
        queries = {
            "departments": """
                MATCH (employee:Employee)-[:WORKS_FOR]->(department:Department)
                RETURN coalesce(department.name, 'Unassigned') AS label,
                       count(employee) AS value
                ORDER BY value DESC, label
            """,
            "locations": """
                MATCH (employee:Employee)
                RETURN coalesce(employee.location, 'Unspecified') AS label,
                       count(employee) AS value
                ORDER BY value DESC, label
                LIMIT 12
            """,
            "experience": """
                MATCH (employee:Employee)
                WITH CASE
                    WHEN employee.experience_years IS NULL THEN 'Unknown'
                    WHEN employee.experience_years < 2 THEN 'Under 2 years'
                    WHEN employee.experience_years < 5 THEN '2–4 years'
                    WHEN employee.experience_years < 8 THEN '5–7 years'
                    ELSE '8+ years'
                END AS label,
                CASE
                    WHEN employee.experience_years IS NULL THEN 4
                    WHEN employee.experience_years < 2 THEN 0
                    WHEN employee.experience_years < 5 THEN 1
                    WHEN employee.experience_years < 8 THEN 2
                    ELSE 3
                END AS bucket_order
                RETURN label, count(*) AS value, bucket_order
                ORDER BY bucket_order
            """,
            "skills": """
                MATCH (employee:Employee)-[:HAS_SKILL]->(skill:Skill)
                RETURN coalesce(skill.name, skill.normalized_name) AS label,
                       count(employee) AS value
                ORDER BY value DESC, label
                LIMIT 12
            """,
        }
        with self.driver.session() as session:
            total_record = session.run(
                "MATCH (employee:Employee) WHERE " + employee_predicate() + " RETURN count(employee) AS total",
                **query_parameters()
            ).single()
            result = {
                "total_employees": int(total_record["total"]) if total_record else 0,
            }
            for name, query in queries.items():
                lines = query.splitlines()
                match_index = next(i for i, line in enumerate(lines) if "MATCH (employee" in line)
                lines.insert(match_index + 1, " WHERE " + employee_predicate())
                query = "\n".join(lines)
                result[name] = [
                    {"label": str(row["label"]), "value": float(row["value"])}
                    for row in session.run(query, **query_parameters()).data()
                ]
            result["salary_by_department"] = []
            if include_salary:
                salary_rows = session.run(
                    """
                    MATCH (employee:Employee)-[:WORKS_FOR]->(department:Department)
                    WHERE {access_filter} AND employee.salary_lpa IS NOT NULL
                    RETURN coalesce(department.name, 'Unassigned') AS label,
                           avg(employee.salary_lpa) AS value
                    ORDER BY value DESC, label
                    """.replace("{access_filter}", employee_predicate()), **query_parameters()
                ).data()
                result["salary_by_department"] = [
                    {"label": str(row["label"]), "value": float(row["value"])}
                    for row in salary_rows
                ]
        return result

    def search_with_scores(
        self,
        query: str,
        limit: int = 5,
        filters: dict | None = None,
        include_sensitive: bool = False,
    ) -> list[tuple[Document, float]]:
        """Find employees using semantic relevance, keywords, and graph filters."""
        query_vector: list[float] | None = None
        try:
            query_vector = self.embeddings.embed_query(query)
        except Exception as error:
            # Employee lookup is hybrid: Neo4j full-text search and exact graph
            # filters remain available even when the embedding service is down.
            logger.warning(
                "Employee embedding lookup failed; using keyword-only retrieval: %s",
                error,
            )
        filters = filters or {}
        # Only an explicit API `skills` filter is exact. Natural-language skill
        # phrases remain semantic so related skills can still be retrieved.
        requested_skills = [skill.casefold() for skill in filters.get("skills", [])]
        experience_operator, experience_years = self._experience_constraint(
            query, filters
        )
        experience_predicate = (
            f"employee.experience_years {experience_operator} $experience_years"
            if experience_operator
            else "$experience_years IS NULL"
        )
        candidate_limit = max(limit * 5, 25)
        vector_cypher = """
        MATCH (employee:Employee)
        OPTIONAL MATCH (employee)-[:WORKS_FOR]->(department:Department)
        WITH employee, department
        WHERE ($department IS NULL OR toLower(department.name) = toLower($department))
          AND ($location IS NULL OR toLower(employee.location) = toLower($location))
          AND ($job_title IS NULL OR toLower(employee.job_title) = toLower($job_title))
          AND ({experience_predicate})
          AND (size($skills) = 0 OR ALL(skill_name IN $skills WHERE EXISTS {
              MATCH (employee)-[:HAS_SKILL]->(:Skill {normalized_name: skill_name})
          } OR skill_name IN [listed_skill IN coalesce(employee.skills, []) | toLower(listed_skill)]))
        AND employee.embedding IS NOT NULL
        WITH employee, department, vector.similarity.cosine(employee.embedding, $embedding) AS score
        ORDER BY score DESC LIMIT $limit
        RETURN employee.resource_id AS resource_id, coalesce(employee.public_id, employee.id) AS employee_id, employee.department_id AS department_id,
               department.name AS department, employee.location AS location,
               employee.job_title AS job_title, employee.salary AS salary,
               employee.salary_lpa AS salary_lpa, employee.skills AS skills,
               employee.experience_years AS experience_years,
               employee.search_content AS content, score
        """
        keyword_cypher = """
        CALL db.index.fulltext.queryNodes('employee_directory_fulltext', $search_text)
        YIELD node AS employee, score
        OPTIONAL MATCH (employee)-[:WORKS_FOR]->(department:Department)
        WITH employee, department, score
        WHERE ($department IS NULL OR toLower(department.name) = toLower($department))
          AND ($location IS NULL OR toLower(employee.location) = toLower($location))
          AND ($job_title IS NULL OR toLower(employee.job_title) = toLower($job_title))
          AND ({experience_predicate})
          AND (size($skills) = 0 OR ALL(skill_name IN $skills WHERE EXISTS {
              MATCH (employee)-[:HAS_SKILL]->(:Skill {normalized_name: skill_name})
          } OR skill_name IN [listed_skill IN coalesce(employee.skills, []) | toLower(listed_skill)]))
        RETURN employee.resource_id AS resource_id, coalesce(employee.public_id, employee.id) AS employee_id, employee.department_id AS department_id,
               department.name AS department, employee.location AS location,
               employee.job_title AS job_title, employee.salary AS salary,
               employee.salary_lpa AS salary_lpa, employee.skills AS skills,
               employee.experience_years AS experience_years,
               employee.search_content AS content, score
        LIMIT $limit
        """
        vector_cypher = vector_cypher.replace(
            "{experience_predicate}", experience_predicate
        )
        keyword_cypher = keyword_cypher.replace(
            "{experience_predicate}", experience_predicate
        )
        vector_cypher = vector_cypher.replace("WHERE ($department", "WHERE " + employee_predicate() + " AND ($department")
        keyword_cypher = keyword_cypher.replace("WHERE ($department", "WHERE " + employee_predicate() + " AND ($department")
        access = current_access.get()
        include_sensitive = bool(include_sensitive and access and access.principal.can("view_compensation"))
        parameters = {
            **query_parameters(),
            "embedding": query_vector,
            "limit": candidate_limit,
            "search_text": self._keyword_query(query),
            "department": filters.get("department"),
            "location": filters.get("location"),
            "job_title": filters.get("job_title"),
            "experience_years": experience_years,
            "skills": requested_skills,
        }
        with self.driver.session() as session:
            vector_records = (
                session.run(vector_cypher, **parameters).data()
                if query_vector is not None
                else []
            )
            keyword_records = session.run(keyword_cypher, **parameters).data()

        merged = {
            record["employee_id"]: {**record, "vector_score": float(record["score"])}
            for record in vector_records
            if record["content"]
        }
        max_keyword_score = max(
            (float(row["score"]) for row in keyword_records), default=1.0
        )
        for record in keyword_records:
            if not record["content"]:
                continue
            candidate = merged.setdefault(
                record["employee_id"], {**record, "vector_score": 0.0}
            )
            candidate["keyword_score"] = float(record["score"]) / max_keyword_score

        results = []
        for record in merged.values():
            if query_vector is None:
                score = record.get("keyword_score", 0.0)
            else:
                score = 0.80 * max(record["vector_score"], 0.0) + 0.20 * record.get(
                    "keyword_score", 0.0
                )
            document = self._to_document(record, include_sensitive)
            if self._matches_listed_skill(query, document):
                score += 0.10
            results.append((document, min(score, 1.0)))
        results = sorted(results, key=lambda result: result[1], reverse=True)[:limit]
        for document, _ in results:
            record_source(document.metadata.get("resource_id"))
        if results and include_sensitive:
            record_capability("view_compensation")
        return results

    def _ensure_vector_index(self) -> None:
        query = f"""
        CREATE VECTOR INDEX {self.INDEX_NAME} IF NOT EXISTS
        FOR (employee:{self.INDEX_LABEL}) ON (employee.{self.EMBEDDING_PROPERTY})
        OPTIONS {{indexConfig: {{
            `vector.dimensions`: {self.dimensions},
            `vector.similarity_function`: 'cosine'
        }}}}
        """
        with self.driver.session() as session:
            session.run(query).consume()
            session.run("CREATE INDEX employee_logical_id IF NOT EXISTS FOR (e:Employee) ON (e.logical_id)").consume()
            session.run(
                "CREATE FULLTEXT INDEX employee_directory_fulltext IF NOT EXISTS "
                "FOR (employee:Employee) ON EACH "
                "[employee.name, employee.employee_id, employee.job_title, "
                "employee.location, employee.search_content]"
            ).consume()

    @staticmethod
    def _matches_listed_skill(query: str, document: Document) -> bool:
        query_text = query.casefold()
        for line in document.page_content.splitlines():
            if line.startswith("Skills:"):
                skills = (
                    skill.strip().casefold()
                    for skill in line.removeprefix("Skills:").split(",")
                )
                return any(skill and skill in query_text for skill in skills)
        return False

    @staticmethod
    def _keyword_query(query: str) -> str:
        stop_words = {
            "a",
            "an",
            "does",
            "has",
            "have",
            "in",
            "is",
            "the",
            "who",
            "with",
        }
        terms = [
            term
            for term in re.findall(r"[A-Za-z0-9]+", query.casefold())
            if term not in stop_words
        ]
        return " OR ".join(terms) or query

    @staticmethod
    def _experience_constraint(
        query: str, filters: dict
    ) -> tuple[str | None, float | None]:
        """Translate common comparative experience phrases into exact filters."""
        if filters.get("min_experience_years") is not None:
            return ">=", float(filters["min_experience_years"])
        patterns = (
            (
                r"\b(?:more than|over|greater than)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)",
                ">",
            ),
            (r"\b(?:at least|minimum of)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", ">="),
            (r"\b(?:less than|under)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", "<"),
            (r"\b(?:at most|maximum of)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", "<="),
        )
        for pattern, operator in patterns:
            if match := re.search(pattern, query, re.I):
                return operator, float(match.group(1))
        return None, None

    @staticmethod
    def _to_document(record: dict, include_sensitive: bool) -> Document:
        metadata = {
            "resource_id": record.get("resource_id"),
            "employee_id": record["employee_id"],
            "department_id": record["department_id"],
            "department": record["department"],
            "location": record["location"],
            "job_title": record["job_title"],
            "skills": record["skills"] or [],
            "experience_years": record["experience_years"],
        }
        if include_sensitive:
            metadata["salary"] = record["salary"]
            metadata["salary_lpa"] = record["salary_lpa"]
        content = record["content"]
        if include_sensitive and record["salary_lpa"] is not None:
            content = f"{content}\nSalary: {record['salary_lpa']:g} LPA"
        elif include_sensitive and record["salary"]:
            content = f"{content}\nSalary: {record['salary']}"
        return Document(page_content=content, metadata=metadata)


def employee_to_document(employee: Employee) -> Document:
    """Represent an employee as text while retaining filterable metadata."""
    lines = [
        f"Employee: {employee.name}",
        f"Department: {employee.department_name}",
    ]
    if employee.job_title:
        lines.append(f"Job title: {employee.job_title}")
    if employee.location:
        lines.append(f"Location: {employee.location}")
    if employee.skills:
        lines.append(f"Skills: {', '.join(employee.skills)}")
    if employee.experience_summary:
        lines.append(f"Experience: {employee.experience_summary}")
    return Document(
        id=employee.id,
        page_content="\n".join(lines),
        metadata={
            "employee_id": employee.id,
            "department_id": employee.department_id,
            "department": employee.department_name,
            "location": employee.location,
            "job_title": employee.job_title,
            "skills": employee.skills,
            "experience_years": employee.experience_years,
        },
    )
