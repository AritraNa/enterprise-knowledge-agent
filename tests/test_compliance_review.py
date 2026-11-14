import unittest

from langchain_core.documents import Document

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


if __name__ == "__main__":
    unittest.main()
