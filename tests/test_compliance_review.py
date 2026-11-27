import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from langchain_core.documents import Document
from openai import APITimeoutError

from app.api import server
from app.workflows.compliance_review import ComplianceReviewWorkflow


def _document(content: str, section: str) -> Document:
    return Document(
        page_content=content,
        metadata={"source_document": "policy.pdf", "section": section, "page": 1},
    )


class _VectorStore:
    def search_with_scores(self, query, limit=3, filters=None):
        topic = "Travel" if "travel" in query.casefold() else "Security"
        return [(_document(f"{topic} governing rule", topic), 0.9)]


class ComplianceReviewTests(unittest.TestCase):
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
                patch.dict("os.environ", {"LOCAL_DEMO_MODE": "true"}),
                patch.object(server, "_compliance_workflow", workflow),
                patch.object(server, "COMPLIANCE_UPLOAD_DIR", Path(upload_dir)),
                patch.object(server.KnowledgeDocumentImporter, "load", return_value=[
                    _document("review text", "Proposal")
                ]),
                patch.object(server, "_metrics", SimpleNamespace(record=Mock())),
            ):
                response = TestClient(server.app).post(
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
                patch.dict("os.environ", {"LOCAL_DEMO_MODE": "true"}),
                patch.object(server, "COMPLIANCE_UPLOAD_DIR", Path(upload_dir)),
                patch.object(
                    server.KnowledgeDocumentImporter,
                    "load",
                    side_effect=ValueError("invalid document"),
                ),
                patch.object(server, "_metrics", SimpleNamespace(record=Mock())),
                patch.object(server.logger, "exception"),
            ):
                response = TestClient(server.app).post(
                    "/v1/compliance/review",
                    files={"file": ("proposal.pdf", b"placeholder", "application/pdf")},
                )
                remaining_files = list(Path(upload_dir).iterdir())

        self.assertEqual(response.status_code, 422)
        self.assertIn("extract text", response.json()["detail"])
        self.assertEqual(remaining_files, [])


if __name__ == "__main__":
    unittest.main()
