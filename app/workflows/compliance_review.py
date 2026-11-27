import os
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

        sampled_chunks = self._sample_chunks(candidate_chunks, focus=instructions)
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
If the review focus asks a question, answer it directly from the uploaded
excerpts first. Name the uploaded page and timestamp when relevant. The
uploaded excerpts are a sample: never claim the whole document lacks a fact
solely because it is absent from those excerpts.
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
    def _sample_chunks(
        chunks: list[Document], limit: int = 6, focus: str = ""
    ) -> list[Document]:
        """Keep broad coverage while including excerpts relevant to the focus."""
        sample_count = min(limit, len(chunks))
        if not sample_count:
            return []
        indexes = [
            round(index * (len(chunks) - 1) / max(sample_count - 1, 1))
            for index in range(sample_count)
        ]
        ignored_words = {
            "about", "after", "any", "are", "does", "during", "from",
            "have", "how", "into", "point", "that", "the", "there", "time",
            "what", "when", "where", "whether", "which", "with",
        }
        terms = [
            word[:6]
            for word in re.findall(r"[a-z0-9]+", focus.casefold())
            if len(word) >= 4 and word not in ignored_words
        ]
        if terms:
            scores = [
                sum(
                    len(term)
                    for term in terms
                    if term in "".join(re.findall(r"[a-z0-9]+", chunk.page_content.casefold()))
                )
                for chunk in chunks
            ]
            protected: set[int] = set()
            for focused_index in sorted(
                range(len(chunks)), key=lambda index: scores[index], reverse=True
            )[: min(2, sample_count)]:
                if not scores[focused_index]:
                    break
                protected.add(focused_index)
                if focused_index in indexes:
                    continue
                replacement = min(
                    (index for index in indexes if index not in protected),
                    key=lambda index: abs(index - focused_index),
                )
                indexes[indexes.index(replacement)] = focused_index
        return [chunks[index] for index in sorted(indexes)]

    def _model(self) -> ChatOpenAI:
        if self.chat_model is None:
            self.chat_model = build_chat_model(
                timeout_seconds=float(
                    os.getenv("COMPLIANCE_MODEL_TIMEOUT_SECONDS", "300")
                ),
                max_tokens=int(os.getenv("COMPLIANCE_MODEL_MAX_TOKENS", "768")),
                max_retries=0,
            )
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
            policy_parts = []
            for item in policies:
                location = f"{item['source_document']} | {item['section']}"
                if item["page"]:
                    location += f" | page {item['page']}"
                policy_parts.append(
                    f"Policy [{item['citation_id']}] — {location}\n"
                    f"{item['content'][:400]}"
                )
            policy_text = "\n\n".join(policy_parts)
            uploaded_location = (
                f"page {chunk.metadata['page']} | " if chunk.metadata["page"] else ""
            )
            parts.append(
                f"   {packet_number}\n"
                f"Uploaded document excerpt — {uploaded_location}"
                f"{chunk.metadata['section']}\n{chunk.page_content[:500]}\n\n"
                f"Relevant policy evidence:\n{policy_text}"
            )
        return "\n\n---\n\n".join(parts)
