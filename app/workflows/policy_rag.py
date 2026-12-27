import json
import math
import os
import re
from time import monotonic
from typing import Any, Iterator, Literal, TypedDict

from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph

from app.retrieval.policy_vector_store import PolicyVectorStore
from app.workflows.chat_model import build_chat_model


class Evidence(TypedDict):
    citation_id: int
    source_document: str
    section: str
    page: int
    content: str
    score: float
    start_index: int
    chunk_number: int


class PolicyRAGState(TypedDict, total=False):
    question: str
    limit: int
    evidence: list[Evidence]
    evidence_sufficient: bool
    answer: str
    citations: list[Evidence]
    filters: dict[str, str | None]
    context_chars: int
    history: list[dict[str, Any]]
    retrieval_question: str
    sensitive_access_denied: bool
    chart: dict[str, Any]


class PolicyRAGWorkflow:
    """A grounded LangGraph workflow for answering policy questions."""

    def __init__(
        self,
        vector_store: PolicyVectorStore | None = None,
        chat_model: ChatOpenAI | None = None,
        min_similarity_score: float | None = None,
    ):
        self.vector_store = vector_store or PolicyVectorStore()
        self.chat_model = chat_model
        self.streaming_chat_model: ChatOpenAI | None = None
        self.min_similarity_score = (
            min_similarity_score
            if min_similarity_score is not None
            else float(os.getenv("RAG_MIN_SIMILARITY_SCORE", "0.4"))
        )
        self.max_evidence = int(os.getenv("RAG_MAX_EVIDENCE", "8"))
        self.max_context_chars = int(os.getenv("RAG_MAX_CONTEXT_CHARS", "12000"))
        self.retrieval_candidates = int(os.getenv("RAG_RETRIEVAL_CANDIDATES", "20"))
        self.graph = self._build_graph()

    def ask(
        self,
        question: str,
        limit: int = 5,
        filters: dict[str, str | None] | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> PolicyRAGState:
        """Run retrieval, evidence validation, and grounded answer generation."""
        source_reply = self._source_followup(question, history or [])
        if source_reply is not None:
            return source_reply
        return self.graph.invoke(
            {
                "question": question,
                "limit": limit,
                "filters": filters or {},
                "history": history or [],
            }
        )

    def _build_graph(self):
        builder = StateGraph(PolicyRAGState)
        builder.add_node("retrieve_evidence", self._retrieve_evidence)
        builder.add_node("optimize_context", self._optimize_context)
        builder.add_node("validate_evidence", self._validate_evidence)
        builder.add_node("generate_answer", self._generate_answer)
        builder.add_node("respond_insufficient", self._respond_insufficient)

        builder.add_edge(START, "retrieve_evidence")
        builder.add_edge("retrieve_evidence", "optimize_context")
        builder.add_edge("optimize_context", "validate_evidence")
        builder.add_conditional_edges(
            "validate_evidence",
            self._route_after_validation,
            {
                "generate_answer": "generate_answer",
                "respond_insufficient": "respond_insufficient",
            },
        )
        builder.add_edge("generate_answer", END)
        builder.add_edge("respond_insufficient", END)
        return builder.compile()

    def _retrieve_evidence(self, state: PolicyRAGState) -> PolicyRAGState:
        requested = max(1, min(state.get("limit", 5), self.max_evidence))
        candidate_limit = max(
            requested,
            min(self.retrieval_candidates, requested * 3),
        )
        merged_results: dict[tuple[str, int, int, str], tuple[Any, float]] = {}
        retrieval_question = self._contextualized_question(
            state["question"], state.get("history", [])
        )
        for query_number, retrieval_query in enumerate(
            self._retrieval_queries(retrieval_question)
        ):
            results = self.vector_store.search_with_scores(
                retrieval_query, candidate_limit, state.get("filters")
            )
            for document, score in results:
                key = (
                    str(document.metadata.get("source_document", "Unknown source")),
                    int(document.metadata.get("page", 0)),
                    int(document.metadata.get("start_index", 0)),
                    document.page_content,
                )
                adjusted_score = float(score) * (1.0 if query_number == 0 else 0.99)
                existing = merged_results.get(key)
                if existing is None or adjusted_score > existing[1]:
                    merged_results[key] = (document, adjusted_score)

        results = sorted(
            merged_results.values(), key=lambda item: item[1], reverse=True
        )[: self.retrieval_candidates]
        evidence: list[Evidence] = []

        for citation_id, (document, score) in enumerate(results, start=1):
            metadata = document.metadata
            evidence.append(
                {
                    "citation_id": citation_id,
                    "source_document": metadata["source_document"],
                    "section": metadata["section"],
                    "page": metadata["page"],
                    "content": document.page_content,
                    "score": float(score),
                    "start_index": int(document.metadata.get("start_index", 0)),
                    "chunk_number": int(document.metadata.get("chunk_number", 0)),
                }
            )
        return {"evidence": evidence, "retrieval_question": retrieval_question}

    @staticmethod
    def _contextualized_question(question: str, history: list[dict[str, str]]) -> str:
        """Use prior turns for referential follow-ups, not independent questions."""
        if not history or not PolicyRAGWorkflow._needs_history_context(question):
            return question
        recent = history[-2:]
        context = "\n".join(
            f"Previous user question: {turn['user']}\n"
            f"Previous answer: {turn['assistant'][:800]}"
            for turn in recent
        )
        return f"{context}\nCurrent follow-up question: {question}"

    @staticmethod
    def _needs_history_context(question: str) -> bool:
        """Recognize common follow-up wording that depends on earlier turns."""
        normalized = question.casefold().strip()
        return bool(
            re.search(
                r"\b(?:it|its|they|them|their|this|that|these|those|there|"
                r"same|also|instead|too|either|former|latter)\b|"
                r"\b(?:what|how)\s+about\b|"
                r"\b(?:and|but)\s+(?:what|how|when|where|why)\b|"
                r"\b(?:tell|show|explain)\s+me\s+more\b",
                normalized,
            )
        )

    @staticmethod
    def _retrieval_queries(question: str) -> list[str]:
        """Add a targeted maintenance-table query when natural wording is vague."""
        queries = [question]
        normalized = question.casefold()
        if PolicyRAGWorkflow._chart_requested(question) and re.search(
            r"\bservice\s+intervals?\b", normalized
        ):
            queries.append(
                f"{question} service record 1st free service 2nd free service "
                "3rd free service kilometres days months"
            )
        asks_for_timing = any(
            term in normalized
            for term in ("change", "replace", "schedule", "timeline", "when", "service")
        )
        if "oil" in normalized and asks_for_timing:
            queries.append(
                f"{question} periodical maintenance engine oil replace oil filter "
                "front fork oil schedule km months"
            )
        return queries

    def _optimize_context(self, state: PolicyRAGState) -> PolicyRAGState:
        """Deduplicate and diversify evidence inside a bounded prompt budget.

        Long-document accuracy comes from retrieving a small set of directly
        relevant passages, not from placing the complete document in the model
        context. Section diversity also prevents adjacent overlapping chunks
        from crowding out a fact located elsewhere in the document.
        """
        requested = max(1, min(state.get("limit", 5), self.max_evidence))
        selected: list[Evidence] = []
        seen_content: set[str] = set()
        location_counts: dict[tuple[str, str, int], int] = {}
        deferred: list[Evidence] = []
        context_chars = 0

        merged_evidence = self._merge_maintenance_evidence(state.get("evidence", []))
        ranking_question = state.get("retrieval_question", state["question"])
        requested = min(requested, len(merged_evidence))
        ranked_evidence = sorted(
            merged_evidence,
            key=lambda item: self._evidence_priority(ranking_question, item),
            reverse=True,
        )
        list_question = bool(
            re.search(
                r"\b(rights|types|kinds|steps|requirements|categories)\b",
                ranking_question,
                re.I,
            )
        )
        for item in ranked_evidence:
            fingerprint = re.sub(r"\W+", " ", item["content"].casefold()).strip()
            if not fingerprint or fingerprint in seen_content:
                continue
            location = (item["source_document"], item["section"], item["page"])
            if list_question:
                location_limit = 3
            elif "maintenance" in item["section"].casefold():
                location_limit = 2
            else:
                location_limit = 1
            if location_counts.get(location, 0) >= location_limit:
                deferred.append(item)
                continue
            if self._append_within_budget(selected, item, context_chars, requested):
                selected.append(item)
                seen_content.add(fingerprint)
                location_counts[location] = location_counts.get(location, 0) + 1
                context_chars += len(item["content"])

        for item in deferred:
            if len(selected) >= requested:
                break
            fingerprint = re.sub(r"\W+", " ", item["content"].casefold()).strip()
            if fingerprint in seen_content:
                continue
            if self._append_within_budget(selected, item, context_chars, requested):
                selected.append(item)
                seen_content.add(fingerprint)
                context_chars += len(item["content"])

        for citation_id, item in enumerate(selected, start=1):
            item["citation_id"] = citation_id
        return {"evidence": selected, "context_chars": context_chars}

    _ordinal_aliases = {
        "first": "1st",
        "second": "2nd",
        "third": "3rd",
        "fourth": "4th",
        "fifth": "5th",
        "sixth": "6th",
        "seventh": "7th",
        "eighth": "8th",
        "ninth": "9th",
        "tenth": "10th",
    }

    @classmethod
    def _evidence_priority(
        cls, question: str, item: Evidence
    ) -> tuple[int, int, float]:
        """Prefer explicitly requested schedule rows over generic passages.

        Embedding similarity can rank a generic passage above a schedule row.
        Mapping words such as ``third`` to ``3rd`` keeps numbered manuals and
        tables aligned with natural-language questions without disturbing the
        normal vector ranking when no ordinal is present.
        """
        question_words = set(re.findall(r"\b[a-z]+\b", question.casefold()))
        requested = {
            numeric
            for word, numeric in cls._ordinal_aliases.items()
            if word in question_words
        }
        requested.update(re.findall(r"\b\d+(?:st|nd|rd|th)\b", question.casefold()))
        content = item["content"].casefold()
        ordinal_matches = sum(
            bool(re.search(rf"\b{re.escape(ordinal)}\b", content))
            for ordinal in requested
        )
        oil_priority = 0
        if "oil" in question.casefold():
            if ("engine oil" in content or "engline oil" in content) and (
                "replace" in content or "periodical maintenance" in content
            ):
                oil_priority = 5
            elif "engine oil" in content or "engline oil" in content:
                oil_priority = 4
            elif "front fork oil" in content:
                oil_priority = 3
            elif "oil level" in content:
                oil_priority = 2
            elif "lubricant" in content or "oil" in content:
                oil_priority = 1
        return ordinal_matches, oil_priority, item["score"]

    @staticmethod
    def _merge_maintenance_evidence(evidence: list[Evidence]) -> list[Evidence]:
        """Join split table fragments from the same maintenance page.

        Layout PDFs commonly separate a table's column headings from its rows.
        Treating those fragments as one citation preserves the km/month columns
        needed to interpret inspection and replacement markers.
        """
        regular: list[Evidence] = []
        tables: dict[tuple[str, str, int], list[Evidence]] = {}
        for item in evidence:
            if "maintenance" not in item["section"].casefold():
                regular.append(item)
                continue
            key = (item["source_document"], item["section"], item["page"])
            tables.setdefault(key, []).append(item)

        merged = list(regular)
        for items in tables.values():
            ordered = sorted(
                items,
                key=lambda item: (
                    item.get("start_index", 0),
                    item.get("chunk_number", 0),
                ),
            )
            content = "\n\n".join(dict.fromkeys(item["content"] for item in ordered))
            strongest = max(items, key=lambda item: item["score"])
            combined = dict(strongest)
            combined["content"] = content
            combined["score"] = max(item["score"] for item in items)
            combined["start_index"] = min(item.get("start_index", 0) for item in items)
            merged.append(combined)  # type: ignore[arg-type]
        return merged

    def _append_within_budget(
        self,
        selected: list[Evidence],
        item: Evidence,
        context_chars: int,
        requested: int,
    ) -> bool:
        if len(selected) >= requested:
            return False
        return context_chars + len(item["content"]) <= self.max_context_chars

    def _validate_evidence(self, state: PolicyRAGState) -> PolicyRAGState:
        """Refuse to generate when no retrieval result is relevant enough."""
        evidence = state.get("evidence", [])
        best_score = max((item["score"] for item in evidence), default=0.0)
        return {
            "evidence_sufficient": bool(evidence)
            and best_score >= self.min_similarity_score
        }

    @staticmethod
    def _route_after_validation(
        state: PolicyRAGState,
    ) -> Literal["generate_answer", "respond_insufficient"]:
        if state["evidence_sufficient"]:
            return "generate_answer"
        return "respond_insufficient"

    def _generate_answer(self, state: PolicyRAGState) -> PolicyRAGState:
        evidence = state["evidence"]
        deterministic_chart = self._policy_chart_from_evidence(
            state["question"], evidence
        )
        if deterministic_chart:
            answer = self._answer_for_chart(
                deterministic_chart["title"], state["question"], evidence
            )
            citation_ids = set(deterministic_chart["citation_ids"])
            citation_ids.update(
                int(value) for value in self._citation_pattern.findall(answer)
            )
            citations = [
                item for item in evidence if item["citation_id"] in citation_ids
            ]
            return {
                "answer": answer,
                "citations": citations,
                "chart": deterministic_chart,
            }
        response = self._model().invoke(
            self._messages(state["question"], evidence, state.get("history", []))
        )
        answer = str(response.content).strip()
        answer = self._retry_evidence_dump(
            state["question"], evidence, state.get("history", []), answer
        )
        answer = self._retry_code_answer(
            state["question"], evidence, state.get("history", []), answer
        )
        answer, chart = self._extract_bar_chart(state["question"], answer)
        answer = self._attach_missing_citations(answer, evidence)
        cited_ids = {int(value) for value in self._citation_pattern.findall(answer)}
        citations = [item for item in evidence if item["citation_id"] in cited_ids]

        # A response without citations cannot meet the product's answer + source
        # + section + evidence contract, even when retrieval itself succeeded.
        if not citations:
            return {
                "answer": (
                    "I found potentially relevant evidence, but could not produce "
                    "a properly cited answer. Please refine the question or inspect "
                    "the retrieved policy evidence."
                ),
                "citations": [],
            }
        grounded_chart = self._ground_chart(chart, citations)
        if grounded_chart:
            answer = self._answer_for_chart(
                grounded_chart["title"], state["question"], evidence, answer
            )
        return {
            "answer": answer,
            "citations": citations,
            "chart": grounded_chart,
        }

    def stream(
        self,
        question: str,
        limit: int = 5,
        filters: dict[str, str | None] | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream answer tokens and report measured retrieval/TTFT latency."""
        started = monotonic()
        source_reply = self._source_followup(question, history or [])
        if source_reply is not None:
            now = monotonic()
            yield {"type": "token", "content": source_reply["answer"]}
            yield {
                "type": "done",
                **source_reply,
                "metrics": self._latency_metrics(
                    started, now, now, now,
                    {"evidence": source_reply["citations"]},
                ),
            }
            return
        state: PolicyRAGState = {
            "question": question,
            "limit": limit,
            "filters": filters or {},
            "history": history or [],
        }
        state.update(self._retrieve_evidence(state))
        state.update(self._optimize_context(state))
        retrieval_finished = monotonic()
        state.update(self._validate_evidence(state))
        if not state["evidence_sufficient"]:
            result = self._respond_insufficient(state)
            answer = result["answer"]
            now = monotonic()
            yield {"type": "token", "content": answer}
            yield {
                "type": "done",
                "answer": answer,
                "citations": [],
                "metrics": self._latency_metrics(
                    started, retrieval_finished, now, now, state
                ),
            }
            return

        deterministic_chart = self._policy_chart_from_evidence(
            question, state["evidence"]
        )
        if deterministic_chart:
            answer = self._answer_for_chart(
                deterministic_chart["title"], question, state["evidence"]
            )
            citation_ids = set(deterministic_chart["citation_ids"])
            citation_ids.update(
                int(value) for value in self._citation_pattern.findall(answer)
            )
            citations = [
                item
                for item in state["evidence"]
                if item["citation_id"] in citation_ids
            ]
            now = monotonic()
            yield {"type": "token", "content": answer}
            yield {
                "type": "done",
                "answer": answer,
                "citations": citations,
                "chart": deterministic_chart,
                "metrics": self._latency_metrics(
                    started, retrieval_finished, now, now, state
                ),
            }
            return

        answer_parts: list[str] = []
        initial_stream: list[str] = []
        stream_released = False
        withheld_invalid_stream = False
        first_token_at: float | None = None
        for chunk in self._model(streaming=True).stream(
            self._messages(question, state["evidence"], state.get("history", []))
        ):
            content = self._chunk_text(chunk.content)
            if not content:
                continue
            answer_parts.append(content)
            if first_token_at is None:
                first_token_at = monotonic()
            if not stream_released:
                initial_stream.append(content)
                initial_text = "".join(initial_stream)
                if (
                    not self._expects_code(question)
                    and self._looks_like_code_answer(initial_text)
                ):
                    withheld_invalid_stream = True
                    initial_stream.clear()
                    break
                if self._looks_like_evidence_dump(initial_text):
                    withheld_invalid_stream = True
                    initial_stream.clear()
                    break
                if len(initial_text) >= 80:
                    stream_released = True
                    yield {"type": "token", "content": initial_text}
                    initial_stream.clear()
            else:
                yield {"type": "token", "content": content}

        answer = "".join(answer_parts).strip()
        answer = self._retry_evidence_dump(
            question, state["evidence"], state.get("history", []), answer
        )
        answer = self._retry_code_answer(
            question, state["evidence"], state.get("history", []), answer
        )
        if withheld_invalid_stream or not stream_released:
            yield {"type": "token", "content": answer}
        answer, chart = self._extract_bar_chart(question, answer)
        answer = self._attach_missing_citations(answer, state["evidence"])
        cited_ids = {int(value) for value in self._citation_pattern.findall(answer)}
        citations = [
            item for item in state["evidence"] if item["citation_id"] in cited_ids
        ]
        if not citations:
            answer = (
                "I found potentially relevant evidence, but could not produce "
                "a properly cited answer. Please refine the question or inspect "
                "the retrieved policy evidence."
            )
        grounded_chart = self._ground_chart(chart, citations)
        if grounded_chart:
            answer = self._answer_for_chart(
                grounded_chart["title"], question, state["evidence"], answer
            )
        completed = monotonic()
        if first_token_at is None:
            first_token_at = completed
        yield {
            "type": "done",
            "answer": answer,
            "citations": citations,
            "chart": grounded_chart,
            "metrics": self._latency_metrics(
                started, retrieval_finished, first_token_at, completed, state
            ),
        }

    @staticmethod
    def _source_followup(
        question: str, history: list[dict[str, Any]]
    ) -> PolicyRAGState | None:
        """Answer a request for earlier citations without regenerating the answer."""
        if not history:
            return None
        citation_request = re.fullmatch(
            r"(?:please\s+)?(?:cite|show|list|provide)(?:\s+me)?\s+"
            r"(?:the\s+)?(?:documents?|sources?|citations?)"
            r"(?:\s+and\s+sections?)?"
            r"(?:\s+for\s+(?:your|the|that|previous|last)\s+answer)?[.!?]*",
            question.strip(),
            re.I,
        )
        if not citation_request:
            return None
        citations = history[-1].get("citations") or []
        if not citations:
            return {
                "answer": (
                    "I don't have the source labels saved for that earlier answer. "
                    "Please ask the original question again to get cited sources."
                ),
                "citations": [],
            }
        lines = ["Sources for the previous answer:"]
        for item in citations:
            lines.append(
                f"- {item['source_document']} — {item['section']} "
                f"[{item['citation_id']}]"
            )
        return {"answer": "\n".join(lines), "citations": citations}

    @staticmethod
    def _looks_like_evidence_dump(answer: str) -> bool:
        return bool(
            re.search(
                r"(?im)^\s*(?:```[\w+-]*\s*)?(?:\[\d+\]|\d+)?\s*"
                r"Source:\s*.+?\|\s*Section:",
                answer,
            )
        )

    def _retry_evidence_dump(
        self,
        question: str,
        evidence: list[Evidence],
        history: list[dict[str, str]],
        answer: str,
    ) -> str:
        if not self._looks_like_evidence_dump(answer):
            return answer
        messages = self._messages(question, evidence, history)
        messages.append(("assistant", answer))
        messages.append(
            (
                "human",
                "That copied the source excerpts instead of answering my question. "
                "Give a concise answer in your own words, covering the relevant "
                "points supported by the evidence, with citations. Do not include "
                "Source, Section, or Page headers.",
            )
        )
        retry = str(self._model().invoke(messages).content).strip()
        if self._looks_like_evidence_dump(retry):
            return (
                "I found relevant evidence, but could not produce a reliable "
                "summary. Please try again."
            )
        return retry

    @staticmethod
    def _looks_like_code_answer(answer: str) -> bool:
        text = answer.lstrip()
        return bool(
            text.startswith("```")
            or re.match(
                r"^(?:def\s+[a-z_]\w*\s*\(|class\s+[A-Z_]\w*\b|"
                r"(?:from\s+\S+\s+import|import\s+\S+)|print\s*\()",
                text,
            )
        )

    @staticmethod
    def _expects_code(question: str) -> bool:
        return bool(
            re.search(
                r"\b(?:write|generate|create|show|provide|give|implement|debug|fix)"
                r"\b.{0,50}\b(?:code|python|script|function|program)\b|"
                r"\b(?:python code|code snippet|script)\b",
                question,
                re.I | re.S,
            )
        )

    def _retry_code_answer(
        self,
        question: str,
        evidence: list[Evidence],
        history: list[dict[str, str]],
        answer: str,
    ) -> str:
        if self._expects_code(question) or not self._looks_like_code_answer(answer):
            return answer
        messages = self._messages(question, evidence, history)
        messages.extend(
            [
                ("assistant", answer),
                (
                    "human",
                    "Your previous response was an unsolicited code block. Answer "
                    "the current policy question directly in concise, plain natural "
                    "language, using only the supplied evidence and citations. Do "
                    "not include code, a function, or a Markdown code fence.",
                ),
            ]
        )
        retry = str(self._model().invoke(messages).content).strip()
        if self._looks_like_code_answer(retry) or self._looks_like_evidence_dump(retry):
            return (
                "I found relevant policy evidence, but could not produce a reliable "
                "natural-language answer. Please try again."
            )
        return retry

    _citation_pattern = re.compile(r"\[(\d+)\]")

    @classmethod
    def _attach_missing_citations(cls, answer: str, evidence: list[Evidence]) -> str:
        """Ground uncited factual lines by matching them back to evidence.

        Small fine-tuned models can answer from the prompt correctly while
        occasionally omitting the requested ``[n]`` syntax. Numeric overlap is
        weighted heavily so maintenance intervals map to the exact table row.
        """
        evidence_tokens = [cls._citation_tokens(item["content"]) for item in evidence]
        repaired: list[str] = []
        for line in answer.splitlines():
            stripped = line.strip()
            is_factual = stripped.startswith(("-", "*")) or stripped.endswith(".")
            if not stripped or not is_factual or cls._citation_pattern.search(line):
                repaired.append(line)
                continue

            line_words, line_numbers = cls._citation_tokens(line)
            best_id = 0
            best_score = 0
            for item, (words, numbers) in zip(evidence, evidence_tokens, strict=True):
                number_overlap = len(line_numbers & numbers)
                if line_numbers and number_overlap == 0:
                    continue
                score = (number_overlap * 5) + len(line_words & words)
                if score > best_score:
                    best_id = item["citation_id"]
                    best_score = score
            if best_id and best_score >= 2:
                line = f"{line.rstrip()} [{best_id}]"
            repaired.append(line)
        return "\n".join(repaired)

    @staticmethod
    def _citation_tokens(text: str) -> tuple[set[str], set[str]]:
        normalized = re.sub(r"(?<=\d),(?=\d)", "", text.casefold())
        tokens = set(re.findall(r"\b[a-z0-9]+(?:\.\d+)?\b", normalized))
        numbers = {token for token in tokens if re.fullmatch(r"\d+(?:\.\d+)?", token)}
        stop_words = {
            "about",
            "after",
            "before",
            "change",
            "does",
            "following",
            "from",
            "into",
            "should",
            "that",
            "their",
            "these",
            "this",
            "with",
            "provided",
        }
        words = {
            token
            for token in tokens
            if token not in numbers and token not in stop_words
        }
        return words, numbers

    @staticmethod
    def _respond_insufficient(_: PolicyRAGState) -> PolicyRAGState:
        return {
            "answer": (
                "I could not find sufficiently relevant, source-backed evidence for "
                "that question in the indexed policy documents."
            ),
            "citations": [],
        }

    def _model(self, *, streaming: bool = False) -> ChatOpenAI:
        if self.chat_model is not None:
            return self.chat_model
        if streaming:
            if self.streaming_chat_model is None:
                self.streaming_chat_model = build_chat_model(streaming=True)
            return self.streaming_chat_model
        self.chat_model = build_chat_model()
        return self.chat_model

    @classmethod
    def _messages(
        cls,
        question: str,
        evidence: list[Evidence],
        history: list[dict[str, str]] | None = None,
    ) -> list[tuple[str, str]]:
        chart_instruction = ""
        if cls._chart_requested(question):
            chart_instruction = (
                "\nThe user requested a bar chart. In the written answer, put each "
                "plotted fact on its own line as `Descriptive category: number "
                "unit [citation]`; replace `Descriptive category` with the actual "
                "category and never output the literal words `Label` or "
                "`Descriptive category`. Use one measurement unit per chart. "
                "For a service-interval chart, plot only explicitly numbered "
                "service-record entries (such as 1st, 2nd, or 3rd service). Exclude "
                "individual maintenance-task intervals, inspection schedules, "
                "oil top-up checks, and month values unless specifically requested. "
                "After the answer, add exactly one final line beginning "
                "`BAR_CHART_JSON:` followed by compact JSON with this shape: "
                '{"title":"...","unit":"...","points":'
                '[{"label":"...","value":0}]}. Use 2-20 points, numeric values, '
                "and only facts supported by the supplied evidence. Do not put the "
                "JSON in a Markdown code fence."
            )
        messages: list[tuple[str, str]] = [
            (
                "system",
                "You are an enterprise policy assistant. Answer only from the "
                "provided evidence. Do not add facts, advice, or sources that are "
                "not present. If evidence does not directly answer the question, "
                "say so. Answer in your own words; do not reproduce the evidence "
                "blocks or their Source, Section, and Page headers. Do not output "
                "code, code fences, or a script unless the user "
                "explicitly asks for code. Answer policy questions in concise, "
                "plain natural language. Never assign "
                "responsibility unless the evidence explicitly "
                "does. Focus strictly on the subject requested; do not summarize "
                "unrelated rows merely because they share an evidence passage. For "
                "broad timeline questions, organize only the requested subject's "
                "replacement, inspection, specification, and caution details. Do "
                "not convert a table marker into a frequency unless the evidence or "
                "its readable table interpretation explicitly supports it. Cite "
                "every factual statement as [1] or [1][2]. Prefer short paragraphs "
                "over bullet points; do not turn the whole answer into a bullet list "
                "unless the user asks for one or the information is inherently a "
                "list or table. For each distinct topic, begin the paragraph with a "
                "bold Markdown topic prefix followed by a colon, such as "
                "**Eligibility:** or **Timing:**, then continue the sentence naturally. "
                "Do not put every sentence on its own bullet. Place each citation "
                "immediately after its statement.",
            ),
        ]
        for turn in (history or [])[-3:]:
            messages.append(("human", turn["user"]))
            messages.append(("assistant", turn["assistant"]))
        messages.append(
            (
                "human",
                f"Current question: {question}{chart_instruction}\n\n"
                f"Evidence for this turn:\n{cls._format_evidence(evidence)}",
            )
        )
        return messages

    _bar_chart_marker = re.compile(
        r"(?:\n|^)BAR_CHART_JSON:\s*(\{.*\})\s*$", re.DOTALL
    )

    @staticmethod
    def _chart_requested(question: str) -> bool:
        return bool(
            re.search(
                r"\b(?:bar\s+chart|chart|graph|plot|visuali[sz](?:e|ation))\b",
                question,
                re.I,
            )
        )

    @classmethod
    def _extract_bar_chart(
        cls, question: str, answer: str
    ) -> tuple[str, dict[str, Any] | None]:
        """Parse and validate a model-suggested chart without trusting its markup."""
        if not cls._chart_requested(question):
            return answer, None
        match = cls._bar_chart_marker.search(answer)
        if not match:
            return answer, cls._bar_chart_from_cited_lines(question, answer)
        visible_answer = answer[: match.start()].rstrip()
        try:
            payload = json.loads(match.group(1))
        except (json.JSONDecodeError, TypeError):
            return visible_answer, cls._bar_chart_from_cited_lines(
                question, visible_answer
            )
        if not isinstance(payload, dict):
            return visible_answer, cls._bar_chart_from_cited_lines(
                question, visible_answer
            )
        title = str(payload.get("title", "")).strip()[:120]
        unit = str(payload.get("unit", "")).strip()[:24]
        raw_points = payload.get("points")
        if not title or not isinstance(raw_points, list):
            return visible_answer, cls._bar_chart_from_cited_lines(
                question, visible_answer
            )
        points: list[dict[str, str | float]] = []
        labels_seen: set[str] = set()
        for point in raw_points[:20]:
            if not isinstance(point, dict):
                continue
            label = str(point.get("label", "")).strip()[:80]
            value = point.get("value")
            if (
                not label
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                continue
            normalized_label = label.casefold()
            if normalized_label in labels_seen:
                return visible_answer, cls._bar_chart_from_cited_lines(
                    question, visible_answer
                )
            labels_seen.add(normalized_label)
            points.append({"label": label, "value": float(value)})
        if len(points) < 2:
            return visible_answer, cls._bar_chart_from_cited_lines(
                question, visible_answer
            )
        return visible_answer, {
            "type": "bar",
            "title": title,
            "unit": unit or None,
            "points": points,
            "citation_ids": [],
        }

    @classmethod
    def _bar_chart_from_cited_lines(
        cls, question: str, answer: str
    ) -> dict[str, Any] | None:
        """Recover chart data when the model emits plotted lines but omits JSON."""
        line_pattern = re.compile(
            r"^\s*(?P<label>[^:\n]{1,80}):\s*"
            r"(?P<value>-?\d[\d,]*(?:\.\d+)?)\s*"
            r"(?P<unit>[^\[\n]*?)\s*"
            r"(?P<citations>(?:\[\d+\]\s*)+)\s*$"
        )
        parsed: list[tuple[str, float, str]] = []
        for line in answer.splitlines():
            match = line_pattern.match(line)
            if not match:
                continue
            try:
                value = float(match.group("value").replace(",", ""))
            except ValueError:
                continue
            if not math.isfinite(value):
                continue
            parsed.append(
                (
                    match.group("label").strip(),
                    value,
                    match.group("unit").strip()[:24],
                )
            )
        if not 2 <= len(parsed) <= 20:
            return None

        units = {unit.casefold() for _, _, unit in parsed if unit}
        if len(units) > 1:
            return None
        unit = next((unit for _, _, unit in parsed if unit), "")
        labels = [label for label, _, _ in parsed]
        normalized_labels = [label.casefold() for label in labels]
        if len(set(normalized_labels)) != len(normalized_labels):
            label_stem = "Interval" if "interval" in question.casefold() else "Value"
            labels = [f"{label_stem} {index}" for index in range(1, len(parsed) + 1)]

        subject_match = re.search(
            r"\b(?:of|for)\s+(.+?)(?:[?.!]|$)", question, re.I
        )
        title = (
            subject_match.group(1).strip().capitalize()
            if subject_match
            else "Requested values"
        )
        return {
            "type": "bar",
            "title": title[:120],
            "unit": unit or None,
            "points": [
                {"label": labels[index], "value": value}
                for index, (_, value, _) in enumerate(parsed)
            ],
            "citation_ids": [],
        }

    @staticmethod
    def _ground_chart(
        chart: dict[str, Any] | None, citations: list[Evidence]
    ) -> dict[str, Any] | None:
        if not chart or not citations:
            return None
        evidence_numbers = {
            float(token.replace(",", ""))
            for item in citations
            for token in re.findall(r"-?\d[\d,]*(?:\.\d+)?", item["content"])
        }
        if any(
            not any(
                math.isclose(float(point["value"]), value, rel_tol=0, abs_tol=1e-9)
                for value in evidence_numbers
            )
            for point in chart["points"]
        ):
            return None
        return {
            **chart,
            "citation_ids": [item["citation_id"] for item in citations],
        }

    @classmethod
    def _policy_chart_from_evidence(
        cls, question: str, evidence: list[Evidence]
    ) -> dict[str, Any] | None:
        """Extract numbered service intervals directly from maintenance records."""
        normalized = question.casefold()
        if not cls._chart_requested(question):
            return None
        asks_engine_oil_replacement = (
            "engine" in normalized
            and "oil" in normalized
            and any(term in normalized for term in ("replace", "replacement"))
        )
        if asks_engine_oil_replacement:
            replacement_points: list[dict[str, str | float]] = []
            replacement_citations: list[int] = []
            replacement_pattern = re.compile(
                r"engine[ -]oil:\s*replace at\s*(.*?)\s*km\b", re.I
            )
            for item in evidence:
                match = replacement_pattern.search(item["content"])
                if not match:
                    continue
                distances = re.findall(r"\d[\d,]*", match.group(1))
                if len(distances) < 2:
                    continue
                replacement_citations.append(item["citation_id"])
                for index, distance in enumerate(distances[:20], start=1):
                    replacement_points.append(
                        {
                            "label": f"Replacement {index}",
                            "value": float(distance.replace(",", "")),
                        }
                    )
            if len(replacement_points) >= 2:
                return {
                    "type": "bar",
                    "title": "Engine-oil replacement intervals",
                    "unit": "km",
                    "points": replacement_points,
                    "citation_ids": list(dict.fromkeys(replacement_citations)),
                }

        if "service" not in normalized:
            return None
        points: dict[str, float] = {}
        citation_ids: list[int] = []
        pattern = re.compile(
            r"\b(\d+(?:st|nd|rd|th))\s+(?:free\s+)?service\*?\s*"
            r"(?:[:\-–—]\s*)?([\d,]+)\s*kms?\b",
            re.I,
        )
        for item in evidence:
            matches = pattern.findall(item["content"])
            if not matches:
                continue
            citation_ids.append(item["citation_id"])
            for ordinal, distance in matches:
                points.setdefault(
                    f"{ordinal.casefold()} service",
                    float(distance.replace(",", "")),
                )
        if len(points) < 2:
            return None
        ordered = sorted(
            points.items(),
            key=lambda item: int(re.match(r"\d+", item[0]).group()),
        )[:20]
        return {
            "type": "bar",
            "title": "Service intervals",
            "unit": "km",
            "points": [
                {"label": label, "value": value} for label, value in ordered
            ],
            "citation_ids": list(dict.fromkeys(citation_ids)),
        }

    @classmethod
    def _answer_for_chart(
        cls,
        title: str,
        question: str,
        evidence: list[Evidence],
        existing_answer: str = "",
    ) -> str:
        """Keep supporting oil notes while replacing plotted lines with a summary."""
        answer = (
            f"Created the requested {title} bar chart from the cited policy evidence."
        )
        return answer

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

    @staticmethod
    def _latency_metrics(
        started: float,
        retrieval_finished: float,
        first_token_at: float,
        completed: float,
        state: PolicyRAGState,
    ) -> dict[str, int]:
        return {
            "retrieval_ms": round((retrieval_finished - started) * 1000),
            "ttft_ms": round((first_token_at - started) * 1000),
            "total_ms": round((completed - started) * 1000),
            "context_chars": state.get("context_chars", 0),
            "evidence_count": len(state.get("evidence", [])),
        }

    @staticmethod
    def _format_evidence(evidence: list[Evidence]) -> str:
        blocks = []
        for item in evidence:
            location = f"Section: {item['section']}"
            if item["page"]:
                location += f" | Page: {item['page']}"
            blocks.append(
                f"[{item['citation_id']}] Source: {item['source_document']} | "
                f"{location}\n{item['content']}"
            )
        return "\n\n".join(blocks)
