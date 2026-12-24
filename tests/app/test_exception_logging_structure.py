"""#6: the ``main.py`` handlers (``main`` cannot be imported on the host) and the audit."""

import ast
import asyncio
import logging
import unittest
from types import SimpleNamespace

from tests.app import test_exception_logging as base

#: File name -> log calls that still name only the exception type.
TYPE_ONLY = {'diagnostics.py': 2}


def main_helper(name):
    """``main.py`` cannot be imported on the host, so compile one function on its own."""
    tree = ast.parse((base.PI_DIR / 'main.py').read_text(encoding='utf-8'))
    helper = next(node for node in tree.body if getattr(node, 'name', '') == name)
    namespace = {'asyncio': asyncio, 'admin_auth': base.admin_auth}
    namespace['log'] = logging.getLogger('pibuddycam.main')
    exec(compile(ast.Module([helper], []), 'main.py', 'exec'), namespace)  # noqa: S102
    return namespace[name]


class MainMqttTests(base.LogCase):
    def test_setup_and_start_failures_hide_the_credentials(self):
        stored = {'mqtt': {'username': 'needle-user', 'password': base.PASSWORD}}
        message = f'{base.WHY}: {base.TOKEN} needle-user/{base.PASSWORD}'
        with self.assertLogged(base.PASSWORD, 'needle-user', base.TOKEN):
            main_helper('_log_mqtt_unavailable')(RuntimeError(message), base.TOKEN, stored)
        service = SimpleNamespace(start=base.failing(message))
        secrets = (base.TOKEN, 'needle-user', base.PASSWORD)
        with self.assertLogged(*secrets):
            asyncio.run(main_helper('_start_mqtt_service')(service, 'mqtt://b', secrets))
        source = (base.PI_DIR / 'main.py').read_text(encoding='utf-8')
        self.assertIn('_log_mqtt_unavailable(e, token, secrets_doc)', source.split('except', 1)[1])


class AuditTests(unittest.TestCase):
    def test_handlers_log_the_message_at_a_level_the_programs_show(self):
        typed, hidden, silent = {}, [], []
        for path in sorted(base.PI_DIR.glob('*.py')):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if not isinstance(node, ast.ExceptHandler) or not node.name:
                    continue
                names = (f'type({node.name}).__name__', f'{node.name}.__class__.__name__')
                calls = [c for c in ast.walk(node) if isinstance(c, ast.Call)]
                logs = [
                    (ast.unparse(c.func), ast.unparse(c))
                    for c in calls
                    if ast.unparse(c.func).startswith(('log.', 'print'))
                ]
                count = sum(any(name in text for name in names) for _, text in logs)
                if count:
                    typed[path.name] = typed.get(path.name, 0) + count
                where = f'{path.name}:{node.lineno}'
                hidden += [where for f, text in logs if f == 'log.debug' and 'error_text(' in text]
                returns_type = any(name in ast.unparse(node) for name in names)
                shown = any(f != 'log.debug' and 'error_text(' in text for f, text in logs)
                if returns_type and not shown and path.name not in TYPE_ONLY:
                    silent.append(where)
        self.assertEqual((typed, hidden, silent), (TYPE_ONLY, [], []))
