"""Approved reviewer guidance indexed alongside, but separate from, policies."""

import logging
import os

from neo4j import GraphDatabase

from app.retrieval.embedding_utils import create_embeddings
from app.security.access import scope_key, require, dependencies_readable

logger = logging.getLogger(__name__)


class FeedbackVectorStore:
    INDEX_NAME = "approved_feedback_embedding_index"

    def __init__(self, driver=None, embeddings=None) -> None:
        self.driver = driver or GraphDatabase.driver(
            os.environ["NEO4J_URI"],
            auth=(os.environ["NEO4J_USERNAME"], os.environ["NEO4J_PASSWORD"]),
        )
        self._embeddings = embeddings
        dimensions = int(os.getenv("EMBEDDING_DIMENSIONS", "768"))
        with self.driver.session() as session:
            session.run(
                "CREATE CONSTRAINT approved_feedback_id IF NOT EXISTS "
                "FOR (feedback:ApprovedFeedback) REQUIRE feedback.id IS UNIQUE"
            ).consume()
            session.run(
                f"CREATE VECTOR INDEX {self.INDEX_NAME} IF NOT EXISTS "
                "FOR (feedback:ApprovedFeedback) ON (feedback.embedding) "
                f"OPTIONS {{indexConfig: {{`vector.dimensions`: {dimensions}, "
                "`vector.similarity_function`: 'cosine'}}"
            ).consume()

    @property
    def embeddings(self):
        if self._embeddings is None:
            self._embeddings = create_embeddings()
        return self._embeddings

    def approve(self, feedback: dict, draft: dict) -> None:
        require("review_feedback")
        vector = self.embeddings.embed_query(draft["query_text"])
        with self.driver.session() as session:
            session.run(
                "MERGE (item:ApprovedFeedback {id: $id}) "
                "SET item.draft_id = $draft_id, item.template_id = $template_id, "
                "item.query_text = $query_text, item.correction = $correction, "
                "item.reason = $reason, item.embedding = $embedding, item.owner_scope = $owner_scope, item.sources = $sources",
                sources=draft.get("sources", []),
                owner_scope=scope_key(),
                id=feedback["id"], draft_id=draft["id"],
                template_id=draft["template_id"], query_text=draft["query_text"],
                correction=feedback["correction"], reason=feedback["reason"],
                embedding=vector,
            ).consume()

    def search(self, query: str, limit: int = 3) -> list[dict]:
        try:
            vector = self.embeddings.embed_query(query)
            with self.driver.session() as session:
                rows = session.run(
                    "MATCH (node:ApprovedFeedback) WHERE node.owner_scope = $owner_scope "
                    "AND node.embedding IS NOT NULL "
                    "WITH node, vector.similarity.cosine(node.embedding, $embedding) AS score "
                    "ORDER BY score DESC LIMIT $limit RETURN node.id AS id, "
                    "node.correction AS correction, node.reason AS reason, node.sources AS sources, score",
                    owner_scope=scope_key(), limit=limit, embedding=vector,
                ).data()
            return [row for row in rows if float(row["score"]) >= 0.5 and dependencies_readable(row.get("sources"))]
        except Exception as error:
            logger.warning("Approved feedback retrieval unavailable: %s", error)
            return []

    def close(self) -> None:
        self.driver.close()
