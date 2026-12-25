from access_fixtures import AuthenticatedTestCase
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from docx import Document
from langchain_core.documents import Document as SearchDocument

from app.workflows.document_generation import DocumentGenerationWorkflow, template_fields
from app.workflows.document_drafting import DocumentDraftingWorkflow
from app.workflows.draft_store import DraftStore
from app.workflows.feedback_workflow import FeedbackWorkflow
from app.workflows.response_drafting import ResponseDraftingWorkflow
from app.retrieval.feedback_vector_store import FeedbackVectorStore


class DraftingWorkflowTests(AuthenticatedTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DraftStore(self.root / "state.db")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_openrouter_document_model_uses_low_reasoning_effort(self):
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", Mock(), Mock()
        )
        with patch.dict(os.environ, {
            "CHAT_BASE_URL": "https://openrouter.ai/api/v1",
            "CHAT_MODEL": "other/reasoning-model",
            "DOCUMENT_MODEL_REASONING_EFFORT": "low",
        }):
            with patch("app.workflows.document_drafting.build_chat_model") as build_model:
                workflow._model()

        self.assertEqual(build_model.call_args.kwargs["max_tokens"], 3000)
        self.assertEqual(
            build_model.call_args.kwargs["extra_body"],
            {"reasoning": {"effort": "low"}},
        )

    def test_nemotron_document_model_disables_reasoning_by_default(self):
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", Mock(), Mock()
        )
        environment = {
            "CHAT_BASE_URL": "https://openrouter.ai/api/v1",
            "CHAT_MODEL": "nvidia/nemotron-3.5-lightning:free",
        }
        with patch.dict(os.environ, environment, clear=True):
            with patch("app.workflows.document_drafting.build_chat_model") as build_model:
                workflow._model()

        self.assertEqual(
            build_model.call_args.kwargs["extra_body"],
            {"reasoning": {"effort": "none"}},
        )

    def test_nemotron_primary_in_fallback_array_disables_reasoning(self):
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", Mock(), Mock()
        )
        environment = {
            "CHAT_BASE_URL": "https://openrouter.ai/api/v1",
            "CHAT_MODEL": '["nvidia/nemotron-3.5-lightning:free","other/model:free"]',
        }
        with patch.dict(os.environ, environment, clear=True):
            with patch("app.workflows.document_drafting.build_chat_model") as build_model:
                workflow._model()

        self.assertEqual(
            build_model.call_args.kwargs["extra_body"],
            {"reasoning": {"effort": "none"}},
        )

    def test_truncated_template_edit_returns_clear_error(self):
        template_path = self.root / "template.docx"
        document = Document()
        document.add_paragraph("Dear {{name}}")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Letter", template_path, ["name"])
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(
            content='{"needs_context": false',
            response_metadata={"finish_reason": "length"},
        )))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated",
            SimpleNamespace(search_with_scores=Mock(return_value=[])),
            SimpleNamespace(search_with_scores=Mock(return_value=[])), model,
        )

        events = list(workflow.stream("Address it to Jamie", template_id=template["id"]))

        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("DOCUMENT_MODEL_MAX_TOKENS", events[-1]["detail"])
        self.assertEqual(list((self.root / "generated").glob("*.docx")), [])

    def test_bracketed_template_values_are_applied_after_paragraph_edits(self):
        template_path = self.root / "appointment--template.docx"
        document = Document()
        for text in (
            "APPOINTMENT LETTER",
            "[Company Letterhead]",
            "Date: [DD Month YYYY]",
            "To: [Candidate’s Full Name]\n[Candidate’s Address]",
            "Subject: Appointment as [Job Title]",
            "Dear [Candidate’s Name],",
            "See policy [1] for details.",
        ):
            document.add_paragraph(text)
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Appointment", template_path, [])
        plan = {
            "needs_context": False,
            "message": "Updated appointment letter with specified name and date.",
            "field_values": {
                "[DD Month YYYY]": "12th of Jan",
                "[Candidate’s Full Name]": "aritra Naharay",
                "[Candidate’s Name]": "aritra Naharay",
                "[Job Title]": "software dev",
            },
            "questions": [],
            "paragraph_edits": [
                {"index": 2, "text": "Date: 12th of Jan"},
                {"index": 3, "text": "To: aritra Naharay\n[Candidate’s Address]"},
                {"index": 5, "text": "Dear aritra Naharay,"},
            ],
        }
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(
            content=json.dumps(plan), response_metadata={"finish_reason": "stop"},
        )))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated",
            SimpleNamespace(search_with_scores=Mock(return_value=[])),
            SimpleNamespace(search_with_scores=Mock(return_value=[])), model,
        )

        first = list(workflow.stream(
            "name should be aritra Naharay for the role of software dev and date should be 12th of Jan",
            template_id=template["id"],
        ))

        self.assertEqual(first[-1]["type"], "questions")
        self.assertEqual(
            {item["field"] for item in first[-1]["questions"]},
            {"[Company Letterhead]", "[Candidate’s Address]"},
        )
        self.assertEqual(list((self.root / "generated").glob("*.docx")), [])

        second = list(workflow.stream(
            "name should be aritra Naharay for the role of software dev and date should be 12th of Jan",
            template_id=template["id"],
            fields={
                "[Company Letterhead]": "Example Company",
                "[Candidate’s Address]": "12 Main Street",
            },
        ))

        self.assertEqual(second[-1]["type"], "done")
        edited = Document(second[-1]["draft"]["stored_path"])
        self.assertEqual(edited.paragraphs[2].text, "Date: 12th of Jan")
        self.assertEqual(
            edited.paragraphs[3].text,
            "To: aritra Naharay\n12 Main Street",
        )
        self.assertEqual(edited.paragraphs[1].text, "Example Company")
        self.assertEqual(edited.paragraphs[4].text, "Subject: Appointment as software dev")
        self.assertEqual(edited.paragraphs[5].text, "Dear aritra Naharay,")
        self.assertEqual(edited.paragraphs[6].text, "See policy [1] for details.")

    def test_unknown_bracketed_template_value_is_rejected(self):
        template_path = self.root / "template.docx"
        document = Document()
        document.add_paragraph("Subject: [Job Title]")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Appointment", template_path, [])
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(
            content=json.dumps({
                "needs_context": False,
                "field_values": {"[Unknown Field]": "invented"},
                "questions": [],
                "paragraph_edits": [],
            }),
        )))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated",
            SimpleNamespace(search_with_scores=Mock(return_value=[])),
            SimpleNamespace(search_with_scores=Mock(return_value=[])), model,
        )

        events = list(workflow.stream("Update the role", template_id=template["id"]))

        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("unknown template fields", events[-1]["detail"])

    def test_pair_paragraph_edits_still_ask_for_missing_fields(self):
        template_path = self.root / "appointment--template.docx"
        document = Document()
        for text in (
            "APPOINTMENT LETTER",
            "[Company Letterhead]",
            "Date: [DD Month YYYY]",
            "To: [Candidate’s Full Name]\n[Candidate’s Address]",
            "Subject: Appointment as [Job Title]",
            "Dear [Candidate’s Name],",
            "We are pleased to appoint you as [Job Title] at [Company Name], effective [Start Date]. You will report to [Manager’s Name/Title] and work at [Work Location].",
            "Your salary will be [Amount] per [month/year], payable in accordance with company policy. Your appointment will be subject to a probation period of [Duration], if applicable.",
            "Your working hours, leave, benefits, notice period, and other terms of employment will be governed by [the attached terms/company policy]. Please bring the required identification and employment documents on your joining date.",
            "Please sign and return a copy of this letter by [Acceptance Date] to confirm your acceptance. We look forward to welcoming you to the team.",
            "Sincerely,",
            "[Authorized Signatory]\n[Name and Title]\n[Company Name]",
            "Acceptance",
            "I, [Candidate’s Full Name], accept the appointment and the terms stated above.",
            "Signature: __________",
        ):
            document.add_paragraph(text)
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Appointment", template_path, [])
        plan = {
            "needs_context": False,
            "message": "Template updated with provided name and job title.",
            "field_values": {
                "[Candidate’s Full Name]": "Aritra Naharay",
                "[Candidate’s Name]": "Aritra Naharay",
                "[Job Title]": "Software Developer",
            },
            "questions": [],
            "paragraph_edits": [
                [3, "To: Aritra Naharay\n[Candidate’s Address]"],
                [4, "Subject: Appointment as Software Developer"],
                [5, "Dear Aritra Naharay,"],
                [6, "We are pleased to appoint you as Software Developer at [Company Name], effective [Start Date]. You will report to [Manager’s Name/Title] and work at [Work Location]."],
                [7, "Your salary will be [Amount] per [month/year], payable in accordance with company policy. Your appointment will be subject to a probation period of [Duration], if applicable."],
                [8, "Your working hours, leave, benefits, notice period, and other terms of employment will be governed by [the attached terms/company policy]. Please bring the required identification and employment documents on your joining date."],
                [9, "Please sign and return a copy of this letter by [Acceptance Date] to confirm your acceptance. We look forward to welcoming you to the team."],
                [10, "Sincerely,"],
                [11, "[Authorized Signatory]\n[Name and Title]\n[Company Name]"],
                [13, "I, Aritra Naharay, accept the appointment and the terms stated above."],
            ],
        }
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(
            content=json.dumps(plan), response_metadata={"finish_reason": "stop"},
        )))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated",
            SimpleNamespace(search_with_scores=Mock(return_value=[])),
            SimpleNamespace(search_with_scores=Mock(return_value=[])), model,
        )

        events = list(workflow.stream(
            "Make Aritra Naharay the Software Developer",
            template_id=template["id"],
        ))

        self.assertEqual(events[-1]["type"], "questions")
        missing = {item["field"] for item in events[-1]["questions"]}
        self.assertIn("[Company Letterhead]", missing)
        self.assertIn("[DD Month YYYY]", missing)
        self.assertIn("[Candidate’s Address]", missing)
        self.assertIn("[Start Date]", missing)
        self.assertNotIn("[Job Title]", missing)
        self.assertEqual(list((self.root / "generated").glob("*.docx")), [])

    def test_document_template_preserves_surrounding_text_and_stores_download(self):
        template_path = self.root / "template.docx"
        document = Document()
        paragraph = document.add_paragraph("Dear ")
        paragraph.add_run("{{cli")
        paragraph.add_run("ent_name}}")
        document.add_paragraph("Subject: {{matter}}")
        document.save(template_path)
        self.access_repository.register_resource(self.access_repository.user, "template", path=str(template_path))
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

    def test_prompt_first_draft_uses_neo4j_context_and_creates_docx(self):
        policy = SimpleNamespace(search_with_scores=Mock(return_value=[
            (SearchDocument(
                page_content="The launch is scheduled for June.",
                metadata={"source_document": "Launch plan", "section": "Timeline", "page": 3},
            ), 0.9),
        ]))
        employees = SimpleNamespace(search_with_scores=Mock(return_value=[]))
        model = SimpleNamespace(stream=Mock(return_value=iter([
            SimpleNamespace(content="# Project proposal\n\nA June launch is planned."),
        ])))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", policy, employees, model,
        )

        events = list(workflow.stream("Create a project proposal"))

        draft = events[-1]["draft"]
        self.assertEqual(draft["kind"], "document")
        self.assertEqual(draft["citations"][0]["source_document"], "Launch plan")
        saved = Document(draft["stored_path"])
        self.assertEqual(saved.paragraphs[0].style.name, "Heading 1")
        self.assertIn("June launch", draft["body"])

    def test_attachment_only_draft_does_not_retrieve_neo4j_context(self):
        policy = SimpleNamespace(search_with_scores=Mock())
        employees = SimpleNamespace(search_with_scores=Mock())
        model = SimpleNamespace(stream=Mock(return_value=iter([
            SimpleNamespace(content="The attached launch is scheduled for July."),
        ])))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", policy, employees, model,
        )
        attachment = SearchDocument(
            page_content="The launch is scheduled for July.",
            metadata={"source_document": "Attached plan", "section": "Timeline", "page": 2},
        )

        events = list(workflow.stream(
            "Create a launch summary", attachment_chunks=[attachment]
        ))

        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(
            [source["source_document"] for source in events[-1]["draft"]["citations"]],
            ["Attached plan"],
        )
        self.assertIn("The launch is scheduled for July.", model.stream.call_args.args[0][1][1])
        policy.search_with_scores.assert_not_called()
        employees.search_with_scores.assert_not_called()

    def test_template_and_attachment_use_both_without_neo4j(self):
        template_path = self.root / "letter--template.docx"
        document = Document()
        document.add_paragraph("Dear Morgan, your July launch is approved.")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Letter", template_path, [])
        policy = SimpleNamespace(search_with_scores=Mock())
        employees = SimpleNamespace(search_with_scores=Mock())
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(content=json.dumps({
            "needs_context": False, "field_values": {}, "questions": [],
            "paragraph_edits": [{"index": 0, "text": "Dear Jamie, your July launch is approved."}],
        }))))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", policy, employees, model,
        )
        attachment = SearchDocument(
            page_content="The launch plan names Jamie as the recipient.",
            metadata={"source_document": "Attached plan", "section": "Recipient", "page": 1},
        )

        events = list(workflow.stream(
            "Address the letter to Jamie", template_id=template["id"],
            attachment_chunks=[attachment],
        ))

        self.assertEqual(events[-1]["type"], "done")
        human_message = model.invoke.call_args.args[0][1][1]
        self.assertIn("Dear Morgan, your July launch is approved.", human_message)
        self.assertIn("The launch plan names Jamie as the recipient.", human_message)
        self.assertNotIn("Neo4j", human_message)
        self.assertEqual(events[-1]["draft"]["citations"][0]["source_document"], "Attached plan")
        policy.search_with_scores.assert_not_called()
        employees.search_with_scores.assert_not_called()

    def test_template_with_missing_context_does_not_fall_back_to_neo4j(self):
        template_path = self.root / "letter--template.docx"
        document = Document()
        document.add_paragraph("The launch date is [Date].")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Letter", template_path, [])
        policy = SimpleNamespace(search_with_scores=Mock())
        employees = SimpleNamespace(search_with_scores=Mock())
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(content=json.dumps({
            "needs_context": True, "message": "The launch date is missing.",
            "field_values": {}, "questions": [], "paragraph_edits": [],
        }))))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", policy, employees, model,
        )

        for attachments in ([], [SearchDocument(
            page_content="This attachment does not state a launch date.",
            metadata={"source_document": "Attached note", "section": "Note", "page": 1},
        )]):
            with self.subTest(has_attachment=bool(attachments)):
                events = list(workflow.stream(
                    "Fill the launch date", template_id=template["id"],
                    attachment_chunks=attachments,
                ))
                self.assertEqual(events[-1], {"type": "error", "detail": "The launch date is missing."})
        self.assertEqual(model.invoke.call_count, 2)
        policy.search_with_scores.assert_not_called()
        employees.search_with_scores.assert_not_called()

    def test_prompt_first_without_sources_stops_before_generation(self):
        policy = SimpleNamespace(search_with_scores=Mock(return_value=[]))
        employees = SimpleNamespace(search_with_scores=Mock(return_value=[]))
        model = SimpleNamespace(stream=Mock())
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", policy, employees, model,
        )

        events = list(workflow.stream("Create a company plan"))

        self.assertEqual(events[-1]["type"], "error")
        self.assertIn("No relevant authorized sources", events[-1]["detail"])
        model.stream.assert_not_called()

    def test_template_prompt_edits_existing_text_and_manual_fields_override_ai(self):
        template_path = self.root / "appointment--template.docx"
        document = Document()
        paragraph = document.add_paragraph("Dear ")
        name_run = paragraph.add_run("Morgan")
        name_run.bold = True
        document.add_paragraph("Role: {{role}}")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Appointment letter", template_path, ["role"])
        policy = SimpleNamespace(search_with_scores=Mock(return_value=[]))
        employees = SimpleNamespace(search_with_scores=Mock(return_value=[]))
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(content=json.dumps({
            "needs_context": False,
            "message": "",
            "field_values": {"role": "AI suggested role"},
            "paragraph_edits": [{"index": 0, "text": "Dear Jamie"}],
        }))))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated", policy, employees, model,
        )

        events = list(workflow.stream(
            "Change Morgan's name to Jamie and update the role.",
            template_id=template["id"], fields={"role": "Director"},
        ))

        draft = events[-1]["draft"]
        edited = Document(draft["stored_path"])
        self.assertEqual(edited.paragraphs[0].text, "Dear Jamie")
        self.assertTrue(any(run.text == "Jamie" and run.bold for run in edited.paragraphs[0].runs))
        self.assertEqual(edited.paragraphs[1].text, "Role: Director")
        self.assertEqual(draft["template_id"], template["id"])
        policy.search_with_scores.assert_not_called()
        employees.search_with_scores.assert_not_called()

    def test_template_asks_for_missing_details_before_saving(self):
        template_path = self.root / "appointment--template.docx"
        document = Document()
        document.add_paragraph("Dear {{name}}")
        document.add_paragraph("Role: {{role}}")
        document.add_paragraph("Date: {{date}}")
        document.add_paragraph("Address: {{address}}")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Appointment", template_path, ["name", "role", "date", "address"])
        model = SimpleNamespace(invoke=Mock(side_effect=[
            SimpleNamespace(content=json.dumps({
                "needs_context": False, "field_values": {"name": "Jamie", "role": "Analyst"},
                "questions": [{"field": "date", "question": "What is the appointment date?"},
                              {"field": "address", "question": "What is Jamie's address?"}],
                "paragraph_edits": [],
            })),
            SimpleNamespace(content=json.dumps({
                "needs_context": False, "field_values": {
                    "name": "Jamie", "role": "Analyst", "date": "January 12", "address": "12 Oak Street"
                },
                "questions": [], "paragraph_edits": [],
            })),
        ]))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated",
            SimpleNamespace(search_with_scores=Mock(return_value=[])),
            SimpleNamespace(search_with_scores=Mock(return_value=[])), model,
        )

        first = list(workflow.stream("Create an appointment letter for Jamie as Analyst", template_id=template["id"]))
        self.assertEqual(first[-1]["type"], "questions")
        self.assertEqual([item["field"] for item in first[-1]["questions"]], ["date", "address"])
        self.assertEqual(first[-1]["field_values"], {"name": "Jamie", "role": "Analyst"})
        self.assertEqual(list((self.root / "generated").glob("*.docx")), [])

        second = list(workflow.stream(
            "Create an appointment letter for Jamie as Analyst\n\n"
            "Additional details from the user:\nThe date is January 12 and Jamie's address is 12 Oak Street.",
            template_id=template["id"],
        ))
        self.assertEqual(second[-1]["type"], "done")
        self.assertIn("Date: January 12", second[-1]["draft"]["body"])
        self.assertIn("Address: 12 Oak Street", second[-1]["draft"]["body"])

    def test_template_asks_about_labeled_blanks_without_placeholders(self):
        template_path = self.root / "dated-letter--template.docx"
        document = Document()
        document.add_paragraph("Appointment date: ______")
        document.save(template_path)
        self.access_repository.register_resource(
            self.access_repository.user, "template", path=str(template_path)
        )
        template = self.store.add_template("Dated letter", template_path, [])
        model = SimpleNamespace(invoke=Mock(return_value=SimpleNamespace(content=json.dumps({
            "needs_context": False, "field_values": {},
            "questions": [{"field": "", "question": "What is the appointment date?"}],
            "paragraph_edits": [],
        }))))
        workflow = DocumentDraftingWorkflow(
            self.store, self.root / "generated",
            SimpleNamespace(search_with_scores=Mock(return_value=[])),
            SimpleNamespace(search_with_scores=Mock(return_value=[])), model,
        )

        events = list(workflow.stream("Prepare this appointment letter", template_id=template["id"]))
        self.assertEqual(events[-1]["type"], "questions")
        self.assertEqual(events[-1]["questions"][0]["question"], "What is the appointment date?")
        self.assertEqual(list((self.root / "generated").glob("*.docx")), [])

    def test_approved_feedback_uses_neo4j_vector_index(self):
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        session.run.return_value.data.return_value = [
            {"id": "a", "correction": "Short greeting", "reason": "Tone", "sources": [], "score": 0.8},
            {"id": "b", "correction": "Unrelated", "reason": "Tone", "sources": [], "score": 0.2},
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
