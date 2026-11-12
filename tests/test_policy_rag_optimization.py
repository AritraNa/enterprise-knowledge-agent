import unittest

from langchain_core.documents import Document

from app.workflows.policy_rag import PolicyRAGWorkflow


class FakeVectorStore:
    def __init__(self, results):
        self.results = results
        self.requested_limit = None

    def search_with_scores(self, query, limit=5, filters=None):
        self.requested_limit = limit
        return self.results[:limit]


class FakeChunk:
    def __init__(self, content):
        self.content = content


class FakeModel:
    def invoke(self, messages):
        return FakeChunk("Grounded answer [1]")

    def stream(self, messages):
        yield FakeChunk("Grounded ")
        yield FakeChunk("answer [1]")


def result(content, page, section, score):
    return (
        Document(
            page_content=content,
            metadata={
                "source_document": "policy.pdf",
                "section": section,
                "page": page,
            },
        ),
        score,
    )


class PolicyRAGOptimizationTests(unittest.TestCase):
    def test_service_interval_chart_is_extracted_without_model_arithmetic(self):
        evidence = [
            {
                "citation_id": 1,
                "source_document": "hunter.pdf",
                "section": "Service record",
                "page": 102,
                "content": (
                    "1. 1st Free service: 500 km / 45 Days\n"
                    "2. 2nd Free service - 5,000 kms / 6 Months\n"
                    "3. 3rd Free service* 10,000 km / 12 Months\n"
                    "4. 4th Free service — 15,000 km / 18 Months"
                ),
                "score": 1.0,
            }
        ]

        chart = PolicyRAGWorkflow._policy_chart_from_evidence(
            "Create a bar chart of service intervals", evidence
        )

        self.assertEqual(
            chart["points"],
            [
                {"label": "1st service", "value": 500.0},
                {"label": "2nd service", "value": 5000.0},
                {"label": "3rd service", "value": 10000.0},
                {"label": "4th service", "value": 15000.0},
            ],
        )

    def test_requested_bar_chart_payload_is_validated_and_removed_from_answer(self):
        answer, chart = PolicyRAGWorkflow._extract_bar_chart(
            "Create a bar chart of service intervals",
            (
                "First service: 500 km [1]\nSecond service: 5000 km [1]\n"
                'BAR_CHART_JSON: {"title":"Service intervals","unit":"km",'
                '"points":[{"label":"First service","value":500},'
                '{"label":"Second service","value":5000}]}'
            ),
        )

        self.assertNotIn("BAR_CHART_JSON", answer)
        self.assertEqual(chart["type"], "bar")
        self.assertEqual(chart["points"][1]["value"], 5000.0)

    def test_requested_bar_chart_is_recovered_from_cited_lines_without_json(self):
        answer, chart = PolicyRAGWorkflow._extract_bar_chart(
            "Create a bar chart of service intervals",
            (
                "Label: 450 km [1]\n"
                "Label: 4,900 km [1]\n"
                "Label: 5,000 km [1]\n"
                "Label: 9,900 km [1]\n"
                "Label: 14,900 km [1]\n"
                "Label: 15,000 km [1]\n"
                "Label: 18,000 km [1]\n"
                "Label: 30,000 km [1]"
            ),
        )

        self.assertEqual(answer.splitlines()[0], "Label: 450 km [1]")
        self.assertEqual(chart["title"], "Service intervals")
        self.assertEqual(chart["unit"], "km")
        self.assertEqual(chart["points"][0]["label"], "Interval 1")
        self.assertEqual(chart["points"][1]["value"], 4900.0)
        self.assertEqual(chart["points"][-1]["value"], 30000.0)
        grounded = PolicyRAGWorkflow._ground_chart(
            chart,
            [
                {
                    "citation_id": 1,
                    "source_document": "manual.pdf",
                    "section": "Service schedule",
                    "page": 1,
                    "content": answer,
                    "score": 1.0,
                }
            ],
        )
        self.assertIsNotNone(grounded)
        self.assertEqual(grounded["citation_ids"], [1])

    def test_duplicate_json_labels_fall_back_to_cited_lines(self):
        answer, chart = PolicyRAGWorkflow._extract_bar_chart(
            "Plot engine-oil replacement intervals in kilometres.",
            (
                "Label: 500 km [1]\nLabel: 10,000 km [1]\n"
                'BAR_CHART_JSON: {"title":"Engine-oil replacement intervals",'
                '"unit":"km","points":[{"label":"Label","value":500},'
                '{"label":"Label","value":10000}]}'
            ),
        )

        self.assertNotIn("BAR_CHART_JSON", answer)
        self.assertEqual([point["value"] for point in chart["points"]], [500, 10000])

    def test_engine_oil_chart_uses_only_replacement_intervals(self):
        evidence = [
            {
                "citation_id": 1,
                "source_document": "manual.pdf",
                "section": "Maintenance schedule",
                "page": 1,
                "content": (
                    "Engine oil: replace at 500; 10,000; 20,000; 30,000; "
                    "40,000; 50,000 km (1.5, 12, 24, 36, 48, and 60 months). "
                    "Inspect at 5,000; 15,000; 25,000 km."
                ),
                "score": 1.0,
            }
        ]

        chart = PolicyRAGWorkflow._policy_chart_from_evidence(
            "Plot engine-oil replacement intervals in kilometres.", evidence
        )

        self.assertEqual(
            [point["value"] for point in chart["points"]],
            [500, 10000, 20000, 30000, 40000, 50000],
        )
        self.assertEqual(chart["title"], "Engine-oil replacement intervals")

    def test_uncited_numeric_lines_are_not_recovered_as_a_chart(self):
        _, chart = PolicyRAGWorkflow._extract_bar_chart(
            "Create a bar chart of service intervals",
            "First: 450 km\nSecond: 4,900 km",
        )

        self.assertIsNone(chart)

    def test_chart_payload_is_ignored_when_question_does_not_request_chart(self):
        answer = (
            "The interval is 500 km [1]\n"
            'BAR_CHART_JSON: {"title":"Interval","unit":"km",'
            '"points":[{"label":"One","value":1},{"label":"Two","value":2}]}'
        )

        visible, chart = PolicyRAGWorkflow._extract_bar_chart(
            "When is the service?", answer
        )

        self.assertEqual(visible, answer)
        self.assertIsNone(chart)

    def test_chart_is_rejected_when_a_value_is_not_in_cited_evidence(self):
        chart = {
            "type": "bar",
            "title": "Service intervals",
            "unit": "km",
            "points": [
                {"label": "First", "value": 500.0},
                {"label": "Invented", "value": 4900.0},
            ],
            "citation_ids": [],
        }
        citations = [
            {
                "citation_id": 1,
                "source_document": "manual.pdf",
                "section": "Schedule",
                "page": 1,
                "content": "First service 500 km; second service 5,000 km",
                "score": 1.0,
            }
        ]

        self.assertIsNone(PolicyRAGWorkflow._ground_chart(chart, citations))

    def test_oil_timeline_question_adds_maintenance_table_query(self):
        queries = PolicyRAGWorkflow._retrieval_queries(
            "Tell me all oil-change timelines"
        )

        self.assertEqual(len(queries), 2)
        self.assertIn("front fork oil", queries[1])

    def test_service_interval_chart_adds_service_record_query(self):
        queries = PolicyRAGWorkflow._retrieval_queries(
            "Create a bar chart of service intervals"
        )

        self.assertEqual(len(queries), 2)
        self.assertIn("1st free service", queries[1])
        self.assertIn("3rd free service", queries[1])

    def test_follow_up_retrieval_includes_recent_session_context(self):
        question = PolicyRAGWorkflow._contextualized_question(
            "What about the filter?",
            [
                {
                    "user": "When should I change my Hunter engine oil?",
                    "assistant": "Replace it at the maintenance intervals [1].",
                }
            ],
        )

        self.assertIn("Hunter engine oil", question)
        self.assertIn("Current follow-up question: What about the filter?", question)

    def test_flattened_oil_table_is_made_readable(self):
        content = (
            "Km (x 1,000) 0.5 5 10 15 20 25 30 35 40 45 50\n"
            "1 Engline oil (level check / replace) RIRIRIRIRIR"
        )

        normalized = PolicyRAGWorkflow._normalize_maintenance_table(content, True)

        self.assertIn("replace at 500; 10,000; 20,000", normalized)
        self.assertIn("1.5, 12, 24", normalized)
        self.assertIn("every 1,000 km", normalized)

    def test_missing_citation_is_recovered_from_numeric_evidence(self):
        evidence = [
            {
                "citation_id": 1,
                "source_document": "manual.pdf",
                "section": "Maintenance",
                "page": 85,
                "content": "Replace engine oil at 500 and 10,000 km.",
                "score": 0.9,
                "start_index": 0,
                "chunk_number": 1,
            },
            {
                "citation_id": 2,
                "source_document": "manual.pdf",
                "section": "Maintenance",
                "page": 87,
                "content": "Replace front fork oil at 20,000 and 40,000 km.",
                "score": 0.8,
                "start_index": 0,
                "chunk_number": 2,
            },
        ]

        answer = PolicyRAGWorkflow._attach_missing_citations(
            "- Replace front fork oil at 20,000 and 40,000 km.", evidence
        )

        self.assertTrue(answer.endswith("[2]"))

    def test_required_oil_details_are_not_dropped(self):
        evidence = [
            {
                "citation_id": 1,
                "source_document": "manual.pdf",
                "section": "Maintenance",
                "page": 85,
                "content": "The engine-oil filter follows the replacement intervals.",
                "score": 0.9,
                "start_index": 0,
                "chunk_number": 1,
            },
            {
                "citation_id": 2,
                "source_document": "manual.pdf",
                "section": "Lubricants",
                "page": 24,
                "content": (
                    "RECOMMENDED OILS: Royal Enfield Fork Oil, 452 ± 2.5 cc. "
                    "A wrong or mixed grade can shorten moving-part life."
                ),
                "score": 0.8,
                "start_index": 0,
                "chunk_number": 2,
            },
        ]

        answer = PolicyRAGWorkflow._append_required_oil_details(
            "Give me the oil change timeline", "Engine schedule [1].", evidence
        )

        self.assertIn("engine-oil filter", answer)
        self.assertIn("452 ± 2.5 cc", answer)
        self.assertIn("wrong or mixed", answer)

    def test_filter_follow_up_resolves_from_session_retrieval_evidence(self):
        evidence = [
            {
                "citation_id": 1,
                "source_document": "manual.pdf",
                "section": "Maintenance",
                "page": 85,
                "content": (
                    "Engine oil: replace at 500; 10,000; 20,000; 30,000; "
                    "40,000; and 50,000 km. The engine-oil filter follows "
                    "the replacement intervals shown for the oil-change columns."
                ),
                "score": 0.9,
                "start_index": 0,
                "chunk_number": 1,
            }
        ]

        answer = PolicyRAGWorkflow._resolve_grounded_follow_up(
            "What about the filter?", "The evidence is unclear.", evidence
        )

        self.assertIn("engine-oil filter", answer)
        self.assertIn("10,000", answer)
        self.assertTrue(answer.endswith("[1]."))

    def test_context_is_diverse_deduplicated_and_bounded(self):
        store = FakeVectorStore(
            [
                result("top fact", 1, "Intro", 0.9),
                result("top fact", 1, "Intro", 0.89),
                result("adjacent fact", 1, "Intro", 0.8),
                result("buried fact", 250, "Penalty", 0.79),
            ]
        )
        workflow = PolicyRAGWorkflow(
            vector_store=store,
            chat_model=FakeModel(),
            min_similarity_score=0.1,
        )
        workflow.max_evidence = 3
        workflow.max_context_chars = 100

        state = {"question": "penalty", "limit": 3, "filters": {}}
        state.update(workflow._retrieve_evidence(state))
        state.update(workflow._optimize_context(state))

        self.assertEqual([item["page"] for item in state["evidence"]], [1, 250, 1])
        self.assertEqual([item["citation_id"] for item in state["evidence"]], [1, 2, 3])
        self.assertLessEqual(state["context_chars"], 100)
        self.assertGreater(store.requested_limit, 3)

    def test_stream_reports_ttft_and_final_citations(self):
        store = FakeVectorStore([result("policy fact", 8, "Rules", 0.9)])
        workflow = PolicyRAGWorkflow(
            vector_store=store,
            chat_model=FakeModel(),
            min_similarity_score=0.1,
        )

        events = list(workflow.stream("What is the rule?", limit=1))

        self.assertEqual([event["type"] for event in events], ["token", "token", "done"])
        self.assertEqual(events[-1]["answer"], "Grounded answer [1]")
        self.assertEqual(events[-1]["citations"][0]["page"], 8)
        self.assertIn("ttft_ms", events[-1]["metrics"])
        self.assertEqual(events[-1]["metrics"]["evidence_count"], 1)

    def test_requested_ordinal_promotes_matching_schedule_passage(self):
        store = FakeVectorStore(
            [
                result("Generic service and warranty information", 91, "Warranty", 0.9),
                result(
                    "3rd Free service: 10,000 km / 12 Months",
                    102,
                    "SERVICE / MAINTENANCE RECORD",
                    0.8,
                ),
            ]
        )
        workflow = PolicyRAGWorkflow(
            vector_store=store,
            chat_model=FakeModel(),
            min_similarity_score=0.1,
        )

        state = {
            "question": "When should my third service be?",
            "limit": 2,
            "filters": {},
        }
        state.update(workflow._retrieve_evidence(state))
        state.update(workflow._optimize_context(state))

        self.assertEqual(state["evidence"][0]["page"], 102)
        self.assertEqual(state["evidence"][0]["citation_id"], 1)


if __name__ == "__main__":
    unittest.main()
