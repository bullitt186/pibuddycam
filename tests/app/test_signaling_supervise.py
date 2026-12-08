"""#4: the reconnect loop must not leave the dead client's engineio tasks running."""

import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PI_DIR = Path(__file__).resolve().parents[2] / 'app'
sys.path.insert(0, str(PI_DIR))

# signaling imports socketio; inject a minimal double (tests must not import it).
_socketio_stub = types.ModuleType('socketio')
_socketio_stub.AsyncClient = object
sys.modules.setdefault('socketio', _socketio_stub)

import signaling  # noqa: E402

REAL_SLEEP = asyncio.sleep


class FakeEio:
    """Stands in for engineio's client: two background loops that never end by themselves."""

    def __init__(self):
        self.state = 'connected'
        self.read_loop_task = asyncio.ensure_future(REAL_SLEEP(3600))
        self.write_loop_task = asyncio.ensure_future(REAL_SLEEP(3600))


class FakeSio:
    connected = False

    def __init__(self, disconnect_error=None):
        self.eio = FakeEio()
        self._disconnect_error = disconnect_error

    async def disconnect(self):
        if self._disconnect_error:
            raise self._disconnect_error


class FakeSignaling(signaling.PrusaSignaling):
    def __init__(self, first):
        self._first = first
        super().__init__('fp', 'tok', state=None)

    def _new_client(self):
        first, self._first = self._first, None
        return first or FakeSio()

    def _setup_handlers(self):
        pass

    async def _connect_once(self):
        pass


class SuperviseTests(unittest.IsolatedAsyncioTestCase):
    async def _replace_dead_client(self, old):
        sig = FakeSignaling(old)

        async def fast_sleep(_delay):
            await REAL_SLEEP(0)

        with patch('signaling.asyncio.sleep', fast_sleep):
            task = asyncio.ensure_future(sig.supervise())
            for _ in range(50):
                if sig.sio is not old:
                    break
                await REAL_SLEEP(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertIsNot(sig.sio, old)

    async def test_failing_disconnect_does_not_orphan_the_engineio_tasks(self):
        old = FakeSio(disconnect_error=RuntimeError('boom'))
        loops = [old.eio.read_loop_task, old.eio.write_loop_task]
        await self._replace_dead_client(old)
        self.assertEqual([task.done() for task in loops], [True, True])

    async def test_clean_disconnect_leaves_no_running_task_either(self):
        old = FakeSio()
        loops = [old.eio.read_loop_task, old.eio.write_loop_task]
        await self._replace_dead_client(old)
        self.assertEqual([task.done() for task in loops], [True, True])


if __name__ == '__main__':
    unittest.main()
