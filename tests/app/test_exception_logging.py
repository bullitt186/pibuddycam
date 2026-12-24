"""#6: a handler's log line says why it failed, at a shown level and without a secret.

Audit result: every handler in ``app/`` that logged only the exception type now logs it
through ``admin_auth.error_text``. Left as they were, on purpose:

* ``diagnostics.py``, two handlers: the failing call reads the journal, so the message can
  hold text whose secrets nobody can list (``TYPE_ONLY`` in the ``_structure`` file).
* Reasons that ``updater_install`` returns or stores (update state, install result) still
  name the type only: they are the status text of the console and of Home Assistant. The
  handler that builds one logs the message next to it.
* A command that fails by exit code raises nothing, so it still reports the code only.
"""

import contextlib
import errno
import io
import json
import logging
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote, quote_plus

PI_DIR = Path(__file__).resolve().parents[2] / 'app'
sys.path.insert(0, str(PI_DIR))

import admin_auth  # noqa: E402
import hotspot  # noqa: E402
import mqtt_probe  # noqa: E402
import privileged  # noqa: E402
import updater_install as ui  # noqa: E402
from tests.app import test_admin_integrations as integrations  # noqa: E402
from tests.app import test_setup_wizard as wizard_tests  # noqa: E402

PSK, PASSWORD, TOKEN = 'needle-psk-0451', 'needle-pass-0451', 'needle-token-0451'
WHY = 'broker said no'


def failing(error):
    """Return a callable that raises ``error`` (a string means a RuntimeError)."""

    def fail(*args, **kwargs):
        raise RuntimeError(error) if isinstance(error, str) else error

    return fail


class LogCase(unittest.TestCase):
    @contextlib.contextmanager
    def assertLogged(self, *secrets, why=WHY):
        # INFO is the level the programs run at, so a debug line does not count.
        with self.assertLogs('pibuddycam', 'INFO') as logs:
            yield
        text = '\n'.join(logs.output)
        self.assertIn(why, text)
        for secret in secrets:
            self.assertNotIn(secret, text)


class ErrorTextTests(unittest.TestCase):
    def check(self, message, shown, *secrets):
        self.assertEqual(admin_auth.error_text(RuntimeError(message), secrets), shown)

    def test_type_and_message(self):
        self.assertEqual(
            admin_auth.error_text(OSError(13, 'denied')), 'PermissionError: [Errno 13] denied'
        )
        self.assertEqual(admin_auth.error_text(TimeoutError()), 'TimeoutError')
        self.check('plain', 'RuntimeError: plain', '', '  ', None)
        self.check('got abc-def', 'RuntimeError: got <redacted>', 'abc', 'abc-def')
        bad = UnicodeEncodeError('utf-8', 'abc\udcff', 3, 4, 'surrogates not allowed')
        self.assertEqual(admin_auth.error_text(bad), 'UnicodeEncodeError')

    def test_secret_is_hidden_in_every_encoding(self):
        secrets = (' pa\'ss\\word ', 's3cr"et\\x', 'a@b c/d', "p'w\"q", 'pä\\ss', 'pä\x1bss')
        for secret in secrets:
            forms = [secret, secret.strip(), repr(secret.encode()), repr([json.dumps(secret)])]
            forms += [json.dumps(secret), json.dumps(secret, ensure_ascii=False), repr([secret])]
            forms += [quote(secret), quote(secret, safe=''), quote_plus(secret)]
            forms.append(quote(secret).lower())
            for form in forms:
                shown = admin_auth.error_text(RuntimeError(f'got <{form}> end'), (secret,))
                core = shown[shown.index('got <') + 5 : shown.rindex('> end')]
                self.assertIn(admin_auth.REDACTED, core, (secret, form))
                # Only quoting characters may be left around the placeholder.
                left = core.replace(admin_auth.REDACTED, '')
                self.assertEqual(left.strip(' \\\'"[]b'), '', (secret, form))

    def test_url_credentials_are_hidden_whatever_the_password_holds(self):
        for password in ('pw', 'p/w', 'p?w', 'p#w', 'p@w', 'p w', "p'w", 'p"w', '12/34', 'p w/x'):
            for user in ('needle-user', ''):
                self.check(
                    f'mqtt://{user}:{password}@h:1883 bad',
                    'RuntimeError: mqtt://<redacted>@h:1883 bad',
                )

    def test_url_query_is_hidden_and_a_plain_url_kept(self):
        for query in ("sig=a'b", 'sig=a"b', 'sig=ab&x=(1)'):
            self.check(
                f"url 'https://h/m?{query}'. end",
                "RuntimeError: url 'https://h/m?<redacted>'. end",
            )

        # Without credentials, port and path stay.
        message = 'GET https://host:443/m.json and mqtt://broker:1883 failed for a@b'
        self.check(message, f'RuntimeError: {message}')

    def test_one_bounded_line_without_half_a_secret(self):
        shown = admin_auth.error_text(RuntimeError('a\nFAKE\r\n' + 'x' * 1000))
        self.assertEqual(shown.splitlines(), [shown])
        self.assertEqual(len(shown), len('RuntimeError: ') + admin_auth.MAX_ERROR_TEXT)
        message = 'x' * (admin_auth.MAX_ERROR_TEXT - 4) + PSK
        self.assertNotIn('need', admin_auth.error_text(RuntimeError(message), (PSK,)))


class RunnerAndMqttTests(LogCase):
    CONFIG = SimpleNamespace(uri='mqtt://broker.example', username='needle-user', password=PASSWORD)

    def test_privileged_and_hotspot_hide_the_psk(self):
        for stdin in (PSK, json.dumps({'ssid': 'net', 'psk': PSK})):
            with self.assertLogged(PSK):
                privileged._invoke('network-apply', input=stdin, runner=failing(f'{WHY} {PSK}'))

        def runner(args, timeout):
            raise RuntimeError(f'{WHY}: {args}')

        with self.assertLogged(PSK):
            hotspot._run(runner, ['nmcli', 'wifi-sec.psk', PSK], 1)

    def test_every_probe_step_says_why(self):
        fail = failing(f'{WHY} to needle-user/{PASSWORD}')
        for step in ('connect', 'publish', 'subscribe', 'backend', 'probe'):
            names = ('connect', 'publish', 'subscribe', 'disconnect')
            backend = SimpleNamespace(**dict.fromkeys(names, lambda *a, **k: None))
            setattr(backend, step, fail)
            factory = fail if step == 'backend' else lambda config, timeout, b=backend: b
            unexpected = patch.object(mqtt_probe, '_probe', fail)
            with unexpected if step == 'probe' else contextlib.nullcontext():
                with self.assertLogged(PASSWORD, 'needle-user'):
                    mqtt_probe.probe(
                        self.CONFIG,
                        backend_factory=factory,
                        resolve=lambda *a: [None],
                        connect=lambda *a: io.BytesIO(),
                    )

    def test_reason_shown_to_the_user_hides_encoded_credentials(self):
        config = SimpleNamespace(username='', password='a@b c')
        for form in ('a@b c', 'a%40b%20c', 'a%40b+c'):
            self.assertEqual(
                mqtt_probe._safe_reason(f'refused {form}', config), 'refused <redacted>'
            )


class WizardSiteTests(wizard_tests.WizardTestBase, LogCase):
    def test_wizard_hides_credentials_submitted_and_staged_secrets(self):
        session = self.make_session(mqtt_tester=failing(f'{WHY} to {PASSWORD}'))
        with self.assertLogged(PASSWORD):
            session.submit(
                'mqtt',
                {'uri': 'mqtt://b.example', 'password': PASSWORD, 'enabled': True, 'test': True},
            )
        session = self.make_session(qr_decoder=failing(f'{WHY}: needle-qr'))
        with self.assertLogged('needle-qr'):
            session.submit('prusa_token', {'source': 'qr', 'qr': 'needle-qr'})
        session = self.make_session(activate_station=failing(f'{WHY} to {PSK}'))
        session.wifi = {'ssid': 'net', 'psk': PSK}
        with self.assertLogged(PSK):
            self.assertFalse(session._activate_station())
        session.token = TOKEN
        session._step_wifi = failing(f'{WHY}: {PSK} {TOKEN}')
        with self.assertLogged(PSK, TOKEN):
            session.submit('wifi', {'psk': PSK})


class AdminSiteTests(LogCase):
    # Borrow the fixture, not the base class, so its tests do not run again.
    setUp = integrations.IntegrationApiTests.setUp
    _build_app = integrations.IntegrationApiTests._build_app
    _seed = integrations.IntegrationApiTests._seed
    _login = integrations.IntegrationApiTests._login
    _headers = integrations.IntegrationApiTests._headers

    def post(self, app, path, body, *secrets, headers=None):
        with self.assertLogged(*secrets):
            app.handle(integrations._make_request('POST', path, body=body, headers=headers))

    def test_broker_test_hides_the_credentials(self):
        self._seed()
        app = self._build_app(mqtt_probe=failing(f'{WHY} to {PASSWORD}'))
        headers = self._headers(*self._login(app))
        body = {'uri': 'mqtt://broker.example', 'password': PASSWORD}
        self.post(app, '/api/mqtt/test', body, PASSWORD, headers=headers)

    def test_setup_routes_hide_submitted_and_staged_secrets(self):
        wizard = SimpleNamespace(
            token=TOKEN,
            wifi={'psk': PSK},
            submit=failing(f'{WHY}: {PASSWORD} {TOKEN}'),
            finish=failing(f'{WHY}: {PSK}'),
        )
        app = self._build_app(
            mode='setup', admin_hash='', wizard_factory=lambda: wizard, provisioning_state=None
        )
        self.post(app, '/setup/step/1', {'password': PASSWORD}, PASSWORD, TOKEN)
        self.post(app, '/setup/finish', {}, PSK)


class UpdaterTests(LogCase):
    """The real CLI and steps: a type-only status has the message next to it in the log."""

    URL = 'https://bob:needle-url-pass@host.example/m.json'

    def run_cli(self, argv, **patches):
        """Run the CLI with its own logging set-up; return everything written to stderr."""
        errors = io.StringIO()
        root = logging.getLogger()
        handlers, level = root.handlers[:], root.level
        root.handlers = []
        try:
            with contextlib.redirect_stderr(errors), patch.multiple(ui, **patches):
                ui.main(argv)
        finally:
            root.handlers = handlers
            root.setLevel(level)
        return errors.getvalue()

    def install(self, **patches):
        """``install`` a valid manifest, with the signature check stubbed."""
        manifest = SimpleNamespace(
            version='9.9.9',
            bundle_url='https://127.0.0.1:9/b.tar.zst',
            bundle_sha256='0' * 64,
            bundle_size=10,
        )
        stubs = patch.multiple(
            ui.updater,
            verify_file=lambda *a, **k: (True, ''),
            parse_manifest=lambda payload: manifest,
            classify_manifest=lambda *a, **k: SimpleNamespace(ok=True),
        )
        with tempfile.TemporaryDirectory() as data, stubs:
            path = Path(data) / 'm.json'
            path.write_text('{}', encoding='utf-8')
            argv = ['install', str(path), '--data-root', data, '--current-version', '0.0.1']
            patches.setdefault('default_free_space', lambda path: 10**12)
            return self.run_cli(argv, **patches)

    def test_failed_download_says_why(self):
        refused = urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused'))
        output = self.install(_download_to=failing(refused))
        self.assertIn('URLError: <urlopen error [Errno 111] Connection refused>', output)
        full = OSError(errno.ENOSPC, 'No space left on device')
        output = self.install(_download_to=failing(full))
        self.assertIn('OSError: [Errno 28] No space left on device', output)

    def test_staging_directory_and_free_space_say_why(self):
        real = tempfile.mkdtemp

        def mkdtemp(*args, **kwargs):
            if '.staging.' in kwargs.get('prefix', ''):
                raise FileExistsError(17, 'File exists', '/x/staging')
            return real(*args, **kwargs)

        with patch.object(ui.tempfile, 'mkdtemp', mkdtemp):
            self.assertIn("[Errno 17] File exists: '/x/staging'", self.install())
        output = self.install(default_free_space=failing(OSError(5, 'Input/output error')))
        self.assertIn('OSError: [Errno 5] Input/output error', output)

    def test_download_and_cli_fetch_hide_url_credentials(self):
        # http.client quotes the part after the colon without the scheme.
        fail = failing(f"{WHY}: nonnumeric port: 'needle-url-pass@host.example'")
        with patch.object(ui, '_download_to', fail), self.assertLogged('needle-url-pass'):
            ui.default_download(SimpleNamespace(bundle_url=self.URL, bundle_size=10), '/x')
        for command in ('check', 'install'):
            output = self.run_cli(
                [command, '--manifest-url', self.URL],
                _download_to=fail,
                recover_interrupted=lambda paths: None,
                _write_state=lambda *a, **k: None,
            )
            self.assertIn(WHY, output)
            self.assertNotIn('needle-url-pass', output)

    def test_failed_install_hides_the_callers_secrets(self):
        names = 'paths download verify_manifest_signature verify_bundle_signature free_space '
        names += 'extract build_venv preflight switch health_check restart_services '
        names += 'record_bad prune clock sleeper'
        with patch.object(ui, '_install_update', failing(f'{WHY} {PSK}')):
            with self.assertLogged(PSK):
                ui.install_update(None, secrets=(PSK,), **dict.fromkeys(names.split()))

        fail = failing(f'{WHY} {PSK}')
        with self.assertLogged(PSK):
            ui._effect(fail, log_secrets=(PSK,))
        with self.assertLogged(PSK):
            ui._wait_for_health(fail, iter((0, 100)).__next__, None, '1.0.0', (PSK,))

    def test_commands_and_release_switch_say_why(self):
        denied = failing(PermissionError(13, 'denied'))
        with patch.object(ui.subprocess, 'run', denied):
            with self.assertLogged(why='[Errno 13] denied'):
                ui.default_build_venv('/x', None)
            with patch.object(ui, '_resolve_binary', lambda *a: 'systemctl'):
                with self.assertLogged(why='[Errno 13] denied'):
                    ui.default_restart_services('1.0.0')
        with self.assertLogged(why='[Errno 13] denied'):
            ui._run_preflight_command(denied, ['x'], 1)
        with self.assertLogged(why='[Errno 13] denied'):
            ui.updater._runner_failure(PermissionError(13, 'denied'), 'a', 'b', 'c', 'd')
        with self.assertLogged(why="No such file or directory: '/nonexistent/s'"):
            paths = ui._paths_from_data_root('/nonexistent')
            result = ui.switch_release(paths, '/nonexistent/s', '1.0.0')
        self.assertEqual(result, (False, 'release activation failed (FileNotFoundError)'))

    def test_migration_dry_run_logs_the_message_and_returns_the_type(self):
        source = f'def parse_device(text):\n    raise ValueError("{WHY}")\n'
        with tempfile.TemporaryDirectory() as staging:
            Path(staging, 'config_schema.py').write_text(source, encoding='utf-8')
            script = ui._migration_dry_run_script(staging, __file__)
            argv = [sys.executable, '-B', '-c', script]
            child = ui.subprocess.run(argv, capture_output=True, text=True, check=False)
        with self.assertLogged(why=f'ValueError {WHY}'):
            reason = ui._migration_dry_run_reason(child)
        self.assertEqual(reason, 'release configuration migration dry-run failed (ValueError)')
