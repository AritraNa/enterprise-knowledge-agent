import os
import re
from collections import Counter, defaultdict

from langchain_core.documents import Document

from app.retrieval.employee_vector_store import EmployeeVectorStore
from app.workflows.policy_rag import Evidence, PolicyRAGState, PolicyRAGWorkflow


class EmployeeRAGWorkflow(PolicyRAGWorkflow):
    """Grounded LangGraph answers over indexed employee records."""

    def __init__(self, vector_store: EmployeeVectorStore | None = None, **kwargs):
        kwargs.setdefault(
            "min_similarity_score",
            float(os.getenv("RAG_MIN_EMPLOYEE_SIMILARITY_SCORE", "0.4")),
        )
        super().__init__(
            vector_store=vector_store or EmployeeVectorStore(),
            **kwargs,
        )
        # Employee directory questions can intentionally return many records;
        # do not apply the tighter long-policy prompt cap to this workflow.
        self.max_evidence = int(os.getenv("RAG_MAX_EMPLOYEE_EVIDENCE", "50"))
        self.retrieval_candidates = self.max_evidence
        self.max_context_chars = int(
            os.getenv("RAG_MAX_EMPLOYEE_CONTEXT_CHARS", "50000")
        )

    def ask(
        self,
        question: str,
        limit: int = 5,
        filters: dict[str, str | None] | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> PolicyRAGState:
        """Route structured employee analytics to Neo4j, otherwise run RAG."""
        filters = filters or {}
        intent = self._analytics_intent(question)
        if intent:
            if not filters.get("include_sensitive"):
                return self._respond_insufficient({"sensitive_access_denied": True})
            return self._run_salary_analytics(intent)
        return super().ask(question, limit, filters, history)

    @staticmethod
    def _analytics_intent(question: str) -> dict[str, float | str] | None:
        """Recognize numeric salary analytics that embeddings should not answer."""
        if not re.search(r"\b(average|mean)\b", question, re.I) or not re.search(
            r"\b(salary|compensation|pay|ctc|lpa|wage)\b", question, re.I
        ):
            return None
        patterns = (
            (r"\b(?:more than|over|greater than)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", ">"),
            (r"\b(?:at least|minimum of)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", ">="),
            (r"\b(?:less than|under)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", "<"),
            (r"\b(?:at most|maximum of)\s+(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", "<="),
        )
        for pattern, operator in patterns:
            if match := re.search(pattern, question, re.I):
                return {"operator": operator, "experience_years": float(match.group(1))}
        return None

    def _run_salary_analytics(self, intent: dict[str, float | str]) -> PolicyRAGState:
        operator = str(intent["operator"])
        years = float(intent["experience_years"])
        query = f"""
        MATCH (employee:Employee)
        WHERE employee.experience_years {operator} $experience_years
          AND employee.salary_lpa IS NOT NULL
        RETURN employee.id AS employee_id, employee.name AS name,
               employee.experience_years AS experience_years,
               employee.salary_lpa AS salary_lpa
        ORDER BY employee.name
        """
        with self.vector_store.driver.session() as session:
            rows = session.run(query, experience_years=years).data()

        evidence: list[Evidence] = []
        for citation_id, row in enumerate(rows, start=1):
            evidence.append(
                {
                    "citation_id": citation_id,
                    "source_document": "Employee directory",
                    "section": f"Employee record: {row['name']} ({row['employee_id']})",
                    "page": 0,
                    "content": (
                        f"Employee: {row['name']}\n"
                        f"Experience years: {row['experience_years']}\n"
                        f"Salary: {row['salary_lpa']} LPA"
                    ),
                    "score": 1.0,
                }
            )
        if not evidence:
            return {
                "answer": "No employee records have both a salary and the requested experience range.",
                "citations": [],
            }

        average = sum(float(row["salary_lpa"]) for row in rows) / len(rows)
        comparison = f"{operator} {years:g} years"
        source_list = ", ".join(
            f"{row['name']} ({row['salary_lpa']:g} LPA) [{index}]"
            for index, row in enumerate(rows, start=1)
        )
        return {
            "answer": (
                f"The average salary for employees with experience {comparison} is "
                f"{average:.2f} LPA, based on {len(rows)} employees: {source_list}."
            ),
            "citations": evidence,
        }

    def _retrieve_evidence(self, state: PolicyRAGState) -> PolicyRAGState:
        if self._requests_sensitive_data(state["question"]) and not state.get(
            "filters", {}
        ).get("include_sensitive"):
            return {"evidence": [], "sensitive_access_denied": True}
        include_sensitive = bool(state.get("filters", {}).get("include_sensitive"))
        requested_limit = (
            self.max_evidence
            if self._chart_requested(state["question"])
            or (
                include_sensitive
                and self._requests_sensitive_data(state["question"])
            )
            else state.get("limit", 5)
        )
        retrieval_question = self._contextualized_question(
            state["question"], state.get("history", [])
        )
        results = self.vector_store.search_with_scores(
            retrieval_question,
            requested_limit,
            filters=state.get("filters"),
            include_sensitive=include_sensitive,
        )
        evidence: list[Evidence] = []

        for citation_id, (document, score) in enumerate(results, start=1):
            evidence.append(self._employee_evidence(document, score, citation_id))
        return {
            "evidence": evidence,
            "retrieval_question": retrieval_question,
            "limit": requested_limit,
        }

    @staticmethod
    def _requests_sensitive_data(question: str) -> bool:
        return bool(
            re.search(r"\b(salary|compensation|pay|ctc|lpa|wage)\b", question, re.I)
        )

    @staticmethod
    def _respond_insufficient(state: PolicyRAGState) -> PolicyRAGState:
        if state.get("sensitive_access_denied"):
            return {
                "answer": (
                    "Compensation data is restricted. Your role needs permission "
                    "to view compensation. Contact your organization administrator."
                ),
                "citations": [],
            }
        return PolicyRAGWorkflow._respond_insufficient(state)

    @staticmethod
    def _employee_evidence(
        document: Document, score: float, citation_id: int
    ) -> Evidence:
        metadata = document.metadata
        name = document.page_content.splitlines()[0].removeprefix("Employee: ")
        employee_id = metadata["employee_id"]
        return {
            "citation_id": citation_id,
            "source_document": "Employee directory",
            "section": f"Employee record: {name} ({employee_id})",
            "page": 0,
            "content": document.page_content,
            "score": float(score),
        }

    def _generate_answer(self, state: PolicyRAGState) -> PolicyRAGState:
        evidence = state["evidence"]
        deterministic_chart = self._employee_chart_from_evidence(
            state["question"], evidence
        )
        if deterministic_chart:
            dimension = deterministic_chart["title"].casefold()
            record_count = int(deterministic_chart.pop("_record_count", len(evidence)))
            return {
                "answer": (
                    f"Created the requested {dimension} bar chart from "
                    f"{record_count} matching employee records."
                ),
                "citations": evidence,
                "chart": deterministic_chart,
            }
        messages = [
                (
                    "system",
                    "You are an enterprise employee-directory assistant. "
                    "Answer only from the provided employee records. Do not add or infer facts, skills, roles, reporting relationships, compensation, or contact details that are not supported by the records. "
                    "You may perform calculations and aggregations using values explicitly present in the provided records when the user's question requires them. This includes average, sum, total, minimum, maximum, count, difference, percentage, grouping, and comparison. "
                    "When performing a calculation, use only values explicitly present in the provided employee records and include every record matching the user's requested criteria. Do not silently exclude matching records or estimate, infer, or substitute missing values. "
                    "If required values are missing, clearly state that the calculation cannot be completed accurately from the available evidence. "
                    "Show the relevant values used in the calculation when useful for verification. Clearly distinguish calculated results from values directly stated in the records. "
                    "Cite every factual statement using evidence numbers such as [1] or [1][2]. For calculated values, cite the evidence containing all underlying values used in the calculation. "
                    "If the records do not contain enough information to answer the question or perform the requested calculation reliably, say so. "
                    "For an authorized compensation question, include every matching employee record relevant to the requested calculation or result. Do not omit a matching record or claim a count unless the evidence establishes it.",
                ),
            ]
        for turn in state.get("history", [])[-3:]:
            messages.append(("human", turn["user"]))
            messages.append(("assistant", turn["assistant"]))
        messages.append(
            (
                "human",
                f"Current question: {state['question']}"
                f"{self._employee_chart_instruction(state['question'])}\n\n"
                f"Employee records for this turn:\n{self._format_evidence(evidence)}",
            )
        )
        response = self._model().invoke(messages)
        answer = str(response.content).strip()
        answer, chart = self._extract_bar_chart(state["question"], answer)
        cited_ids = {int(value) for value in self._citation_pattern.findall(answer)}
        citations = [item for item in evidence if item["citation_id"] in cited_ids]
        # A source list is still returned when a model omits inline [1] markers.
        # This keeps the answer usable while preserving the retrieved evidence.
        citations = citations or evidence
        return {
            "answer": answer,
            "citations": citations,
            "chart": self._ground_chart(chart, citations),
        }

    @classmethod
    def _employee_chart_from_evidence(
        cls, question: str, evidence: list[Evidence]
    ) -> dict | None:
        """Build common employee charts from records instead of model arithmetic."""
        if not cls._chart_requested(question) or not evidence:
            return None
        normalized = question.casefold()
        salary_requested = bool(
            re.search(r"\b(salary|compensation|pay|ctc|lpa|wage)\b", normalized)
        )
        if salary_requested:
            grouping_field = (
                "Location"
                if "location" in normalized or "office" in normalized
                else "Job title"
                if "job title" in normalized or "role" in normalized
                else "Department"
            )
            filtered = cls._filter_chart_evidence(
                question, evidence, grouping_field
            )
            return cls._salary_chart(filtered, grouping_field)
        field: str | None = None
        title = ""
        if "department" in normalized:
            field, title = "Department", "Employee count by department"
        elif "location" in normalized or "office" in normalized:
            field, title = "Location", "Employee count by location"
        elif "skill" in normalized:
            field, title = "Skills", "Employees by skill"
        elif "job title" in normalized or "role" in normalized:
            field, title = "Job title", "Employee count by job title"
        elif "experience" in normalized:
            filtered = cls._filter_chart_evidence(question, evidence, "Experience")
            return cls._experience_chart(filtered)
        if not field:
            return None

        evidence = cls._filter_chart_evidence(question, evidence, field)
        counts: Counter[str] = Counter()
        skill_labels: dict[str, str] = {}
        for item in evidence:
            value = cls._record_field(item["content"], field)
            if not value:
                continue
            values = [part.strip() for part in value.split(",")] if field == "Skills" else [value]
            if field == "Skills":
                for part in values:
                    key = re.sub(r"[^a-z0-9]+", "", part.casefold())
                    if not key:
                        continue
                    skill_labels.setdefault(key, part)
                    counts[key] += 1
            else:
                counts.update(part for part in values if part)
        points = [
            {
                "label": skill_labels.get(label, label),
                "value": float(value),
            }
            for label, value in counts.most_common(20)
        ]
        if not points:
            return None
        return {
            "type": "bar",
            "title": title,
            "unit": "employees",
            "points": points,
            "citation_ids": [item["citation_id"] for item in evidence],
            "_record_count": len(evidence),
        }

    @classmethod
    def _experience_chart(cls, evidence: list[Evidence]) -> dict | None:
        buckets = Counter()
        order = ("Under 2 years", "2–4 years", "5–7 years", "8+ years")
        for item in evidence:
            value = cls._record_field(item["content"], "Experience")
            match = re.search(r"\d+(?:\.\d+)?", value or "")
            if not match:
                continue
            years = float(match.group())
            label = (
                order[0] if years < 2 else order[1] if years < 5 else order[2] if years < 8 else order[3]
            )
            buckets[label] += 1
        points = [
            {"label": label, "value": float(buckets[label])}
            for label in order
            if buckets[label]
        ]
        if not points:
            return None
        return {
            "type": "bar",
            "title": "Employee experience distribution",
            "unit": "employees",
            "points": points,
            "citation_ids": [item["citation_id"] for item in evidence],
            "_record_count": len(evidence),
        }

    @classmethod
    def _salary_chart(
        cls, evidence: list[Evidence], grouping_field: str = "Department"
    ) -> dict | None:
        salaries: defaultdict[str, list[float]] = defaultdict(list)
        for item in evidence:
            group = cls._record_field(item["content"], grouping_field)
            salary = cls._record_field(item["content"], "Salary")
            match = re.search(r"\d+(?:\.\d+)?", salary or "")
            if group and match:
                salaries[group].append(float(match.group()))
        points = [
            {"label": label, "value": round(sum(values) / len(values), 2)}
            for label, values in sorted(salaries.items())
        ]
        if not points:
            return None
        return {
            "type": "bar",
            "title": f"Average salary by {grouping_field.casefold()}",
            "unit": "LPA",
            "points": points,
            "citation_ids": [item["citation_id"] for item in evidence],
            "_record_count": len(evidence),
        }

    @classmethod
    def _filter_chart_evidence(
        cls, question: str, evidence: list[Evidence], dimension_field: str
    ) -> list[Evidence]:
        """Apply explicit employee values mentioned alongside a grouping request."""
        filtered = list(evidence)
        question_text = question.casefold()
        for field in ("Department", "Location", "Job title", "Skills"):
            if field == dimension_field:
                continue
            values: dict[str, str] = {}
            for item in evidence:
                raw_value = cls._record_field(item["content"], field)
                if not raw_value:
                    continue
                parts = raw_value.split(",") if field == "Skills" else [raw_value]
                for value in parts:
                    clean = value.strip()
                    if clean:
                        values.setdefault(clean.casefold(), clean)
            mentioned = {
                normalized
                for normalized, value in values.items()
                if re.search(
                    rf"(?<!\w){re.escape(value.casefold())}(?!\w)",
                    question_text,
                )
            }
            if not mentioned:
                continue
            filtered = [
                item
                for item in filtered
                if cls._record_matches(item["content"], field, mentioned)
            ]
        return filtered

    @classmethod
    def _record_matches(
        cls, content: str, field: str, expected: set[str]
    ) -> bool:
        value = cls._record_field(content, field)
        if not value:
            return False
        actual = (
            {part.strip().casefold() for part in value.split(",")}
            if field == "Skills"
            else {value.casefold()}
        )
        return bool(actual & expected)

    @staticmethod
    def _record_field(content: str, field: str) -> str | None:
        match = re.search(rf"^{re.escape(field)}:\s*(.+)$", content, re.I | re.M)
        return match.group(1).strip() if match else None

    @classmethod
    def _employee_chart_instruction(cls, question: str) -> str:
        if not cls._chart_requested(question):
            return ""
        return (
            "\nThe user requested a bar chart. In the written answer, put each "
            "plotted fact on its own line as `Label: number unit [citation]`. "
            "After the answer, add exactly one final line beginning "
            "`BAR_CHART_JSON:` followed by compact JSON shaped as "
            '{"title":"...","unit":"...","points":'
            '[{"label":"...","value":0}]}. Use 2-20 numeric points and only '
            "values calculated from the provided employee records. Do not use a "
            "Markdown code fence."
        )
