"""A fake PyGObject/GStreamer backend for ``app/local_webrtc.py``.

:class:`FakeGi` provides the few ``gi.repository`` names that module uses, so it
runs unchanged without a GStreamer runtime. ``modules()`` goes into
``sys.modules`` before the import. With ``run_timers=False`` GLib timers only run
when a test calls :meth:`FakeGi.fire`; with ``True`` the main-loop thread runs
them when due. A ``peer`` object decides what the far end of ``webrtcbin`` does.
State numbers follow GStreamer's ``GstWebRTCICEConnectionState`` enum.
"""

import itertools
import threading
import time
from types import ModuleType, SimpleNamespace

NEW, CHECKING, CONNECTED, COMPLETED, FAILED, DISCONNECTED, CLOSED = range(7)


class Peer:
    """Default far end: a placeholder offer and no network activity."""

    def offer_sdp(self):
        return 'v=0\r\ns=fake-offer\r\n'

    def local_description_set(self, element):
        pass

    def remote_description_set(self, element, sdp_text):
        pass

    def close(self):
        pass


class Promise:
    def __init__(self, on_change=None):
        self.on_change = on_change
        self.reply = None

    def wait(self):
        pass

    def get_reply(self):
        return self.reply


class Element:
    """The ``webrtcbin`` element: signals, actions and ICE state."""

    def __init__(self, gi, peer):
        self.gi = gi
        self.peer = peer
        self.handlers = {}
        self.actions = []  # (action name, args), in emit order
        self.ice_state = NEW
        self.transceiver = SimpleNamespace(properties={})
        self.transceiver.set_property = self.transceiver.properties.__setitem__

    def connect(self, signal, handler):
        self.handlers[signal] = handler

    def disconnect_by_func(self, func):
        self.handlers = {k: v for k, v in self.handlers.items() if v != func}

    def get_property(self, name):
        assert name == 'ice-connection-state', name
        return self.ice_state

    def fire(self, signal, *args):
        if signal in self.handlers:
            self.handlers[signal](self, *args)

    def set_ice_state(self, state):
        self.ice_state = state
        self.fire('notify::ice-connection-state', None)

    def emit(self, action, *args):
        self.actions.append((action, args))
        if action == 'get-transceiver':
            return self.transceiver
        if action == 'create-offer':
            text = self.peer.offer_sdp()
            offer = SimpleNamespace(sdp=SimpleNamespace(as_text=lambda: text))
            promise = args[1]
            promise.reply = SimpleNamespace(get_value={'offer': offer}.get)
            promise.on_change(promise)
        elif action == 'set-local-description':
            self.peer.local_description_set(self)
        elif action == 'set-remote-description':
            self.peer.remote_description_set(self, args[0].sdp)
        return None


class Pipeline:
    def __init__(self, gi, description):
        self.description = description
        self.states = []
        self.webrtc = Element(gi, gi.peer_factory())

    def get_by_name(self, name):
        return self.webrtc if name == 'webrtc' else None

    def set_state(self, state):
        self.states.append(state)
        if state == 'PLAYING' and self.webrtc.gi.run_timers:
            # A real webrtcbin asks for negotiation from the GLib thread.
            self.webrtc.gi.add_timer(0, lambda: self.webrtc.fire('on-negotiation-needed'))
        elif state == 'NULL':
            self.webrtc.peer.close()


class FakeGi:
    def __init__(self, *, run_timers=False, peer_factory=Peer):
        self.run_timers = run_timers
        self.peer_factory = peer_factory
        self.pipelines = []
        self.timers = {}  # id -> (seconds, callback, due)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def add_timer(self, seconds, callback):
        with self._lock:
            timer_id = next(self._ids)
            self.timers[timer_id] = (seconds, callback, time.monotonic() + seconds)
        return timer_id

    def remove_timer(self, timer_id):
        with self._lock:
            return self.timers.pop(timer_id, None) is not None

    def fire(self, seconds):
        """Run the one pending timer with this interval, as GLib would."""
        [timer_id] = [i for i, t in self.timers.items() if t[0] == seconds]
        if not self.timers[timer_id][1]():
            self.remove_timer(timer_id)

    def _run_due(self):
        with self._lock:
            now = time.monotonic()
            due = [(i, t) for i, t in self.timers.items() if t[2] <= now]
        for timer_id, (seconds, callback, _) in due:
            if self.remove_timer(timer_id) and callback():
                with self._lock:
                    self.timers[timer_id] = (seconds, callback, now + seconds)

    def modules(self):
        """Return the ``sys.modules`` entries that stand in for PyGObject."""
        fake = self

        class MainLoop:
            def __init__(self):
                self._quit = threading.Event()

            def run(self):
                while not self._quit.wait(0.02):
                    if fake.run_timers:
                        fake._run_due()

            def quit(self):
                self._quit.set()

        def parse_launch(description):
            fake.pipelines.append(Pipeline(fake, description))
            return fake.pipelines[-1]

        def parse_sdp(text):
            ok = text.startswith('v=0')
            return ('OK' if ok else 'ERROR'), (text if ok else None)

        repository = ModuleType('gi.repository')
        repository.Gst = SimpleNamespace(
            init=lambda argv: None,
            parse_launch=parse_launch,
            State=SimpleNamespace(PLAYING='PLAYING', NULL='NULL'),
            Promise=SimpleNamespace(new=Promise, new_with_change_func=Promise),
        )
        repository.GLib = SimpleNamespace(
            MainLoop=MainLoop,
            timeout_add=lambda ms, fn: fake.add_timer(ms / 1000, fn),
            timeout_add_seconds=fake.add_timer,
            source_remove=fake.remove_timer,
        )
        repository.GstSdp = SimpleNamespace(
            SDPResult=SimpleNamespace(OK='OK'),
            SDPMessage=SimpleNamespace(new_from_text=parse_sdp),
        )
        repository.GstWebRTC = SimpleNamespace(
            WebRTCSDPType=SimpleNamespace(ANSWER='answer'),
            WebRTCSessionDescription=SimpleNamespace(
                new=lambda kind, sdp: SimpleNamespace(type=kind, sdp=sdp)
            ),
            WebRTCRTPTransceiverDirection=SimpleNamespace(SENDONLY='sendonly'),
        )
        gi = ModuleType('gi')
        gi.require_version = lambda name, version: None
        gi.repository = repository
        return {'gi': gi, 'gi.repository': repository}
