"""Source-structure check for #2: main.py redacts through ``admin_auth.redact``.

Kept apart from test_redaction_call_sites.py so mutation testing can skip it
(scripts/mutate.sh ignores tests/app/*_structure.py).
"""

import ast
import unittest
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / 'app'


class MainTests(unittest.TestCase):
    def test_redact_secrets_delegates_to_admin_auth(self):
        # main.py needs aiohttp, so read the source instead of importing it.
        tree = ast.parse((PI_DIR / 'main.py').read_text(encoding='utf-8'))
        func = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'redact_secrets'
        )
        calls = [ast.unparse(n.func) for n in ast.walk(func) if isinstance(n, ast.Call)]
        self.assertEqual(calls, ['admin_auth.redact'])


if __name__ == '__main__':
    unittest.main()
