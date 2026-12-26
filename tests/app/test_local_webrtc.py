"""``local_webrtc`` against :mod:`tests.fake_gi`: GLib timers run only when a test fires them."""

import importlib
import sys
import unittest
from unittest import mock

from tests import fake_gi


class LocalWebrtcTestCase(unittest.TestCase):
    def setUp(self):
        self.gi = fake_gi.FakeGi()
        patcher = mock.patch.dict(sys.modules, self.gi.modules())
        patcher.start()  # stopping it also drops the freshly imported module
        self.addCleanup(patcher.stop)
        sys.modules.pop('local_webrtc', None)
        self.module = importlib.import_module('local_webrtc')
        self.events = []
        loop = mock.Mock()
        loop.call_soon_threadsafe = lambda schedule, event: self.events.append(event)
        self.session = self.module.LocalWebRTC(
            lambda sdp: ('offer', sdp),
            lambda candidate, mline: ('ice', candidate, mline),
            lambda reason: ('ended', reason),
            loop,
        )
        self.addCleanup(self.session.stop)

    def start(self):
        self.session.start()
        self.pipe = self.gi.pipelines[-1]
        self.webrtc = self.pipe.webrtc

    def actions(self, name):
        return [args for action, args in self.webrtc.actions if action == name]


class ConstructionTests(LocalWebrtcTestCase):
    def test_pipeline_reads_the_unpatched_mux_port_into_webrtcbin(self):
        self.start()
        stages = [s.strip() for s in self.pipe.description.split('!')]
        self.assertEqual(stages[0], 'tcpclientsrc host=127.0.0.1 port=8888 do-timestamp=true')
        self.assertEqual(stages[1], 'h264parse config-interval=-1')
        self.assertEqual(stages[2], 'rtph264pay config-interval=1 pt=96')
        self.assertIn('encoding-name=H264,payload=96', stages[3])
        self.assertEqual(stages[4], 'webrtcbin name=webrtc bundle-policy=max-bundle')
        self.assertEqual(self.pipe.states, ['PLAYING'])
        self.assertEqual(
            set(self.webrtc.handlers),
            {'on-ice-candidate', 'notify::ice-connection-state', 'on-negotiation-needed'},
        )

    def test_start_is_not_repeated(self):
        self.start()
        self.session.start()
        self.assertEqual(len(self.gi.pipelines), 1)


class NegotiationTests(LocalWebrtcTestCase):
    def test_negotiation_sends_one_sendonly_offer(self):
        self.start()
        self.webrtc.fire('on-negotiation-needed')
        self.webrtc.fire('on-negotiation-needed')
        self.gi.fire(3)  # the fallback must not offer a second time
        self.assertEqual(self.webrtc.transceiver.properties, {'direction': 'sendonly'})
        self.assertEqual(len(self.actions('create-offer')), 1)
        self.assertEqual(len(self.actions('set-local-description')), 1)
        self.assertEqual(self.events, [('offer', 'v=0\r\ns=fake-offer\r\n')])

    def test_fallback_offers_when_negotiation_is_never_requested(self):
        self.start()
        self.gi.fire(3)
        self.assertEqual([e[0] for e in self.events], ['offer'])

    def test_local_candidates_are_forwarded(self):
        self.start()
        self.webrtc.fire('on-ice-candidate', 0, 'candidate:1 fake')
        self.assertEqual(self.events, [('ice', 'candidate:1 fake', 0)])

    def test_answer_becomes_the_remote_description(self):
        self.start()
        self.session.handle_answer('v=0\r\nanswer')
        [(description, _promise)] = self.actions('set-remote-description')
        self.assertEqual((description.type, description.sdp), ('answer', 'v=0\r\nanswer'))

    def test_unparsable_answer_is_dropped(self):
        self.start()
        self.session.handle_answer('garbage')
        self.assertEqual(self.actions('set-remote-description'), [])

    def test_remote_candidate_reaches_webrtcbin(self):
        self.start()
        self.session.add_ice_candidate('candidate:2 fake', 1)
        self.assertEqual(self.actions('add-ice-candidate'), [(1, 'candidate:2 fake')])

    def test_input_without_a_peer_connection_is_ignored(self):
        self.session.handle_answer('v=0\r\n')
        self.session.add_ice_candidate('candidate:2 fake')
        self.assertEqual(self.gi.pipelines, [])


class IceLifecycleTests(LocalWebrtcTestCase):
    def pending(self):
        return sorted(t[0] for t in self.gi.timers.values())

    def test_watchdog_ends_a_session_that_never_connects(self):
        self.start()
        self.gi.fire(30)
        self.assertEqual(self.events, [('ended', 'no-ice-connection')])

    def test_connected_or_completed_cancels_the_watchdog(self):
        for state in (fake_gi.CONNECTED, fake_gi.COMPLETED):
            with self.subTest(state=state):
                self.start()
                self.webrtc.set_ice_state(state)
                self.assertNotIn(30, self.pending())
                self.session.stop()
        self.assertEqual(self.events, [])

    def test_recovery_within_the_grace_period_keeps_the_session(self):
        self.start()
        self.webrtc.set_ice_state(fake_gi.DISCONNECTED)
        self.webrtc.set_ice_state(fake_gi.DISCONNECTED)
        self.assertEqual(self.pending().count(15), 1)
        self.webrtc.set_ice_state(fake_gi.CONNECTED)
        self.assertNotIn(15, self.pending())
        self.assertEqual(self.events, [])

    def test_still_disconnected_after_the_grace_period_ends_the_session(self):
        self.start()
        self.webrtc.set_ice_state(fake_gi.DISCONNECTED)
        self.assertEqual(self.events, [])
        self.gi.fire(15)
        self.assertEqual(self.events, [('ended', 'ice-disconnected')])

    def test_silent_recovery_is_seen_when_the_grace_period_expires(self):
        self.start()
        self.webrtc.set_ice_state(fake_gi.DISCONNECTED)
        self.webrtc.ice_state = fake_gi.CHECKING  # no notification
        self.gi.fire(15)
        self.assertEqual(self.events, [])

    def test_failed_and_closed_end_the_session_once(self):
        for state, reason in ((fake_gi.FAILED, 'ice-failed'), (fake_gi.CLOSED, 'ice-closed')):
            with self.subTest(reason=reason):
                self.setUp()
                self.start()
                self.webrtc.set_ice_state(state)
                self.webrtc.set_ice_state(state)
                self.assertEqual(self.events, [('ended', reason)])


class TeardownTests(LocalWebrtcTestCase):
    def test_stop_releases_the_pipeline_timers_and_thread(self):
        self.start()
        thread = self.session._glib_thread
        self.webrtc.set_ice_state(fake_gi.DISCONNECTED)
        self.session.stop()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.pipe.states, ['PLAYING', 'NULL'])
        self.assertEqual(sorted(t[0] for t in self.gi.timers.values()), [3])
        self.assertNotIn('notify::ice-connection-state', self.webrtc.handlers)
        self.gi.fire(3)  # the leftover offer fallback does nothing
        self.session.add_ice_candidate('candidate:2 fake')
        self.session.stop()
        self.assertEqual(self.pipe.states, ['PLAYING', 'NULL'])
        self.assertEqual(self.webrtc.actions, [])
        self.assertEqual(self.events, [])
