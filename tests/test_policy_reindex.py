import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.api.routes import policies


class PolicyReindexTests(unittest.IsolatedAsyncioTestCase):
    async def test_reindexes_stored_file_with_original_metadata(self):
        stored_path = Path("data/uploads/policies/handbook--abc123.pdf")
        metadata = {
            "source_document": "Handbook.pdf",
            "policy_type": "HR",
            "owner_department": "People",
            "effective_date": "2026-01-01",
            "version": "v2",
        }
        run = AsyncMock(side_effect=[metadata, 7])
        store = SimpleNamespace(source_metadata=Mock())
        with (
            patch.object(policies, "require_resource") as authorize,
            patch.object(policies.uploads, "find_policy", return_value=stored_path),
            patch.object(policies.services, "_policy_vector_store", store),
            patch.object(policies, "principal", return_value=SimpleNamespace(org_id="org-one")),
            patch.object(policies, "run_in_threadpool", run),
        ):
            result = await policies.reindex_policy_upload("abc123")

        authorize.assert_called_once_with("abc123", delete=True)
        self.assertEqual(
            run.await_args_list[0].args,
            (store.source_metadata, "abc123", "org-one", str(stored_path.resolve())),
        )
        self.assertEqual(
            run.await_args_list[1].args,
            (policies.ingestion.policy, stored_path, "Handbook.pdf", "HR", "People", "2026-01-01", "v2"),
        )
        self.assertEqual(result.records_indexed, 7)
        self.assertEqual(result.upload_id, "abc123")

    async def test_reindexes_legacy_file_without_graph_metadata(self):
        stored_path = Path("data/uploads/policies/handbook--abc123.pdf")
        run = AsyncMock(side_effect=[None, 4])
        with (
            patch.object(policies, "require_resource"),
            patch.object(policies.uploads, "find_policy", return_value=stored_path),
            patch.object(policies.services, "_policy_vector_store", SimpleNamespace(source_metadata=Mock())),
            patch.object(policies, "principal", return_value=SimpleNamespace(org_id="org-one")),
            patch.object(policies, "run_in_threadpool", run),
        ):
            result = await policies.reindex_policy_upload("abc123")

        self.assertEqual(result.records_indexed, 4)
        self.assertEqual(result.filename, "handbook.pdf")
        self.assertEqual(
            run.await_args_list[1].args,
            (policies.ingestion.policy, stored_path, "handbook.pdf", None, None, None, None),
        )
