"""Regression coverage for central authorization and data isolation."""
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from docx import Document
from fastapi import HTTPException
from fastapi.testclient import TestClient

from access_fixtures import AuthenticatedTestCase
from app.api import server, uploads as upload_config
from app.api.resources import services
from app.api.uploads import uploads
from app.security.access import (
    AccessContext, Principal, current_access, readable, require_resource,
    query_parameters, validate_visibility,
)
from app.security.passwords import hash_password, verify_password
from app.workflows.chat_sessions import ChatSessionStore
from app.workflows.draft_store import DraftStore
from app.workflows.document_generation import DocumentGenerationWorkflow
from app.agents.actions import AgentActionStore
from app.retrieval.policy_vector_store import PolicyVectorStore
from app.retrieval.employee_vector_store import EmployeeVectorStore


class AccessRulesTests(AuthenticatedTestCase):
    def setUp(self):
        super().setUp()
        self.user = replace(self.access_repository.user, admin=False)
        current_access.set(AccessContext(self.user, self.access_repository))

    def resource(self, **changes):
        return {"id":"resource", "org_id":"org-one", "owner_id":"someone-else", "visibility":"department", "department_id":"engineering", "active":True, **changes}

    def test_personal_department_organization_and_foreign_access(self):
        for resource, expected in [
            (self.resource(), True),
            (self.resource(department_id="finance"), False),
            (self.resource(visibility="organization"), True),
            (self.resource(visibility="personal"), False),
            (self.resource(visibility="personal", owner_id=self.user.user_id), True),
            (self.resource(org_id="org-two", visibility="organization"), False),
            (self.resource(active=False), False),
            ({"org_id":"org-one"}, False),
            (None, False),
        ]:
            with self.subTest(resource=resource):
                self.assertEqual(readable(resource, self.user), expected)

    def test_admin_cannot_read_other_users_personal_documents(self):
        self.assertFalse(readable(self.resource(visibility="personal"), replace(self.user, admin=True)))
        self.assertTrue(readable(self.resource(department_id="finance"), replace(self.user, admin=True)))

    def test_role_grants_extend_own_department(self):
        user = replace(self.user, departments=("engineering", "finance"))
        self.assertTrue(readable(self.resource(department_id="finance"), user))

    def test_publishing_requires_capability_and_valid_department(self):
        validate_visibility("personal", None)
        for visibility, department in [("organization", None), ("department", "engineering")]:
            with self.assertRaises(HTTPException) as error:
                validate_visibility(visibility, department)
            self.assertEqual(error.exception.status_code, 403)
        user = replace(self.user, capabilities=frozenset({"upload_shared"}))
        current_access.set(AccessContext(user, self.access_repository))
        validate_visibility("department", "engineering")
        with self.assertRaises(HTTPException):
            validate_visibility("department", "finance")
        with self.assertRaises(HTTPException):
            validate_visibility("department", "foreign")
        with self.assertRaises(HTTPException):
            validate_visibility("personal", "engineering")

    def test_shared_deletion_needs_permission_even_for_uploader(self):
        self.access_repository.resources["resource"] = self.resource(owner_id=self.user.user_id)
        with self.assertRaises(HTTPException) as error:
            require_resource("resource", delete=True)
        self.assertEqual(error.exception.status_code, 403)

    def test_missing_context_has_no_retrieval_grants(self):
        current_access.set(None)
        self.assertEqual(query_parameters()["access_org"], "")
        self.assertFalse(query_parameters()["access_admin"])


class RetainedAccessTests(AuthenticatedTestCase):
    def test_chat_and_drafts_are_owner_and_organization_scoped(self):
        chats = ChatSessionStore(db_path=":memory:")
        drafts = DraftStore(":memory:")
        self.addCleanup(chats.close); self.addCleanup(drafts.close)
        chats.add_turn("policies", "same-id", "question", "secret")
        draft = drafts.add_draft(kind="response", template_id=None, query_text="question", body="secret", citations=[], needs_review=True)
        feedback = drafts.add_feedback(draft["id"], "secret correction", "reason")
        for user in [replace(self.access_repository.user, user_id="another-admin"), replace(self.access_repository.user, org_id="other-org"), replace(self.access_repository.user, epoch=1)]:
            with self.subTest(user=user):
                current_access.set(AccessContext(user, self.access_repository))
                self.assertEqual(chats.history("policies", "same-id"), [])
                self.assertIsNone(drafts.draft(draft["id"]))
                self.assertIsNone(drafts.feedback(feedback["id"]))
                self.assertEqual(drafts.feedback_list(), [])

    def test_legacy_saved_drafts_are_quarantined(self):
        drafts = DraftStore(":memory:")
        self.addCleanup(drafts.close)
        drafts._connection.execute(
            "INSERT INTO generated_drafts "
            "(id,kind,template_id,query_text,body,citations_json,needs_review,stored_path,created_at,owner_scope,sources_json) "
            "VALUES ('legacy','response',NULL,'q','secret','[]',1,NULL,0,NULL,NULL)"
        )
        self.assertIsNone(drafts.draft("legacy"))

    def test_agent_audit_identity_cannot_be_spoofed(self):
        actions = AgentActionStore(":memory:")
        self.addCleanup(actions.close)
        action = actions.create("delete_policy_upload", {"upload_id":"resource"}, "forged")
        self.assertEqual(action["requested_by"], self.access_repository.user.user_id)
        current_access.set(AccessContext(replace(self.access_repository.user, user_id="other"), self.access_repository))
        self.assertEqual(actions.list(), [])
        with self.assertRaises(KeyError):
            actions.get(action["id"])


class AccessApiTests(AuthenticatedTestCase):
    def setUp(self):
        super().setUp()
        self.metrics = patch.object(services, "_metrics", SimpleNamespace(record=Mock()))
        self.metrics.start(); self.addCleanup(self.metrics.stop)
        self.client = TestClient(server.app, cookies={"knowledge_session":"test-session"}, headers={"X-CSRF-Token":"test-csrf"})
        self.addCleanup(self.client.close)

    def test_csrf_and_origin_are_checked_for_mutations(self):
        with patch.dict("os.environ", {"LOCAL_DEMO_MODE": "false"}):
            for headers in [{"X-CSRF-Token":"wrong"}, {"Origin":"https://attacker.example"}, {"Sec-Fetch-Site":"cross-site"}]:
                self.assertEqual(self.client.post("/v1/policies/search", headers=headers, json={"query":"secret"}).status_code, 403)

    def test_local_demo_mode_skips_origin_guard_but_keeps_csrf(self):
        self.access_repository.logout = Mock()
        headers = {
            "Origin": "https://attacker.example",
            "Sec-Fetch-Site": "cross-site",
            "X-CSRF-Token": "test-csrf",
        }
        with patch.dict("os.environ", {"LOCAL_DEMO_MODE": "true"}):
            self.assertEqual(self.client.post("/v1/auth/logout", headers=headers).status_code, 204)
            headers["X-CSRF-Token"] = "wrong"
            self.assertEqual(self.client.post("/v1/auth/logout", headers=headers).status_code, 403)

    def test_identity_endpoint_and_session_expiration(self):
        response = self.client.get("/v1/auth/me")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["csrf_token"], "test-csrf")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.client.cookies.set("knowledge_session", "expired")
        self.assertEqual(self.client.get("/v1/auth/me").status_code, 401)

    def test_authentication_outage_fails_closed(self):
        with patch("app.api.access.repository", side_effect=RuntimeError("offline")):
            response = self.client.get("/v1/policies/uploads")
        self.assertEqual(response.status_code, 503)

    def test_non_admin_cannot_change_settings(self):
        self.access_repository.user = replace(self.access_repository.user, admin=False)
        self.assertEqual(self.client.put("/v1/settings/departments", json={"name":"Finance"}).status_code, 403)
        self.assertEqual(self.client.get("/v1/settings").status_code, 403)

    def test_private_and_legacy_files_are_hidden_from_lists_and_direct_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "secret--private.txt").write_text("secret")
            (root / "legacy--legacy.txt").write_text("legacy secret")
            self.access_repository.resources["private"] = {"id":"private","org_id":"org-one","owner_id":"someone-else","visibility":"personal","active":True}
            with patch.object(upload_config, "POLICY_UPLOAD_DIR", root), patch.object(upload_config, "WEB_UPLOAD_DIR", root / "web"):
                self.assertEqual(self.client.get("/v1/policies/uploads").json(), [])
                for upload_id in ("private", "legacy"):
                    self.assertEqual(self.client.get(f"/v1/policies/uploads/{upload_id}/download").status_code, 404)
                    self.assertEqual(self.client.delete(f"/v1/policies/uploads/{upload_id}").status_code, 404)
                self.assertEqual(self.client.post("/v1/policies/compare", json={"older_upload_id":"private","newer_upload_id":"legacy"}).status_code, 404)
            self.assertTrue((root / "secret--private.txt").exists())

    def test_upload_validates_department_before_saving(self):
        with patch.object(uploads, "save", Mock()) as save:
            response = self.client.post("/v1/policies/upload", files={"file":("policy.txt",b"secret")}, data={"visibility":"department","department_id":"foreign"})
        self.assertEqual(response.status_code, 422)
        save.assert_not_called()

    def test_document_stream_keeps_identity_and_hides_download_after_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = DraftStore(root / "state.db")
            self.addCleanup(store.close)
            template = Document(); template.add_paragraph("Hello {{name}}")
            contents = io.BytesIO(); template.save(contents)
            with patch.object(services, "_draft_store",store), patch.object(upload_config, "TEMPLATE_UPLOAD_DIR",root / "templates"), patch.object(services, "_document_generation",DocumentGenerationWorkflow(store,root / "generated")):
                uploaded = self.client.post("/v1/templates/upload",files={"file":("letter.docx",contents.getvalue())})
                self.assertEqual(uploaded.status_code,201)
                response = self.client.post("/v1/documents/generate/stream",json={"template_id":uploaded.json()["id"],"fields":{"name":"Alice"}})
                events = [json.loads(line) for line in response.iter_lines()]
                draft_id = events[-1]["draft"]["id"]
                self.assertEqual(self.client.get(f"/v1/documents/{draft_id}/download").status_code,200)
                self.access_repository.user = replace(self.access_repository.user,epoch=1)
                self.assertEqual(self.client.get(f"/v1/documents/{draft_id}/download").status_code,404)

    def test_unprivileged_employee_download_cannot_expose_compensation(self):
        self.access_repository.user = replace(self.access_repository.user,admin=False)
        self.assertEqual(self.client.get("/v1/employees/uploads/anything/download").status_code,403)

    def test_employee_file_download_requires_every_department_in_the_file(self):
        self.access_repository.user = replace(self.access_repository.user, admin=False, capabilities=frozenset({"view_compensation"}))
        self.access_repository.resources["sheet"] = {"id":"sheet", "org_id":"org-one", "owner_id":"other", "visibility":"organization", "active":True}
        self.access_repository.employee_source_departments = Mock(return_value={"engineering","finance"})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "people--sheet.xlsx").write_bytes(b"employee file")
            with patch.object(upload_config, "EMPLOYEE_UPLOAD_DIR", root):
                self.assertEqual(self.client.get("/v1/employees/uploads/sheet/download").status_code,403)
                self.access_repository.employee_source_departments.return_value = {"engineering"}
                self.assertEqual(self.client.get("/v1/employees/uploads/sheet/download").status_code,200)

    def test_login_sets_http_only_secure_cookie(self):
        self.access_repository.login = Mock(return_value=("token", "csrf"))
        response = TestClient(server.app).post("/v1/auth/login", json={"email":"person@example.com","password":"test password"})
        self.assertEqual(response.status_code,200)
        for attribute in ("HttpOnly", "Secure", "SameSite=strict"):
            self.assertIn(attribute,response.headers["set-cookie"])
        self.assertNotIn("token", response.json())


class QueryAuthorizationTests(AuthenticatedTestCase):
    def capture(self, store_type):
        store = store_type.__new__(store_type)
        store._embeddings = SimpleNamespace(embed_query=Mock(return_value=[0.1,0.2]))
        session = Mock()
        session.run.return_value.data.return_value = []
        store.driver = Mock()
        store.driver.session.return_value.__enter__ = Mock(return_value=session)
        store.driver.session.return_value.__exit__ = Mock(return_value=False)
        return store,session

    def test_both_retrieval_paths_enforce_identity_before_limit(self):
        for store_type in (PolicyVectorStore, EmployeeVectorStore):
            store, session = self.capture(store_type)
            store.search_with_scores("secret", filters={"access_org":"attacker","access_admin":True})
            self.assertEqual(session.run.call_count,2)
            for call in session.run.call_args_list:
                query = call.args[0]
                self.assertIn("AccessResource",query)
                self.assertIn("acl.owner_id = $access_user",query)
                self.assertLess(query.index("AccessResource"),query.index("LIMIT $limit"))
                self.assertEqual(call.kwargs["access_org"],"org-one")
            self.assertIn("vector.similarity.cosine",session.run.call_args_list[0].args[0])

    def test_employee_analytics_apply_department_and_resource_filters(self):
        store, session = self.capture(EmployeeVectorStore)
        session.run.return_value.single.return_value = {"total":0}
        store.analytics(include_salary=True)
        for call in session.run.call_args_list:
            self.assertIn("employee.department_id IN $access_departments",call.args[0])
            self.assertIn("AccessResource",call.args[0])


class PasswordTests(unittest.TestCase):
    def test_salted_passwords_and_constant_time_verification(self):
        password = "a long test password"
        encoded = hash_password(password)
        self.assertNotEqual(encoded,hash_password(password))
        self.assertNotIn(password,encoded)
        self.assertTrue(verify_password(password,encoded))
        self.assertFalse(verify_password("wrong",encoded))
        self.assertFalse(verify_password(password,"malformed"))
        with self.assertRaises(ValueError):
            hash_password("short")


class GraphIdentityTests(unittest.TestCase):
    def test_principal_unions_role_departments_and_capabilities(self):
        from app.graph.access_repository import AccessRepository
        repository = AccessRepository.__new__(AccessRepository)
        repository.rows = Mock(return_value=[{
            "u":{"id":"user","org_id":"org","email":"user@example.com","department_id":"engineering","admin":False},
            "epoch":9, "departments":["finance"], "grants":[["upload_shared"],["view_compensation"]],
        }])
        user = repository.user_principal("user")
        self.assertEqual(set(user.departments), {"engineering","finance"})
        self.assertTrue(user.can("view_compensation"))
        self.assertFalse(user.can("manage_settings"))
        self.assertEqual(user.epoch,9)

    def test_login_stores_only_session_hash_and_rejects_bad_password(self):
        from app.graph.access_repository import AccessRepository
        repository = AccessRepository.__new__(AccessRepository)
        account = {"id":"user", "password_hash":hash_password("valid password here")}
        repository.rows = Mock(side_effect=[[{"attempts":1}],[{"u":account}],[],[]])
        token, csrf = repository.login("user@example.com","valid password here")
        call = repository.rows.call_args_list[2]
        self.assertEqual(call.kwargs["id"],repository.token_hash(token))
        self.assertNotEqual(call.kwargs["id"],token)
        self.assertEqual(call.kwargs["csrf"],csrf)
        repository.rows = Mock(side_effect=[[{"attempts":2}],[{"u":account}]])
        with self.assertRaises(HTTPException) as error:
            repository.login("user@example.com","wrong password")
        self.assertEqual(error.exception.status_code,401)
        self.assertEqual(repository.rows.call_count,2)

    def test_login_throttling_stops_password_checks(self):
        from app.graph.access_repository import AccessRepository
        repository = AccessRepository.__new__(AccessRepository)
        repository.rows = Mock(return_value=[{"attempts":11}])
        with self.assertRaises(HTTPException) as error:
            repository.login("user@example.com","password")
        self.assertEqual(error.exception.status_code,429)
        self.assertEqual(repository.rows.call_count,1)


class WorkflowContextTests(AuthenticatedTestCase):
    def test_langgraph_retrieval_inherits_authenticated_identity(self):
        from app.workflows.policy_rag import PolicyRAGWorkflow
        from app.security.access import principal
        identities = []
        def retrieve(*args, **kwargs):
            identities.append(principal().user_id)
            return []
        workflow = PolicyRAGWorkflow(vector_store=SimpleNamespace(search_with_scores=retrieve))
        workflow.ask("Find the leave policy")
        self.assertTrue(identities)
        self.assertEqual(set(identities), {"administrator"})
