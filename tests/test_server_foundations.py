import unittest
from unittest.mock import patch

from app.api.resources import LazyResource
from fastapi.testclient import TestClient
from app.api import server


class _Resource:
    def __init__(self, created):
        created.append(True)
        self.value = "ready"
        self.closed = False

    def close(self):
        self.closed = True


class ServerFoundationTests(unittest.TestCase):
    def test_lazy_resource_does_not_connect_until_first_use(self):
        created = []
        resource = LazyResource(lambda: _Resource(created))

        self.assertEqual(created, [])
        self.assertEqual(resource.value, "ready")
        self.assertEqual(created, [True])
        underlying = resource.get()
        resource.close()
        self.assertTrue(underlying.closed)
        self.assertEqual(resource.value, "ready")
        self.assertEqual(created, [True, True])

    def test_legacy_keys_and_demo_mode_do_not_authenticate(self):
        with patch.dict("os.environ", {"LOCAL_DEMO_MODE":"true", "ADMIN_API_KEY":"expected"}):
            client = TestClient(server.app)
            for headers in ({}, {"X-Admin-Key":"expected"}, {"X-API-Key":"expected"}):
                self.assertEqual(client.get("/v1/templates", headers=headers).status_code, 401)


if __name__ == "__main__":
    unittest.main()
