from access_fixtures import AuthenticatedTestCase
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from docx import Document
from fastapi.testclient import TestClient
from openai import APITimeoutError
import httpx
from langchain_openai.chat_models.base import OpenAIInvalidRequestError

from app.api import server, uploads as upload_config
from app.api.resources import services
from app.api.uploads import uploads
from app.workflows.document_generation import DocumentGenerationWorkflow
from app.workflows.document_drafting import DocumentDraftingWorkflow
from app.workflows.draft_store import DraftStore


class DraftingApiTests(AuthenticatedTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DraftStore(self.root / "state.db")
        self.patches = [
            patch.object(services, "_draft_store", self.store),
            patch.object(services, "_document_generation",
                DocumentGenerationWorkflow(self.store, self.root / "generated"),
            ),
            patch.object(upload_config, "TEMPLATE_UPLOAD_DIR", self.root / "templates"),
            patch.object(services, "_metrics", SimpleNamespace(record=Mock())),
        ]
        for item in self.patches:
            item.start()
        self.client = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"})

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

    def test_prompt_draft_stream_returns_working_docx_download(self):
        path = self.root / "generated" / "draft.docx"
        path.parent.mkdir(parents=True)
        document = Document()
        document.add_paragraph("Dear Jamie")
        document.save(path)
        draft = self.store.add_draft(
            kind="document", template_id=None, query_text="Change the name",
            body="Dear Jamie", citations=[], needs_review=True, stored_path=path,
        )
        workflow = SimpleNamespace(stream=Mock(return_value=iter([{"type": "done", "draft": draft}])))
        with patch.object(services, "_document_drafting", SimpleNamespace(get=lambda: workflow)):
            response = self.client.post("/v1/documents/draft/stream", data={"prompt": "Change the name"})

        self.assertEqual(response.status_code, 200)
        event = json.loads(list(response.iter_lines())[-1])
        download_url = event["draft"]["download_url"]
        self.assertEqual(download_url, f"/v1/documents/{draft['id']}/download")
        download = self.client.get(download_url)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.headers["content-type"], "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    def test_template_edit_stream_saves_document_with_request_access(self):
        document = Document()
        document.add_paragraph("Dear Candidate")
        output = io.BytesIO()
        document.save(output)
        uploaded = self.client.post(
            "/v1/templates/upload",
            files={"file": ("appointment.docx", output.getvalue(),
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        self.assertEqual(uploaded.status_code, 201)
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(content=json.dumps({
            "needs_context": False, "field_values": {}, "questions": [],
            "paragraph_edits": [{"index": 0, "text": "Dear Aritra"}],
        }))))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", Mock(), Mock(), model,
        )
        with patch.object(services, "_document_drafting", SimpleNamespace(get=lambda: workflow)):
            response = self.client.post(
                "/v1/documents/draft/stream",
                data={"prompt": "Change the name to Aritra", "template_id": uploaded.json()["id"]},
            )
        self.assertEqual(response.status_code, 200)
        events = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(events[-1]["type"], "done", events)
        self.assertIn("Dear Aritra", events[-1]["draft"]["body"])

    def test_model_timeout_is_reported_in_document_stream(self):
        def failing_stream(*args, **kwargs):
            raise APITimeoutError(request=httpx.Request("POST", "https://example.invalid/chat"))

        workflow = SimpleNamespace(stream=failing_stream)
        with patch.object(services, "_document_drafting", SimpleNamespace(get=lambda: workflow)):
            response = self.client.post("/v1/documents/draft/stream", data={"prompt": "Create a letter"})
        events = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("timed out", events[-1]["detail"])

    def test_degraded_model_provider_is_reported_in_document_stream(self):
        request = httpx.Request("POST", "https://example.invalid/chat")
        response = httpx.Response(400, request=request)

        def failing_stream(*args, **kwargs):
            raise OpenAIInvalidRequestError(
                "Provider returned error: DEGRADED function cannot be invoked",
                response=response, body=None,
            )

        workflow = SimpleNamespace(stream=failing_stream)
        with patch.object(services, "_document_drafting", SimpleNamespace(get=lambda: workflow)):
            result = self.client.post("/v1/documents/draft/stream", data={"prompt": "Create a letter"})
        events = [json.loads(line) for line in result.iter_lines()]
        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("temporarily degraded", events[-1]["detail"])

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
        with patch.object(services, "_response_drafting", workflow):
            response = self.client.post(
                "/v1/responses/draft/stream", json={"query": "query"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(list(response.iter_lines())), 3)
        self.assertIn(draft["id"], response.text)


if __name__ == "__main__":
    unittest.main()
