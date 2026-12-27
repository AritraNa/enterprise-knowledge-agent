import hashlib
import logging
import os
import re
from datetime import UTC, datetime

from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from neo4j import GraphDatabase

from app.retrieval.embedding_utils import create_embeddings
from app.security.access import query_parameters, resource_predicate, record_source

logger = logging.getLogger(__name__)


class PolicyVectorStore:
    """Persistent policy retrieval backed by a Neo4j vector index."""

    INDEX_NAME = "policy_chunk_embedding_index"
    INDEX_LABEL = "PolicyChunk"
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

    def source_metadata(
        self, resource_id: str, org_id: str, source_path: str
    ) -> dict | None:
        query = """
        MATCH (document:PolicyDocument)
        WHERE (document.resource_id = $resource_id AND document.org_id = $org_id)
           OR ((document.resource_id IS NULL OR document.resource_id = $resource_id)
               AND (document.org_id IS NULL OR document.org_id = $org_id)
               AND EXISTS {
                   MATCH (document)-[:HAS_SECTION]->(:PolicySection)-[:HAS_CHUNK]->(chunk:PolicyChunk)
                   WHERE chunk.source_path = $source_path
               })
        RETURN document.source_document AS source_document,
               document.policy_type AS policy_type,
               document.owner_department AS owner_department,
               document.effective_date AS effective_date,
               document.version AS version
        ORDER BY CASE WHEN document.resource_id = $resource_id
                          AND document.org_id = $org_id THEN 0 ELSE 1 END
        LIMIT 1
        """
        with self.driver.session() as session:
            record = session.run(
                query, resource_id=resource_id, org_id=org_id, source_path=source_path
            ).single()
        return dict(record) if record else None

    def replace_source(
        self,
        chunks: list[Document],
        *,
        source_hash: str,
        resource_id: str | None = None,
        org_id: str | None = None,
        policy_type: str = "General",
        owner_department: str | None = None,
        effective_date: str | None = None,
        version: str | None = None,
    ) -> None:
        """Persist a versioned policy document, sections, and chunks."""
        if not chunks:
            return

        source_document = chunks[0].metadata["source_document"]
        document_id = f"policy_{org_id}_{resource_id}" if org_id and resource_id else f"policy_{source_hash}"
        vectors = self.embeddings.embed_documents(
            [chunk.page_content for chunk in chunks]
        )
        rows = [
            {
                "id": self._document_id(document_id, chunk),
                "document_id": document_id,
                "section_id": self._section_id(document_id, chunk),
                "content": chunk.page_content,
                "metadata": chunk.metadata,
                "embedding": vector,
            }
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        chunk_query = """
        UNWIND $rows AS row
        MATCH (document:PolicyDocument {id: row.document_id})
        MERGE (section:PolicySection {id: row.section_id})
        SET section.title = row.metadata.section, section.page = row.metadata.page
        MERGE (document)-[:HAS_SECTION]->(section)
        MERGE (chunk:PolicyChunk {id: row.id})
        SET chunk.content = row.content, chunk.document_id = row.document_id,
            chunk.source_id = row.metadata.source_id, chunk.source_document = row.metadata.source_document,
            chunk.source_path = row.metadata.source_path, chunk.page = row.metadata.page,
            chunk.section = row.metadata.section, chunk.start_index = row.metadata.start_index,
            chunk.chunk_number = row.metadata.chunk_number, chunk.status = 'active',
            chunk.embedding = row.embedding
        MERGE (section)-[:HAS_CHUNK]->(chunk)
        """
        document_query = """
        MERGE (document:PolicyDocument {id: $document_id})
        ON CREATE SET document.created_at = $now
        SET document.source_hash = $source_hash,
            document.org_id = $org_id, document.resource_id = $resource_id,
            document.source_document = $source_document,
            document.policy_type = $policy_type,
            document.owner_department = $owner_department,
            document.effective_date = $effective_date,
            document.version = $version,
            document.status = 'active', document.updated_at = $now
        """
        clear_existing_chunks_query = """
        MATCH (document:PolicyDocument {id: $document_id})
        OPTIONAL MATCH (document)-[:HAS_SECTION]->(section:PolicySection)
        OPTIONAL MATCH (section)-[:HAS_CHUNK]->(chunk:PolicyChunk)
        WITH collect(DISTINCT chunk) AS chunks, collect(DISTINCT section) AS sections
        FOREACH (chunk IN chunks | DETACH DELETE chunk)
        FOREACH (section IN sections | DETACH DELETE section)
        """
        supersede_query = """
        MATCH (previous:PolicyDocument {
            source_document: $source_document, status: 'active'
        })
        MATCH (previous_acl:AccessResource {id: previous.resource_id})
        MATCH (current_acl:AccessResource {id: $resource_id})
        WHERE previous.id <> $document_id AND previous.org_id = $org_id
          AND previous_acl.org_id = $org_id AND current_acl.org_id = $org_id
          AND previous_acl.owner_id = current_acl.owner_id
          AND previous_acl.visibility = current_acl.visibility
          AND coalesce(previous_acl.department_id, '') = coalesce(current_acl.department_id, '')
        SET previous.status = 'superseded', previous.superseded_at = $now
        """
        now = datetime.now(UTC).isoformat()

        def write_source(transaction) -> None:
            transaction.run(
                document_query,
                document_id=document_id,
                source_hash=source_hash, org_id=org_id, resource_id=resource_id,
                source_document=source_document,
                policy_type=policy_type,
                owner_department=owner_department,
                effective_date=effective_date,
                version=version or source_hash[:12],
                now=now,
            ).consume()
            transaction.run(
                clear_existing_chunks_query, document_id=document_id
            ).consume()
            transaction.run(chunk_query, rows=rows).consume()
            transaction.run(
                supersede_query,
                source_document=source_document, org_id=org_id, resource_id=resource_id,
                document_id=document_id,
                now=now,
            ).consume()

        with self.driver.session() as session:
            session.execute_write(write_source)

    def delete_source(self, source_path: str) -> int:
        """Remove one uploaded policy and every graph node derived from it."""
        query = """
        MATCH (document:PolicyDocument)-[:HAS_SECTION]->(section:PolicySection)-[:HAS_CHUNK]->(chunk:PolicyChunk)
        WHERE chunk.source_path = $source_path
        WITH collect(DISTINCT document) AS documents,
             collect(DISTINCT section) AS sections,
             collect(DISTINCT chunk) AS chunks
        FOREACH (chunk IN chunks | DETACH DELETE chunk)
        FOREACH (section IN sections | DETACH DELETE section)
        FOREACH (document IN documents | DETACH DELETE document)
        RETURN size(chunks) AS chunks_removed
        """
        with self.driver.session() as session:
            record = session.run(query, source_path=source_path).single()
        return int(record["chunks_removed"]) if record else 0

    def search_with_scores(
        self, query: str, limit: int = 5, filters: dict | None = None
    ) -> list[tuple[Document, float]]:
        """Retrieve policy chunks with semantic + keyword ranking.

        Metadata constraints are applied in Neo4j before candidates are ranked.
        This keeps an active policy-type query from being crowded out by chunks
        belonging to unrelated or superseded documents.
        """
        query_vector: list[float] | None = None
        try:
            query_vector = self.embeddings.embed_query(query)
        except Exception as error:
            # Hybrid retrieval must remain useful when the embedding service is
            # temporarily unavailable. The full-text index is independent of
            # Ollama and can still retrieve exact policy names, schedules,
            # section headings, limits, and other domain terms.
            logger.warning(
                "Policy embedding lookup failed; using keyword-only retrieval: %s",
                error,
            )
        filters = {"status": "active", **(filters or {})}
        candidate_limit = max(limit * 5, 20)
        vector_cypher = """
        MATCH (document:PolicyDocument)-[:HAS_SECTION]->(:PolicySection)-[:HAS_CHUNK]->(chunk)
        WHERE ($policy_type IS NULL OR document.policy_type = $policy_type)
          AND ($owner_department IS NULL OR document[$owner_department_key] = $owner_department)
          AND ($effective_date IS NULL OR document[$effective_date_key] = $effective_date)
          AND ($status IS NULL OR document.status = $status)
        AND chunk.embedding IS NOT NULL
        WITH document, chunk, vector.similarity.cosine(chunk.embedding, $embedding) AS score
        ORDER BY score DESC LIMIT $limit
        RETURN document.resource_id AS resource_id, chunk.id AS id, chunk.content AS content,
               chunk.source_document AS source_document, chunk.source_id AS source_id,
               chunk.source_path AS source_path, chunk.page AS page,
               chunk.section AS section, chunk.start_index AS start_index,
               chunk.chunk_number AS chunk_number, document.policy_type AS policy_type,
               document[$owner_department_key] AS owner_department,
               document[$effective_date_key] AS effective_date, document.version AS version,
               document.status AS status, score
        """
        keyword_cypher = """
        CALL db.index.fulltext.queryNodes('policy_chunk_fulltext', $search_text)
        YIELD node AS chunk, score
        MATCH (document:PolicyDocument)-[:HAS_SECTION]->(:PolicySection)-[:HAS_CHUNK]->(chunk)
        WHERE ($policy_type IS NULL OR document.policy_type = $policy_type)
          AND ($owner_department IS NULL OR document[$owner_department_key] = $owner_department)
          AND ($effective_date IS NULL OR document[$effective_date_key] = $effective_date)
          AND ($status IS NULL OR document.status = $status)
        RETURN document.resource_id AS resource_id, chunk.id AS id, chunk.content AS content,
               chunk.source_document AS source_document, chunk.source_id AS source_id,
               chunk.source_path AS source_path, chunk.page AS page,
               chunk.section AS section, chunk.start_index AS start_index,
               chunk.chunk_number AS chunk_number, document.policy_type AS policy_type,
               document[$owner_department_key] AS owner_department,
               document[$effective_date_key] AS effective_date, document.version AS version,
               document.status AS status, score
        ORDER BY score DESC LIMIT $limit
        """
        vector_cypher = vector_cypher.replace("WHERE ($policy_type", "WHERE " + resource_predicate("document.resource_id") + " AND ($policy_type")
        keyword_cypher = keyword_cypher.replace("WHERE ($policy_type", "WHERE " + resource_predicate("document.resource_id") + " AND ($policy_type")
        parameters = {
            **query_parameters(),
            "limit": candidate_limit,
            "embedding": query_vector,
            "search_text": self._keyword_query(query),
            "policy_type": filters.get("policy_type"),
            "owner_department": filters.get("owner_department"),
            "effective_date": filters.get("effective_date"),
            "owner_department_key": "owner_department",
            "effective_date_key": "effective_date",
            "status": filters.get("status"),
        }
        with self.driver.session() as session:
            vector_records = (
                session.run(vector_cypher, **parameters).data()
                if query_vector is not None
                else []
            )
            keyword_records = session.run(keyword_cypher, **parameters).data()

        # Semantic similarity is the primary signal; lexical relevance is a
        # boost for policy names, section headings, limits, and acronyms.
        merged: dict[str, dict] = {
            record["id"]: {**record, "vector_score": float(record["score"])}
            for record in vector_records
        }
        max_keyword_score = max(
            (float(record["score"]) for record in keyword_records), default=1.0
        )
        for record in keyword_records:
            item = merged.setdefault(record["id"], {**record, "vector_score": 0.0})
            item["keyword_score"] = float(record["score"]) / max_keyword_score

        ranked = []
        for record in merged.values():
            if query_vector is None:
                score = record.get("keyword_score", 0.0)
            else:
                score = (0.80 * max(record["vector_score"], 0.0)) + (
                    0.20 * record.get("keyword_score", 0.0)
                )
            document = Document(
                page_content=record["content"],
                metadata={
                    key: record[key]
                    for key in (
                        "source_document",
                        "source_id",
                        "source_path",
                        "page",
                        "section",
                        "start_index",
                        "chunk_number",
                        "policy_type",
                        "owner_department",
                        "effective_date",
                        "version",
                        "status",
                    )
                },
            )
            document.metadata["resource_id"] = record.get("resource_id")
            ranked.append((document, score))
        results = sorted(ranked, key=lambda item: item[1], reverse=True)[:limit]
        for document, _ in results:
            record_source(document.metadata.get("resource_id"))
        return results

    def _ensure_vector_index(self) -> None:
        query = f"""
        CREATE VECTOR INDEX {self.INDEX_NAME} IF NOT EXISTS
        FOR (chunk:{self.INDEX_LABEL}) ON (chunk.{self.EMBEDDING_PROPERTY})
        OPTIONS {{indexConfig: {{
            `vector.dimensions`: {self.dimensions},
            `vector.similarity_function`: 'cosine'
        }}}}
        """
        with self.driver.session() as session:
            session.run(
                "CREATE CONSTRAINT policy_document_id IF NOT EXISTS "
                "FOR (document:PolicyDocument) REQUIRE document.id IS UNIQUE"
            ).consume()
            session.run(
                "CREATE CONSTRAINT policy_section_id IF NOT EXISTS "
                "FOR (section:PolicySection) REQUIRE section.id IS UNIQUE"
            ).consume()
            session.run(
                "CREATE CONSTRAINT policy_chunk_id IF NOT EXISTS "
                "FOR (chunk:PolicyChunk) REQUIRE chunk.id IS UNIQUE"
            ).consume()
            session.run(query).consume()
            session.run(
                "CREATE FULLTEXT INDEX policy_chunk_fulltext IF NOT EXISTS "
                "FOR (chunk:PolicyChunk) ON EACH [chunk.content, chunk.section, chunk.source_document]"
            ).consume()

    @staticmethod
    def _document_id(document_id: str, chunk: Document) -> str:
        identity = "|".join(
            [
                document_id,
                chunk.metadata["source_id"],
                str(chunk.metadata["page"]),
                chunk.metadata["section"],
                str(chunk.metadata["chunk_number"]),
                chunk.page_content,
            ]
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def _section_id(document_id: str, chunk: Document) -> str:
        identity = f"{document_id}|{chunk.metadata['page']}|{chunk.metadata['section']}"
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def _keyword_query(query: str) -> str:
        """Create a safe full-text query without Lucene control characters."""
        stop_words = {
            "a",
            "an",
            "are",
            "for",
            "how",
            "is",
            "of",
            "the",
            "to",
            "what",
            "who",
        }
        terms = [
            term
            for term in re.findall(r"[A-Za-z0-9]+", query.casefold())
            if term not in stop_words
        ]
        return " OR ".join(terms) or query
