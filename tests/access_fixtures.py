"""Explicit authenticated identities for isolated tests; no live graph connections."""
import unittest
from unittest.mock import patch
from app.security.access import AccessContext, Principal, current_access


class MemoryAccessRepository:
    def __init__(self):
        self.user = Principal("administrator", "org-one", "admin@example.com", "engineering", ("engineering",), frozenset(), True)
        self.resources = {}

    def authenticate(self, token):
        return (self.user, "test-csrf") if token == "test-session" else None

    def resource(self, resource_id):
        return self.resources.get(resource_id)

    def register_resource(self, user, resource_id, **kwargs):
        self.resources[resource_id] = {"id":resource_id,"org_id":user.org_id,"owner_id":user.user_id,"visibility":"personal","active":True,**kwargs}

    def retire_resource(self, resource_id, org_id):
        if resource_id in self.resources:
            self.resources[resource_id]["active"] = False

    def department_exists(self, org_id, department_id):
        return org_id == "org-one" and department_id in {"engineering", "finance"}

    def departments(self, org_id):
        return [{"id":"engineering","name":"Engineering"},{"id":"finance","name":"Finance"}]


class AuthenticatedTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.access_repository = MemoryAccessRepository()
        token = current_access.set(AccessContext(self.access_repository.user, self.access_repository))
        self.addCleanup(current_access.reset, token)
        patcher = patch("app.api.access.repository", return_value=self.access_repository)
        patcher.start()
        self.addCleanup(patcher.stop)
