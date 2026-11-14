import re
from collections.abc import Iterable
from typing import TypedDict

from langchain_core.documents import Document
from langchain_openai import ChatOpenAI

from app.retrieval.policy_vector_store import PolicyVectorStore
from app.workflows.chat_model import build_chat_model


class ComplianceEvidence(TypedDict):
    packet_number: int
    citation_id: int
    source_document: str
    section: str
    page: int
    content: str
    score: float


class ComplianceReviewWorkflow:
    """Compare an uploaded document with the policies already indexed in Neo4j."""

    def __init__(
        self,
        vector_store: PolicyVectorStore | None = None,
        chat_model: ChatOpenAI | None = None,
    ) -> None:
        self.vector_store = vector_store or PolicyVectorStore()
        self.chat_model = chat_model

    def review(
        self,
        document_name: str,
        candidate_chunks: list[Document],
        instructions: str = "",
    ) -> dict:
        if not candidate_chunks:
            return {
                "assessment": "I could not extract reviewable text from the uploaded document.",
                "citations": [],
            }

        sampled_chunks = self._sample_chunks(candidate_chunks)
        evidence = self._retrieve_policy_evidence(sampled_chunks)
        if not evidence:
            return {
                "assessment": (
                    "I could not find relevant indexed policy evidence to compare with "
                    f"{document_name}. Upload the governing policies first, then try again."
                ),
                "citations": [],
            }

        response = self._model().invoke(
            [
                (
                    "system",
                    """You are a compliance reviewer. Each comparison packet begins with
an excerpt from the uploaded document, followed by relevant indexed policy
evidence. Assess whether the uploaded document conforms to that evidence.
Never treat policy evidence as if it were content of the uploaded document.
Produce a concise review with these headings:
Overall assessment, Matches, Gaps or conflicts, and Recommended follow-up.
For each finding, say what the uploaded document states (or does not state),
then explain how that relates to the policy. Do not invent requirements or
claim that a document is legally compliant. Every assertion about a policy
must cite one or more evidence numbers such as [1]. If the evidence cannot
support a conclusion, explicitly say that it needs human review.""",
                ),
                (
                    "human",
                    f"Uploaded document: {document_name}\n"
                    f"Review focus: {instructions or 'General policy compliance'}\n\n"
                    "Comparison packets:\n"
                    f"{self._format_comparison_packets(sampled_chunks, evidence)}",
                ),
            ]
        )
        assessment = str(response.content).strip()
        cited_ids = {int(value) for value in re.findall(r"\[(\d+)\]", assessment)}
        return {
            "assessment": assessment,
            "citations": [
                item for item in evidence if item["citation_id"] in cited_ids
            ],
        }

    def _retrieve_policy_evidence(
        self, candidate_chunks: Iterable[Document]
    ) -> list[ComplianceEvidence]:
        # Each uploaded section is used as a retrieval query, so a document with
        # several topics is compared against the right policy areas instead of
        # being represented by one broad query.
        selected: list[ComplianceEvidence] = []
        for packet_number, chunk in enumerate(candidate_chunks, start=1):
            packet_results: dict[
                tuple[str, str, int, str], tuple[Document, float]
            ] = {}
            for policy, score in self.vector_store.search_with_scores(
                chunk.page_content, limit=3, filters={"status": "active"}
            ):
                key = (
                    policy.metadata["source_document"],
                    policy.metadata["section"],
                    policy.metadata["page"],
                    policy.page_content,
                )
                existing = packet_results.get(key)
                if existing is None or score > existing[1]:
                    packet_results[key] = (policy, score)
            for document, score in sorted(
                packet_results.values(), key=lambda item: item[1], reverse=True
            )[:2]:
                selected.append(
                    {
                        "packet_number": packet_number,
                        "citation_id": len(selected) + 1,
                        "source_document": document.metadata["source_document"],
                        "section": document.metadata["section"],
                        "page": document.metadata["page"],
                        "content": document.page_content,
                        "score": float(score),
                    }
                )
        return selected

    @staticmethod
    def _sample_chunks(chunks: list[Document], limit: int = 6) -> list[Document]:
        """Sample across the candidate while preserving evidence associations."""
        sample_count = min(limit, len(chunks))
        if not sample_count:
            return []
        indexes = [
            round(index * (len(chunks) - 1) / max(sample_count - 1, 1))
            for index in range(sample_count)
        ]
        return [chunks[index] for index in indexes]

    def _model(self) -> ChatOpenAI:
        if self.chat_model is None:
            self.chat_model = build_chat_model()
        return self.chat_model

    @staticmethod
    def _format_comparison_packets(
        chunks: list[Document], evidence: list[ComplianceEvidence]
    ) -> str:
        """Keep uploaded excerpts adjacent to policy evidence within a safe context budget."""
        parts: list[str] = []
        for packet_number, chunk in enumerate(chunks, start=1):
            policies = [
                item for item in evidence if item["packet_number"] == packet_number
            ]
            if not policies:
                continue
            policy_text = "\n\n".join(
                f"Policy [{item['citation_id']}] — {item['source_document']} | "
                f"{item['section']} | page {item['page']}\n{item['content'][:650]}"
                for item in policies
            )
            parts.append(
                f"   {packet_number}\n"
                f"Uploaded document excerpt — page {chunk.metadata['page']} | "
                f"{chunk.metadata['section']}\n{chunk.page_content[:700]}\n\n"
                f"Relevant policy evidence:\n{policy_text}"
            )
        return "\n\n---\n\n".join(parts)
