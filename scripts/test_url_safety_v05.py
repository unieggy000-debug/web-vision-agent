"""Offline URL and browser-navigation guard tests."""

import unittest
from unittest.mock import MagicMock, patch

from agent.batch import validate_tasks
from tools.url_safety import assert_final_page_url, install_navigation_guard, validate_public_url


class UrlSafetyTests(unittest.TestCase):
    def test_static_public_and_unsafe_urls(self):
        self.assertEqual(validate_public_url("https://example.org/design"), "https://example.org/design")
        for value in (
            "http://127.0.0.1/private", "http://169.254.169.254/latest",
            "http://localhost/admin", "https://user:pass@example.org/",
            "https://example.org:8443/", "https://example.org/?access_token=fake",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_public_url(value)

    def test_dns_resolution_rejects_private_result(self):
        with patch("tools.url_safety.socket.getaddrinfo", return_value=[(None, None, None, None, ("10.0.0.4", 0))]), \
             patch("tools.url_safety._assert_global_dns.cache_clear"):
            # Call the uncached implementation so test order cannot affect it.
            with self.assertRaisesRegex(ValueError, "private or reserved"):
                validate_public_url("https://public-looking.example", resolve_dns=True)

    def test_navigation_guard_aborts_unsafe_redirect(self):
        page = MagicMock()
        install_navigation_guard(page)
        handler = page.route.call_args.args[1]
        route = MagicMock()
        request = MagicMock()
        request.is_navigation_request.return_value = True
        request.url = "http://127.0.0.1/admin"
        handler(route, request)
        route.abort.assert_called_once_with("blockedbyclient")
        route.continue_.assert_not_called()

    def test_final_page_url_and_batch_manifest_fail_closed(self):
        page = MagicMock()
        page.url = "http://localhost/final"
        with self.assertRaises(ValueError):
            assert_final_page_url(page)
        with self.assertRaisesRegex(ValueError, "unsafe URL"):
            validate_tasks([{"task_id": "unsafe", "goal": "research", "target_url": "http://10.0.0.1"}])


if __name__ == "__main__":
    unittest.main()
