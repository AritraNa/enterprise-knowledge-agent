import unittest
from unittest.mock import patch

from app.api.server import _LazyResource, _demo_access_allowed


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
        resource = _LazyResource(lambda: _Resource(created))

        self.assertEqual(created, [])
        self.assertEqual(resource.value, "ready")
        self.assertEqual(created, [True])
        underlying = resource.get()
        resource.close()
        self.assertTrue(underlying.closed)
        self.assertEqual(resource.value, "ready")
        self.assertEqual(created, [True, True])

    def test_shared_api_fails_closed_without_key_or_local_mode(self):
        with patch.dict(
            "os.environ",
            {"LOCAL_DEMO_MODE": "false", "ADMIN_API_KEY": "expected"},
            clear=False,
        ):
            self.assertFalse(_demo_access_allowed(None))
            self.assertFalse(_demo_access_allowed("wrong"))
            self.assertTrue(_demo_access_allowed("expected"))

    def test_explicit_local_demo_mode_allows_keyless_access(self):
        with patch.dict("os.environ", {"LOCAL_DEMO_MODE": "true"}, clear=False):
            self.assertTrue(_demo_access_allowed(None))


if __name__ == "__main__":
    unittest.main()
