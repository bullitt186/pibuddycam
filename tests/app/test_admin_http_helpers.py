"""#9: the helpers moved to admin_http_helpers stay reachable under their old admin_http names."""

import sys
import unittest
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / 'app'
sys.path.insert(0, str(PI_DIR))

import admin_http  # noqa: E402
import admin_http_helpers  # noqa: E402
import admin_http_system  # noqa: E402


class ReexportTests(unittest.TestCase):
    def test_admin_http_names_are_the_moved_functions(self):
        for name in ('_header', '_query_int', '_redacted_uri', '_system_action_body_error'):
            with self.subTest(name=name):
                self.assertIs(getattr(admin_http, name), getattr(admin_http_helpers, name))

    def test_a_mixin_uses_the_moved_function(self):
        self.assertIs(admin_http_system._bounded_reason, admin_http_helpers._bounded_reason)

    def test_a_moved_helper_still_works(self):
        self.assertEqual(admin_http._query_int('5', 1, 0, 10), 5)
        self.assertIsNone(admin_http._query_int('99', 1, 0, 10))


if __name__ == '__main__':
    unittest.main()
