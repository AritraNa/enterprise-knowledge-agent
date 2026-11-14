import unittest
from unittest.mock import patch

from app.ingestion.web_importer import _validate_public_url


class WebImporterTests(unittest.TestCase):
    def test_shared_mode_requires_an_explicit_host_allowlist(self):
        with patch.dict(
            "os.environ",
            {"LOCAL_DEMO_MODE": "false", "WEBSITE_ALLOWED_HOSTS": ""},
            clear=False,
        ):
            with self.assertRaisesRegex(ValueError, "WEBSITE_ALLOWED_HOSTS"):
                _validate_public_url("https://example.com/policy")

    def test_unlisted_host_is_rejected_before_dns_resolution(self):
        with patch.dict(
            "os.environ",
            {
                "LOCAL_DEMO_MODE": "false",
                "WEBSITE_ALLOWED_HOSTS": "policies.example.com",
            },
            clear=False,
        ):
            with self.assertRaisesRegex(ValueError, "not in WEBSITE_ALLOWED_HOSTS"):
                _validate_public_url("https://example.com/policy")


if __name__ == "__main__":
    unittest.main()
