import os
import re
from collections.abc import Iterable, Iterator
from typing import Any, TypedDict

from langchain_core.documents import Document
from langchain_openai import ChatOpenAI

from app.retrieval.policy_vector_store import PolicyVectorStore
from app.workflows.chat_model import build_chat_model


class EmptyComplianceResponseError(RuntimeError):
    """The model returned no user-visible assessment."""


class IncompleteComplianceResponseError(RuntimeError):
    """The model stopped before completing its assessment."""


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
    ) -> dict[str, Any]:
        early_assessment, messages, evidence = self._prepare_review(
            document_name, candidate_chunks, instructions
        )
        if early_assessment is not None:
            return {"assessment": early_assessment, "citations": []}
        assessment = self._assessment_text(self._model().invoke(messages))
        return self._assessment_result(assessment, evidence)

    def stream(
        self,
        document_name: str,
        candidate_chunks: list[Document],
        instructions: str = "",
    ) -> Iterator[dict[str, Any]]:
        """Emit provisional model text, then the completed assessment and citations."""
        early_assessment, messages, evidence = self._prepare_review(
            document_name, candidate_chunks, instructions
        )
        if early_assessment is not None:
            yield {"type": "token", "content": early_assessment}
            yield {"type": "done", "assessment": early_assessment, "citations": []}
            return

        parts: list[str] = []
        finish_reason: str | None = None
        for chunk in self._model().stream(messages):
            metadata = getattr(chunk, "response_metadata", {}) or {}
            finish_reason = metadata.get("finish_reason") or finish_reason
            content = self._chunk_text(getattr(chunk, "content", ""))
            if content:
                parts.append(content)
                yield {"type": "token", "content": content}

        assessment = self._validate_assessment("".join(parts).strip(), finish_reason)
        yield {"type": "done", **self._assessment_result(assessment, evidence)}

    def _prepare_review(
        self,
        document_name: str,
        candidate_chunks: list[Document],
        instructions: str,
    ) -> tuple[str | None, list[tuple[str, str]], list[ComplianceEvidence]]:
        if not candidate_chunks:
            return "I could not extract reviewable text from the uploaded document.", [], []

        # A document question needs the document's actual rows. Comparing a
        # handful of sampled rows with unrelated policies can hide the answer.
        if "?" in instructions and not re.search(
            r"\b(policy|policies|compliance|comply|requirement|clause)\b",
            instructions,
            re.IGNORECASE,
        ):
            return None, self._document_question_messages(
                document_name, candidate_chunks, instructions
            ), []

        sampled_chunks = self._sample_chunks(candidate_chunks, focus=instructions)
        evidence = self._retrieve_policy_evidence(sampled_chunks)
        if not evidence:
            return (
                "I could not find relevant indexed policy evidence to compare with "
                f"{document_name}. Upload the governing policies first, then try again."
            ), [], []
        return None, self._comparison_messages(
            document_name, sampled_chunks, instructions, evidence
        ), evidence

    @staticmethod
    def _assessment_result(
        assessment: str, evidence: list[ComplianceEvidence]
    ) -> dict[str, Any]:
        cited_ids = {int(value) for value in re.findall(r"\[(\d+)\]", assessment)}
        return {
            "assessment": assessment,
            "citations": [
                item for item in evidence if item["citation_id"] in cited_ids
            ],
        }

    def _comparison_messages(
        self,
        document_name: str,
        sampled_chunks: list[Document],
        instructions: str,
        evidence: list[ComplianceEvidence],
    ) -> list[tuple[str, str]]:
        return [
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

    def _document_question_messages(
        self,
        document_name: str,
        candidate_chunks: list[Document],
        instructions: str,
    ) -> list[tuple[str, str]]:
        table_rows = self._format_pdf_table_rows(candidate_chunks)
        excerpts = self._format_uploaded_excerpts(
            candidate_chunks, instructions, max_chars=6_000 if table_rows else 18_000
        )
        return [
            (
                "system",
                "Answer each question directly using only the uploaded document. "
                "Give exact values and timestamps from the relevant rows, and cite "
                "the uploaded page number for each finding. PDF table cells may be "
                "split across lines; use the normalized table rows for numbers "
                "when present. Check event labels against numeric values. "
                "Do not invent thresholds, reverse chronological order, or claim "
                "that a row is missing when it appears in the excerpts. Answer "
                "each question in one short bullet. Use at most 120 words total. "
                "If a value is unclear, say so.",
            ),
            (
                "human",
                f"Uploaded document: {document_name}\n"
                f"Questions: {instructions}\n\n"
                f"Normalized table rows:\n{table_rows or 'None extracted'}\n\n"
                f"Uploaded excerpts:\n{excerpts}",
            ),
        ]

    @staticmethod
    def _assessment_text(response: object) -> str:
        assessment = str(getattr(response, "content", "") or "").strip()
        finish_reason = getattr(response, "response_metadata", {}).get("finish_reason")
        return ComplianceReviewWorkflow._validate_assessment(assessment, finish_reason)

    @staticmethod
    def _validate_assessment(assessment: str, finish_reason: str | None) -> str:
        if not assessment:
            if finish_reason == "length":
                raise EmptyComplianceResponseError(
                    "The compliance model used its entire output budget before "
                    "writing an answer."
                )
            raise EmptyComplianceResponseError("The compliance model returned no answer.")
        if finish_reason == "length":
            raise IncompleteComplianceResponseError(
                "The compliance model stopped before completing its answer."
            )
        return assessment

    @staticmethod
    def _chunk_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        return str(content or "")

    @classmethod
    def _format_uploaded_excerpts(
        cls, chunks: list[Document], focus: str, max_chars: int = 18_000
    ) -> str:
        selected = chunks
        if sum(len(chunk.page_content) for chunk in chunks) > max_chars:
            selected = cls._sample_chunks(chunks, limit=12, focus=focus)
        parts = []
        remaining = max_chars
        for chunk in selected:
            location = f"page {chunk.metadata.get('page') or 'unknown'}"
            section = chunk.metadata.get("section")
            if section and section != f"Page {chunk.metadata.get('page')}":
                location += f" | {section}"
            excerpt = chunk.page_content[:remaining]
            if not excerpt:
                break
            parts.append(f"[{location}]\n{excerpt}")
            remaining -= len(excerpt)
        return "\n\n".join(parts)

    @staticmethod
    def _normalize_pdf_cell(value: str | None) -> str:
        compact = re.sub(r"\s+", "", value or "")
        # Some narrow PDF cells extract 3.8 as "38\n." and 115 as "11\n5".
        if compact.endswith(".") and compact[:-1].isdigit() and len(compact) > 2:
            return f"{compact[:-2]}.{compact[-2]}"
        return compact

    @classmethod
    def _format_pdf_table_rows(cls, chunks: list[Document]) -> str:
        source_path = chunks[0].metadata.get("source_path") if chunks else None
        if not source_path or not str(source_path).casefold().endswith(".pdf"):
            return ""

        import pymupdf

        columns = (
            "time", "capacity_tph", "feed_moisture_percent", "feed_d95_mm",
            "product_fineness_r90", "specific_power_kwh_per_t",
            "inlet_gas_temp_c", "outlet_gas_temp_c", "mill_delta_p_mbar",
            "table_tip_speed_m_per_s", "hydraulic_pressure_bar", "event",
        )
        rows: list[str] = []
        with pymupdf.open(source_path) as pdf:
            for page_number, page in enumerate(pdf, start=1):
                for table in page.find_tables().tables:
                    extracted = table.extract()
                    if not extracted or len(extracted[0]) != len(columns):
                        continue
                    header = "".join(cls._normalize_pdf_cell(cell).casefold()
                                     for cell in extracted[0])
                    if "times" not in header or "mois" not in header:
                        continue
                    for cells in extracted[1:]:
                        if len(cells) != len(columns):
                            continue
                        values = [cls._normalize_pdf_cell(cell) for cell in cells]
                        if not re.fullmatch(r"\d{1,2}:\d{2}", values[0]):
                            continue
                        row = " | ".join(
                            f"{name}={value}" for name, value in zip(columns, values)
                        )
                        rows.append(f"page {page_number} | {row}")
        return "\n".join(rows)[:8_000]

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
            # OpenRouter counts hidden reasoning against max_tokens. This
            # review needs user-visible findings rather than a reasoning trace.
            base_url = os.getenv("CHAT_BASE_URL") or os.getenv("OLLAMA_BASE_URL", "")
            extra_body = (
                {"reasoning": {"effort": "none"}}
                if "openrouter.ai" in base_url.casefold()
                else None
            )
            self.chat_model = build_chat_model(
                timeout_seconds=float(
                    os.getenv("COMPLIANCE_MODEL_TIMEOUT_SECONDS", "300")
                ),
                max_tokens=int(os.getenv("COMPLIANCE_MODEL_MAX_TOKENS", "4096")),
                max_retries=0,
                extra_body=extra_body,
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
