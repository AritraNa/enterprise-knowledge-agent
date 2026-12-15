import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from docx import Document
from fastapi.testclient import TestClient

from app.api import server
from app.workflows.document_generation import DocumentGenerationWorkflow
from app.workflows.draft_store import DraftStore


class DraftingApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DraftStore(self.root / "state.db")
        self.patches = [
            patch.dict("os.environ", {"LOCAL_DEMO_MODE": "true"}),
            patch.object(server, "_draft_store", self.store),
            patch.object(
                server,
                "_document_generation",
                DocumentGenerationWorkflow(self.store, self.root / "generated"),
            ),
            patch.object(server, "TEMPLATE_UPLOAD_DIR", self.root / "templates"),
            patch.object(server, "_metrics", SimpleNamespace(record=Mock())),
        ]
        for item in self.patches:
            item.start()
        self.client = TestClient(server.app)

    def tearDown(self):
        self.client.close()
        for item in reversed(self.patches):
            item.stop()
        self.store.close()
        self.temp.cleanup()

    def _template_bytes(self):
        document = Document()
        document.add_paragraph("Hello {{name}}")
        output = io.BytesIO()
        document.save(output)
        return output.getvalue()

    def test_document_upload_stream_and_download(self):
        uploaded = self.client.post(
            "/v1/templates/upload",
            files={
                "file": (
                    "letter.docx",
                    self._template_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        self.assertEqual(uploaded.status_code, 201)
        template_id = uploaded.json()["id"]
        self.assertEqual(uploaded.json()["fields"], ["name"])

        response = self.client.post(
            "/v1/documents/generate/stream",
            json={"template_id": template_id, "fields": {"name": "Asha"}},
        )
        self.assertEqual(response.status_code, 200)
        events = list(response.iter_lines())
        self.assertIn('"type": "token"', events[1])
        self.assertIn("Hello Asha", events[1])
        draft_id = self.store._connection.execute(
            "SELECT id FROM generated_drafts"
        ).fetchone()[0]
        download = self.client.get(f"/v1/documents/{draft_id}/download")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(
            download.headers["content-type"],
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def test_invalid_template_is_rejected_and_removed(self):
        response = self.client.post(
            "/v1/templates/upload", files={"file": ("broken.docx", b"not a Word file")}
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(list((self.root / "templates").glob("*.docx")), [])

    def test_policy_response_endpoint_streams_tokens_and_done_record(self):
        draft = self.store.add_draft(
            kind="response",
            template_id=None,
            query_text="query",
            body="Policy answer [1]",
            citations=[
                {
                    "citation_id": 1,
                    "source_document": "Policy",
                    "section": "S1",
                    "page": 1,
                }
            ],
            needs_review=True,
        )
        workflow = SimpleNamespace(
            stream=Mock(
                return_value=iter(
                    [
                        {"type": "token", "text": "Policy "},
                        {"type": "token", "text": "answer [1]"},
                        {"type": "done", "draft": draft},
                    ]
                )
            )
        )
        with patch.object(server, "_response_drafting", workflow):
            response = self.client.post(
                "/v1/responses/draft/stream", json={"query": "query"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(list(response.iter_lines())), 3)
        self.assertIn(draft["id"], response.text)


if __name__ == "__main__":
    unittest.main()
