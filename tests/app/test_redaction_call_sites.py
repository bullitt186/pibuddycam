"""#2: every call site redacts through ``admin_auth.redact``, the one place that knows the secret shapes."""

import sys
import types
import unittest
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / 'app'
sys.path.insert(0, str(PI_DIR))

# signaling imports socketio; inject a minimal double (tests must not import it).
_socketio_stub = types.ModuleType('socketio')
_socketio_stub.AsyncClient = object
sys.modules.setdefault('socketio', _socketio_stub)

import admin_auth  # noqa: E402
import signaling  # noqa: E402
import updater_install  # noqa: E402

NEEDLE_A = 'needle-alpha-one'
NEEDLE_B = 'needle-beta-two'
PAYLOAD = {
    'note': f'seen {NEEDLE_A} and {NEEDLE_B}',
    'items': [NEEDLE_A, ('x', NEEDLE_B)],
    'mqtt_password': 'needle-gamma-three',
    'count': 3,
}


class _Sender:
    token = NEEDLE_A
    fingerprint = NEEDLE_B

    def _redact(self, value):
        return signaling.PrusaSignaling._redact(self, value)


class SignalingTests(unittest.TestCase):
    def test_secrets_and_sensitive_keys_are_removed_at_any_depth(self):
        shown = repr(signaling.PrusaSignaling._redact(_Sender(), PAYLOAD))
        for secret in (NEEDLE_A, NEEDLE_B, 'needle-gamma-three'):
            self.assertNotIn(secret, shown)
        self.assertIn(admin_auth.REDACTED, shown)

    def test_bytes_and_numbers_pass_through(self):
        sender = _Sender()
        self.assertEqual(signaling.PrusaSignaling._redact(sender, b'raw'), b'raw')
        self.assertEqual(signaling.PrusaSignaling._redact(sender, 7), 7)


class UpdaterInstallTests(unittest.TestCase):
    def test_literal_secret_is_replaced(self):
        self.assertEqual(
            updater_install._redact(f'failed with {NEEDLE_A}', (NEEDLE_A,)),
            f'failed with {admin_auth.REDACTED}',
        )

    def test_secret_longer_than_the_reason_limit_is_never_cut_in_half(self):
        secret = 'S3CRET' * 100
        shown = updater_install._redact(
            'x' * (updater_install.MAX_REASON_LENGTH - 5) + secret, (secret,)
        )
        self.assertNotIn('S3CR', shown)

    def test_non_text_reason_is_empty(self):
        self.assertEqual(updater_install._redact(None, (NEEDLE_A,)), '')


if __name__ == '__main__':
    unittest.main()
