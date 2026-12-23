from access_fixtures import AuthenticatedTestCase
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from langchain_core.documents import Document
from openai import APITimeoutError

from app.api import server, uploads as upload_config
from app.api.routes import compliance as compliance_routes
from app.api.resources import services
from app.ingestion.document_importer import KnowledgeDocumentImporter
from app.workflows.compliance_review import (
    ComplianceReviewWorkflow,
    EmptyComplianceResponseError,
    IncompleteComplianceResponseError,
)
from app.workflows.chat_sessions import ChatSessionStore


def _document(content: str, section: str) -> Document:
    return Document(
        page_content=content,
        metadata={"source_document": "policy.pdf", "section": section, "page": 1},
    )


class _VectorStore:
    def search_with_scores(self, query, limit=3, filters=None):
        topic = "Travel" if "travel" in query.casefold() else "Security"
        return [(_document(f"{topic} governing rule", topic), 0.9)]


class ComplianceReviewTests(AuthenticatedTestCase):
    def test_workflow_streams_before_final_citations(self):
        def chunks(_messages):
            yield SimpleNamespace(content="The gap [1]", response_metadata={})
            yield SimpleNamespace(content=" needs review.", response_metadata={"finish_reason": "stop"})

        model = SimpleNamespace(stream=Mock(side_effect=chunks))
        workflow = ComplianceReviewWorkflow(vector_store=_VectorStore(), chat_model=model)
        events = workflow.stream(
            "proposal.pdf", [_document("Proposed security process", "Proposal")]
        )

        self.assertEqual(next(events), {"type": "token", "content": "The gap [1]"})
        self.assertEqual(next(events), {"type": "token", "content": " needs review."})
        done = next(events)
        self.assertEqual(done["type"], "done")
        self.assertEqual(done["assessment"], "The gap [1] needs review.")
        self.assertEqual([item["citation_id"] for item in done["citations"]], [1])

    def test_workflow_stream_rejects_truncated_assessment(self):
        model = SimpleNamespace(stream=Mock(return_value=iter([
            SimpleNamespace(content="Partial answer", response_metadata={"finish_reason": "length"})
        ])))
        workflow = ComplianceReviewWorkflow(vector_store=_VectorStore(), chat_model=model)
        events = workflow.stream("proposal.pdf", [_document("Proposed process", "Proposal")])

        self.assertEqual(next(events)["type"], "token")
        with self.assertRaises(IncompleteComplianceResponseError):
            next(events)

    def test_stream_endpoint_retains_session_document_and_persists_final_turn(self):
        def stream(*_args):
            yield {"type": "token", "content": "Finding [1]"}
            yield {"type": "done", "assessment": "Finding [1]", "citations": [{
                "citation_id": 1, "source_document": "policy.pdf",
                "section": "Security", "page": 1,
            }]}

        workflow = SimpleNamespace(stream=Mock(side_effect=stream))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = ChatSessionStore(db_path=root / "state.db")
            with (
                patch.object(services, "_chat_sessions", sessions),
                patch.object(services, "_compliance_workflow", workflow),
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", root / "uploads"),
                patch.object(KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]),
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
            ):
                client = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"})
                response = client.post(
                    "/v1/compliance/review/stream",
                    data={"session_id": "session-one", "instructions": "Review it"},
                    files={"file": ("proposal.pdf", b"proposal", "application/pdf")},
                )
                events = [json.loads(line) for line in response.text.splitlines()]
                restored = client.get("/v1/chat/sessions/compliance/session-one")
                retained = list((root / "uploads").iterdir())
                sessions.clear("compliance", "session-one")
            sessions.close()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/x-ndjson")
        self.assertEqual([event["type"] for event in events], ["token", "done"])
        self.assertEqual(events[1]["assessment"], "Finding [1]")
        self.assertEqual(events[1]["citations"][0]["section"], "Security")
        self.assertEqual(len(restored.json()["turns"]), 1)
        self.assertEqual(len(retained), 1)

    def test_stream_endpoint_sends_error_after_partial_text_and_removes_ephemeral_upload(self):
        def stream(*_args):
            yield {"type": "token", "content": "Partial"}
            raise IncompleteComplianceResponseError()

        with TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(services, "_compliance_workflow", SimpleNamespace(stream=stream)),
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", root / "uploads"),
                patch.object(KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]),
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
            ):
                response = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"}).post(
                    "/v1/compliance/review/stream",
                    files={"file": ("proposal.pdf", b"proposal", "application/pdf")},
                )
                remaining = list((root / "uploads").iterdir())

        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual([event["type"] for event in events], ["token", "error"])
        self.assertEqual(remaining, [])

    def test_compliance_session_reuses_upload_and_restores_chat(self):
        workflow = SimpleNamespace(review=Mock(return_value={
            "assessment": "The document has an oversize event.", "citations": []
        }))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = ChatSessionStore(db_path=root / "state.db")
            with (
                patch.object(services, "_chat_sessions", sessions),
                patch.object(services, "_compliance_workflow", workflow),
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", root / "uploads"),
                patch.object(KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]) as load_document,
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
            ):
                client = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"})
                first = client.post(
                    "/v1/compliance/review",
                    data={"session_id": "session-one", "instructions": "What happened?"},
                    files={"file": ("proposal.pdf", b"proposal", "application/pdf")},
                )
                retained = list((root / "uploads").iterdir())
                second = client.post(
                    "/v1/compliance/review",
                    data={"session_id": "session-one", "instructions": "And then?"},
                )
                restored = client.get("/v1/chat/sessions/compliance/session-one")
                cleared = client.delete("/v1/chat/sessions/compliance/session-one")
                after_clear = client.get("/v1/chat/sessions/compliance/session-one")
                upload_removed = not retained[0].exists()
            sessions.close()

            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["session_id"], "session-one")
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.json()["document_name"], "proposal.pdf")
            self.assertEqual(load_document.call_count, 2)
            self.assertEqual(workflow.review.call_count, 2)
            self.assertEqual(len(retained), 1)
            self.assertEqual(restored.json()["document_name"], "proposal.pdf")
            self.assertEqual(len(restored.json()["turns"]), 2)
            self.assertEqual(restored.json()["turns"][0]["document_name"], "proposal.pdf")
            self.assertEqual(cleared.status_code, 204)
            self.assertEqual(after_clear.json()["document_name"], None)
            self.assertTrue(upload_removed)

    def test_model_timeout_keeps_session_upload_for_retry(self):
        request = httpx.Request("POST", "http://model.local/v1/chat/completions")
        workflow = SimpleNamespace(review=Mock(side_effect=[
            APITimeoutError(request=request),
            {"assessment": "The retry succeeded.", "citations": []},
        ]))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = ChatSessionStore(db_path=root / "state.db")
            with (
                patch.object(services, "_chat_sessions", sessions),
                patch.object(services, "_compliance_workflow", workflow),
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", root / "uploads"),
                patch.object(KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]),
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
            ):
                client = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"})
                failed = client.post(
                    "/v1/compliance/review",
                    data={"session_id": "session-one", "instructions": "Review it"},
                    files={"file": ("proposal.pdf", b"proposal", "application/pdf")},
                )
                attached = client.get("/v1/chat/sessions/compliance/session-one")
                retained = list((root / "uploads").iterdir())
                retry = client.post(
                    "/v1/compliance/review",
                    data={"session_id": "session-one", "instructions": "Try again"},
                )
                sessions.clear("compliance", "session-one")
            sessions.close()

            self.assertEqual(failed.status_code, 504)
            self.assertEqual(attached.json()["document_name"], "proposal.pdf")
            self.assertEqual(len(retained), 1)
            self.assertEqual(retry.status_code, 200)
            self.assertEqual(retry.json()["assessment"], "The retry succeeded.")

    def test_pdf_table_cells_restore_split_numbers(self):
        normalize = ComplianceReviewWorkflow._normalize_pdf_cell
        self.assertEqual(normalize("11\n5"), "115")
        self.assertEqual(normalize("38\n."), "3.8")
        self.assertEqual(normalize("142\n."), "14.2")

    def test_document_question_uses_all_uploaded_rows_without_policy_search(self):
        class NoPolicySearch:
            def search_with_scores(self, *args, **kwargs):
                raise AssertionError("A document-only question should not search policies")

        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(
            content="At 14:00, feed d95 was 115 mm (page 3)."
        )))
        workflow = ComplianceReviewWorkflow(
            vector_store=NoPolicySearch(), chat_model=model
        )
        rows = [
            Document(page_content="10:00 385 8.5 75 High Moisture", metadata={
                "page": 1, "section": "Page 1"
            }),
            Document(page_content="14:00 415 3.8 115 Feed Oversize (d95 > 100 mm)", metadata={
                "page": 3, "section": "Page 3"
            }),
            Document(page_content="15:30 210 15.0 85 Severe Choking", metadata={
                "page": 4, "section": "Page 4"
            }),
        ]

        result = workflow.review(
            "mill.pdf", rows, "Was the feed oversized? Were there moisture surges?"
        )

        self.assertEqual(result["citations"], [])
        self.assertIn("115 mm", result["assessment"])
        prompt = model.invoke.call_args.args[0][1][1]
        self.assertIn("10:00 385 8.5", prompt)
        self.assertIn("14:00 415 3.8 115", prompt)
        self.assertIn("15:30 210 15.0", prompt)

    def test_openrouter_review_reserves_tokens_for_visible_answer(self):
        workflow = ComplianceReviewWorkflow(vector_store=_VectorStore())
        with (
            patch.dict("os.environ", {
                "CHAT_BASE_URL": "https://openrouter.ai/api/v1",
                "COMPLIANCE_MODEL_MAX_TOKENS": "2048",
            }),
            patch("app.workflows.compliance_review.build_chat_model") as build_model,
        ):
            workflow._model()

        self.assertEqual(build_model.call_args.kwargs["max_tokens"], 2048)
        self.assertEqual(
            build_model.call_args.kwargs["extra_body"],
            {"reasoning": {"effort": "none"}},
        )

    def test_empty_model_assessment_is_rejected(self):
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(content="")))
        workflow = ComplianceReviewWorkflow(
            vector_store=_VectorStore(), chat_model=model
        )

        with self.assertRaises(EmptyComplianceResponseError):
            workflow.review("proposal.pdf", [_document("Proposed security process", "Proposal")])

    def test_reasoning_budget_exhaustion_is_identified(self):
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(
            content="", response_metadata={"finish_reason": "length"}
        )))
        workflow = ComplianceReviewWorkflow(
            vector_store=_VectorStore(), chat_model=model
        )

        with self.assertRaisesRegex(EmptyComplianceResponseError, "output budget"):
            workflow.review("proposal.pdf", [_document("Proposed security process", "Proposal")])

    def test_partial_model_assessment_is_rejected(self):
        response = SimpleNamespace(
            content="A partial finding",
            response_metadata={"finish_reason": "length"},
        )
        with self.assertRaises(IncompleteComplianceResponseError):
            ComplianceReviewWorkflow._assessment_text(response)

    def test_empty_model_assessment_returns_error_instead_of_blank_bubble(self):
        workflow = SimpleNamespace(review=Mock(side_effect=EmptyComplianceResponseError()))
        with TemporaryDirectory() as upload_dir:
            with (
                patch.object(services, "_compliance_workflow", workflow),
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", Path(upload_dir)),
                patch.object(KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]),
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
            ):
                response = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"}).post(
                    "/v1/compliance/review",
                    files={"file": ("proposal.pdf", b"placeholder", "application/pdf")},
                )
                remaining_files = list(Path(upload_dir).iterdir())

        self.assertEqual(response.status_code, 502)
        self.assertIn("returned no answer", response.json()["detail"])
        self.assertEqual(remaining_files, [])

    def test_each_candidate_excerpt_keeps_its_own_policy_evidence(self):
        workflow = ComplianceReviewWorkflow(vector_store=_VectorStore())
        candidates = [
            _document("Proposed travel process", "Travel proposal"),
            _document("Proposed security process", "Security proposal"),
        ]

        evidence = workflow._retrieve_policy_evidence(candidates)
        formatted = workflow._format_comparison_packets(candidates, evidence)

        first_packet, second_packet = formatted.split("\n\n---\n\n")
        self.assertIn("Proposed travel process", first_packet)
        self.assertIn("Travel governing rule", first_packet)
        self.assertNotIn("Security governing rule", first_packet)
        self.assertIn("Proposed security process", second_packet)
        self.assertIn("Security governing rule", second_packet)
        self.assertNotIn("Travel governing rule", second_packet)

    def test_sampling_spans_the_candidate_document(self):
        candidates = [_document(f"Clause {index}", str(index)) for index in range(10)]

        sampled = ComplianceReviewWorkflow._sample_chunks(candidates, limit=3)

        self.assertEqual(
            [item.page_content for item in sampled],
            ["Clause 0", "Clause 4", "Clause 9"],
        )

    def test_focus_includes_fragmented_oversize_event(self):
        candidates = [_document(f"Reading {index}", str(index)) for index in range(24)]
        candidates[13] = _document(
            "Feed\n Oversi\n 11 27 ze\n14:00 Ingress (d95 > 100 mm)",
            "Page 3",
        )

        sampled = ComplianceReviewWorkflow._sample_chunks(
            candidates, focus="Is the feed oversized at any point of time?"
        )

        self.assertIn(candidates[13], sampled)
        self.assertEqual(len(sampled), 6)
        self.assertEqual(sampled[0], candidates[0])
        self.assertEqual(sampled[-1], candidates[-1])

    def test_comparison_packet_keeps_prompt_bounded(self):
        workflow = ComplianceReviewWorkflow(vector_store=_VectorStore())
        candidates = [_document("a" * 1000, "Proposal")]
        evidence = [{
            "packet_number": 1,
            "citation_id": 1,
            "source_document": "policy.pdf",
            "section": "Rule",
            "page": 1,
            "content": "b" * 1000,
            "score": 0.9,
        }]

        packet = workflow._format_comparison_packets(candidates, evidence)

        self.assertIn("a" * 500, packet)
        self.assertNotIn("a" * 501, packet)
        self.assertIn("b" * 400, packet)
        self.assertNotIn("b" * 401, packet)

    def test_model_timeout_returns_gateway_timeout_and_removes_upload(self):
        request = httpx.Request("POST", "http://model.local/v1/chat/completions")
        timeout = APITimeoutError(request=request)
        workflow = SimpleNamespace(review=Mock(side_effect=timeout))
        with TemporaryDirectory() as upload_dir:
            with (
                patch.object(services, "_compliance_workflow", workflow),
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", Path(upload_dir)),
                patch.object(KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]),
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
            ):
                response = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"}).post(
                    "/v1/compliance/review",
                    files={"file": ("proposal.pdf", b"placeholder", "application/pdf")},
                )
                remaining_files = list(Path(upload_dir).iterdir())

        self.assertEqual(response.status_code, 504)
        self.assertIn("timed out", response.json()["detail"])
        self.assertEqual(remaining_files, [])

    def test_extraction_error_returns_unprocessable_content_and_removes_upload(self):
        with TemporaryDirectory() as upload_dir:
            with (
                patch.object(upload_config, "COMPLIANCE_UPLOAD_DIR", Path(upload_dir)),
                patch.object(
                    KnowledgeDocumentImporter,
                    "load",
                    side_effect=ValueError("invalid document"),
                ),
                patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
                patch.object(compliance_routes.logger, "exception"),
            ):
                response = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"}).post(
                    "/v1/compliance/review",
                    files={"file": ("proposal.pdf", b"placeholder", "application/pdf")},
                )
                remaining_files = list(Path(upload_dir).iterdir())

        self.assertEqual(response.status_code, 422)
        self.assertIn("extract text", response.json()["detail"])
        self.assertEqual(remaining_files, [])


if __name__ == "__main__":
    unittest.main()
