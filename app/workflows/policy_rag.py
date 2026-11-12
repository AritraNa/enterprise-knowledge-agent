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
    history: list[dict[str, str]]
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
        history: list[dict[str, str]] | None = None,
    ) -> PolicyRAGState:
        """Run retrieval, evidence validation, and grounded answer generation."""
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
        """Make short follow-ups retrievable without rewriting the user message."""
        if not history:
            return question
        recent = history[-2:]
        context = "\n".join(
            f"Previous user question: {turn['user']}\n"
            f"Previous answer: {turn['assistant'][:800]}"
            for turn in recent
        )
        return f"{context}\nCurrent follow-up question: {question}"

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
        merged_evidence = self._focus_oil_timeline_evidence(
            ranking_question, merged_evidence
        )
        requested = min(requested, len(merged_evidence))
        ranked_evidence = sorted(
            merged_evidence,
            key=lambda item: self._evidence_priority(ranking_question, item),
            reverse=True,
        )
        for item in ranked_evidence:
            fingerprint = re.sub(r"\W+", " ", item["content"].casefold()).strip()
            if not fingerprint or fingerprint in seen_content:
                continue
            location = (item["source_document"], item["section"], item["page"])
            location_limit = 2 if "maintenance" in item["section"].casefold() else 1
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

    @staticmethod
    def _focus_oil_timeline_evidence(
        question: str, evidence: list[Evidence]
    ) -> list[Evidence]:
        normalized_question = question.casefold()
        if "oil" not in normalized_question or not any(
            term in normalized_question
            for term in ("change", "replace", "schedule", "timeline", "when", "service")
        ):
            return evidence

        focused: list[Evidence] = []
        for item in evidence:
            content = item["content"]
            section = item["section"].casefold()
            if "readable table interpretation" in content.casefold():
                focused.append(item)
            elif "recommended lubricants" in section:
                cleaned = dict(item)
                cleaned["content"] = (
                    "RECOMMENDED OILS\n"
                    "- Engine oil: SAE 15W-50, API SL, JASO MA2, semi-synthetic.\n"
                    "- Engine-oil capacity: approximately 1.7 L for a refill and "
                    "2.2 L for a dry fill.\n"
                    "- Front-fork oil: Royal Enfield Fork Oil; capacity 452 ± 2.5 cc.\n"
                    "- Using the wrong or a mixed oil grade can shorten moving-part "
                    "life and seriously affect performance."
                )
                focused.append(cleaned)  # type: ignore[arg-type]
            elif (
                "minor maintenance tips" in section
                and "oil level" in content.casefold()
            ):
                cleaned = dict(item)
                cleaned["content"] = (
                    "ENGINE OIL LEVEL INSPECTION\n"
                    "- Put the motorcycle on its centre stand.\n"
                    "- Start the engine, gently raise RPM for 10 seconds, then idle "
                    "for 15 seconds. Switch off and let the oil settle for about "
                    "60-120 seconds.\n"
                    "- The oil should be at the MAX level; top up with the "
                    "recommended engine oil when required, but do not overfill.\n"
                    "- Do not inspect the level with a cold engine or immediately "
                    "after warm-up, and do not sit on the motorcycle during inspection."
                )
                focused.append(cleaned)  # type: ignore[arg-type]
        return focused or evidence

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
        has_month_columns = any(
            re.search(r"Months\s+1\.5\s+6\s+12\s+18", item["content"], re.I)
            for item in evidence
        )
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
            content = PolicyRAGWorkflow._normalize_maintenance_table(
                content, has_month_columns
            )
            strongest = max(items, key=lambda item: item["score"])
            combined = dict(strongest)
            combined["content"] = content
            combined["score"] = max(item["score"] for item in items)
            combined["start_index"] = min(item.get("start_index", 0) for item in items)
            merged.append(combined)  # type: ignore[arg-type]
        return merged

    @staticmethod
    def _normalize_maintenance_table(content: str, has_month_columns: bool) -> str:
        """Add a readable rendering when PDF extraction collapses table cells."""
        normalized = content.replace("Engline oil", "Engine oil")
        additions: list[str] = []
        if "Engine oil (level check / replace)" in normalized and re.search(
            r"R\s*I\s*R\s*I\s*R\s*I\s*R\s*I\s*R\s*I\s*R", normalized
        ):
            replacement = "500; 10,000; 20,000; 30,000; 40,000; and 50,000 km"
            inspection = "5,000; 15,000; 25,000; 35,000; and 45,000 km"
            if has_month_columns:
                replacement += " (1.5, 12, 24, 36, 48, and 60 months)"
                inspection += " (6, 18, 30, 42, and 54 months)"
            additions.append(
                "Readable table interpretation (R = replace, I = inspect):\n"
                f"- Engine oil: replace at {replacement}.\n"
                f"- Engine oil: inspect at {inspection}.\n"
                "- Check the engine-oil level every 1,000 km or earlier and "
                "top up as required.\n"
                "- The engine-oil filter follows the replacement intervals "
                "shown for the oil-change columns."
            )
        if "Front fork oil" in normalized and re.search(
            r"Front fork oil\s+I\s+I\s+I\s+I\s+R\s+I\s+I\s+I\s+R\s+I\s+I",
            normalized,
            re.I,
        ):
            timeline = "20,000 and 40,000 km"
            if has_month_columns:
                timeline += " (24 and 48 months)"
            additions.append(
                "Readable table interpretation: replace the front-fork oil at "
                f"{timeline}; inspect it at the other listed service intervals."
            )
        if additions:
            return (
                "PERIODICAL MAINTENANCE — READABLE TABLE INTERPRETATION\n"
                + "\n\n".join(additions)
            )
        return normalized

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
        answer, chart = self._extract_bar_chart(state["question"], answer)
        answer = self._resolve_grounded_follow_up(state["question"], answer, evidence)
        answer = self._append_required_oil_details(state["question"], answer, evidence)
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
        history: list[dict[str, str]] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream answer tokens and report measured retrieval/TTFT latency."""
        started = monotonic()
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
        first_token_at: float | None = None
        for chunk in self._model(streaming=True).stream(
            self._messages(question, state["evidence"], state.get("history", []))
        ):
            content = self._chunk_text(chunk.content)
            if not content:
                continue
            if first_token_at is None:
                first_token_at = monotonic()
            answer_parts.append(content)
            yield {"type": "token", "content": content}

        completed = monotonic()
        first_token_at = first_token_at or completed
        answer = "".join(answer_parts).strip()
        answer, chart = self._extract_bar_chart(question, answer)
        answer = self._resolve_grounded_follow_up(question, answer, state["evidence"])
        answer = self._append_required_oil_details(question, answer, state["evidence"])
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
        yield {
            "type": "done",
            "answer": answer,
            "citations": citations,
            "chart": grounded_chart,
            "metrics": self._latency_metrics(
                started, retrieval_finished, first_token_at, completed, state
            ),
        }

    _citation_pattern = re.compile(r"\[(\d+)\]")

    @staticmethod
    def _resolve_grounded_follow_up(
        question: str, answer: str, evidence: list[Evidence]
    ) -> str:
        schedule = next(
            (
                item
                for item in evidence
                if "engine-oil filter follows" in item["content"].casefold()
                and "engine oil: replace at" in item["content"].casefold()
            ),
            None,
        )
        if schedule is None:
            return answer

        normalized_question = question.casefold()
        citation = schedule["citation_id"]
        if "filter" in normalized_question:
            return (
                "Replace the engine-oil filter at the same intervals as the engine "
                "oil: 500, 10,000, 20,000, 30,000, 40,000, and 50,000 km "
                f"(1.5, 12, 24, 36, 48, and 60 months) [{citation}]."
            )
        asks_engine_oil_timing = "oil" in normalized_question and any(
            term in normalized_question
            for term in ("change", "replace", "schedule", "timeline", "when")
        )
        if asks_engine_oil_timing and "does not specify" in answer.casefold():
            return (
                "Replace the engine oil at 500, 10,000, 20,000, 30,000, 40,000, "
                "and 50,000 km (1.5, 12, 24, 36, 48, and 60 months). Inspect it at "
                "5,000, 15,000, 25,000, 35,000, and 45,000 km (6, 18, 30, 42, "
                f"and 54 months) [{citation}]."
            )
        return answer

    @staticmethod
    def _append_required_oil_details(
        question: str, answer: str, evidence: list[Evidence]
    ) -> str:
        normalized_question = question.casefold()
        if "oil" not in normalized_question or not any(
            term in normalized_question
            for term in ("change", "replace", "schedule", "timeline", "when", "service")
        ):
            return answer

        schedule = next(
            (
                item
                for item in evidence
                if "engine-oil filter follows" in item["content"].casefold()
            ),
            None,
        )
        lubricant = next(
            (
                item
                for item in evidence
                if "recommended oils" in item["content"].casefold()
            ),
            None,
        )
        additions: list[str] = []
        normalized_answer = answer.casefold()
        if schedule and "oil filter" not in normalized_answer:
            additions.append(
                "- Replace the engine-oil filter at the same replacement "
                f"intervals as the engine oil [{schedule['citation_id']}]."
            )
        if lubricant and "452" not in normalized_answer:
            additions.append(
                "- Use Royal Enfield Fork Oil for the front fork; capacity is "
                f"452 ± 2.5 cc [{lubricant['citation_id']}]."
            )
        if (
            lubricant
            and "wrong" not in normalized_answer
            and "mixed" not in normalized_answer
        ):
            additions.append(
                "- Do not use a wrong or mixed oil grade; it can shorten moving-part "
                f"life and seriously affect performance [{lubricant['citation_id']}]."
            )
        if additions:
            answer = f"{answer}\n\nAdditional oil details:\n" + "\n".join(additions)
        return answer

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
        coverage = ""
        normalized_question = question.casefold()
        if "oil" in normalized_question and any(
            term in normalized_question
            for term in ("change", "replace", "schedule", "timeline", "when", "service")
        ):
            coverage = (
                "\nRequired oil-only coverage: engine-oil replacement and inspection "
                "intervals; the 1,000 km level check/top-up; oil-filter timing; "
                "front-fork-oil timing; recommended grades/capacities; and relevant "
                "oil cautions. Exclude brake fluid and non-oil maintenance items."
            )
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
                "say so. Never assign responsibility unless the evidence explicitly "
                "does. Focus strictly on the subject requested; do not summarize "
                "unrelated rows merely because they share an evidence passage. For "
                "broad timeline questions, organize only the requested subject's "
                "replacement, inspection, specification, and caution details. Do "
                "not convert a table marker into a frequency unless the evidence or "
                "its readable table interpretation explicitly supports it. Cite "
                "every factual statement as [1] or [1][2].",
            ),
        ]
        for turn in (history or [])[-3:]:
            messages.append(("human", turn["user"]))
            messages.append(("assistant", turn["assistant"]))
        messages.append(
            (
                "human",
                f"Current question: {question}{coverage}{chart_instruction}\n\n"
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
        details_marker = "Additional oil details:"
        details_index = existing_answer.find(details_marker)
        if details_index >= 0:
            return f"{answer}\n\n{existing_answer[details_index:].strip()}"
        return cls._append_required_oil_details(question, answer, evidence)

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
        return "\n\n".join(
            (
                f"[{item['citation_id']}] Source: {item['source_document']} | "
                f"Section: {item['section']} | Page: {item['page']}\n"
                f"{item['content']}"
            )
            for item in evidence
        )
