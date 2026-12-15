import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from docx import Document
from langchain_core.documents import Document as SearchDocument

from app.workflows.document_generation import DocumentGenerationWorkflow, template_fields
from app.workflows.draft_store import DraftStore
from app.workflows.feedback_workflow import FeedbackWorkflow
from app.workflows.response_drafting import ResponseDraftingWorkflow
from app.retrieval.feedback_vector_store import FeedbackVectorStore


class DraftingWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DraftStore(self.root / "state.db")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_document_template_preserves_surrounding_text_and_stores_download(self):
        template_path = self.root / "template.docx"
        document = Document()
        paragraph = document.add_paragraph("Dear ")
        paragraph.add_run("{{cli")
        paragraph.add_run("ent_name}}")
        document.add_paragraph("Subject: {{matter}}")
        document.save(template_path)
        fields = template_fields(template_path)
        self.assertEqual(fields, ["client_name", "matter"])
        template = self.store.add_template("Letter", template_path, fields)
        workflow = DocumentGenerationWorkflow(self.store, self.root / "generated")

        with self.assertRaises(ValueError):
            workflow.generate(template["id"], {"client_name": "Asha"})
        draft = workflow.generate(
            template["id"], {"client_name": "Asha", "matter": "Lease"}
        )

        self.assertEqual(draft["kind"], "document")
        self.assertIn("Dear Asha", draft["body"])
        self.assertIn("Subject: Lease", draft["body"])
        self.assertTrue(Path(draft["stored_path"]).is_file())
        self.assertEqual(Document(draft["stored_path"]).paragraphs[0].text, "Dear Asha")
        self.assertEqual(self.store.draft(draft["id"])["body"], draft["body"])

    def test_feedback_indexes_before_marking_approved(self):
        draft = self.store.add_draft(
            kind="response", template_id=None, query_text="leave query",
            body="Draft", citations=[], needs_review=True,
        )
        vector = SimpleNamespace(approve=Mock(side_effect=RuntimeError("offline")))
        workflow = FeedbackWorkflow(self.store, vector)
        feedback = workflow.submit(draft["id"], "Use a shorter greeting", "Clarity")
        with self.assertRaises(RuntimeError):
            workflow.approve(feedback["id"])
        self.assertEqual(self.store.feedback(feedback["id"])["status"], "pending")
        vector.approve.side_effect = None
        self.assertEqual(workflow.approve(feedback["id"])["status"], "approved")
        workflow.approve(feedback["id"])
        self.assertEqual(vector.approve.call_count, 2)

    def test_response_streams_text_and_uses_only_cited_policy_sources(self):
        prior = self.store.add_draft(
            kind="response", template_id=None, query_text="leave query",
            body="Prior draft", citations=[], needs_review=True,
        )
        approved = self.store.add_feedback(prior["id"], "Use a clear greeting", "Tone")
        self.store.approve_feedback(approved["id"])
        policy = SimpleNamespace(search_with_scores=Mock(return_value=[
            (SearchDocument(
                page_content="Leave requests require manager approval.",
                metadata={"source_document": "Leave policy", "section": "Requests", "page": 2},
            ), 0.9)
        ]))
        feedback = SimpleNamespace(search=Mock(return_value=[
            {"id": approved["id"], "correction": "Use a clear greeting", "reason": "Tone"}
        ]))
        model = SimpleNamespace(stream=Mock(return_value=iter([
            SimpleNamespace(content="Please obtain "),
            SimpleNamespace(content="manager approval [1]."),
        ])))
        workflow = ResponseDraftingWorkflow(self.store, policy, feedback, model)

        events = list(workflow.stream("How do I request leave?"))

        self.assertEqual([event["type"] for event in events], ["token", "token", "done"])
        draft = events[-1]["draft"]
        self.assertEqual(draft["body"], "Please obtain manager approval [1].")
        self.assertEqual(draft["citations"][0]["source_document"], "Leave policy")
        self.assertTrue(draft["needs_review"])
        prompt = model.stream.call_args.args[0]
        self.assertIn("not policy evidence", prompt[0][1])
        self.assertIn("Use a clear greeting", prompt[1][1])

    def test_response_without_policy_evidence_does_not_call_model(self):
        policy = SimpleNamespace(search_with_scores=Mock(return_value=[]))
        feedback = SimpleNamespace(search=Mock())
        model = SimpleNamespace(stream=Mock())
        workflow = ResponseDraftingWorkflow(self.store, policy, feedback, model)

        events = list(workflow.stream("Unknown topic"))

        self.assertEqual(events[-1]["draft"]["citations"], [])
        self.assertTrue(events[-1]["draft"]["needs_review"])
        feedback.search.assert_not_called()
        model.stream.assert_not_called()

    def test_approved_feedback_uses_neo4j_vector_index(self):
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        session.run.return_value.data.return_value = [
            {"id": "a", "correction": "Short greeting", "reason": "Tone", "score": 0.8},
            {"id": "b", "correction": "Unrelated", "reason": "Tone", "score": 0.2},
        ]
        embeddings = SimpleNamespace(embed_query=Mock(return_value=[0.1, 0.2]))
        vector_store = FeedbackVectorStore(driver=driver, embeddings=embeddings)

        vector_store.approve(
            {"id": "a", "correction": "Short greeting", "reason": "Tone"},
            {"id": "d", "template_id": None, "query_text": "leave query"},
        )
        found = vector_store.search("leave query")

        self.assertEqual([item["id"] for item in found], ["a"])
        cypher = "\n".join(call.args[0] for call in session.run.call_args_list)
        self.assertIn("CREATE VECTOR INDEX approved_feedback_embedding_index", cypher)
        self.assertIn("MERGE (item:ApprovedFeedback", cypher)


if __name__ == "__main__":
    unittest.main()
