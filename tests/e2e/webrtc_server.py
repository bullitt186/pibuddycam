#!/usr/bin/env python3
"""E2E fixture for local WebRTC: the real aiohttp adapter with a fake GStreamer.

``server.py`` cannot upgrade to a WebSocket, so this serves the same synthetic
environment through ``admin_app.create_app``; :mod:`tests.fake_gi` replaces
PyGObject, and :class:`IcePeer` is the camera end of ICE: it sends a fixed H.264
offer and answers the browser's STUN checks (RFC 8489), so the browser's ICE
connection really connects. No DTLS or media follows. Needs aiohttp
(``image/requirements.lock``).
"""

from __future__ import annotations

import hmac
import secrets
import socket
import struct
import sys
import threading
import zlib
from pathlib import Path

E2E_DIR = Path(__file__).resolve().parent
sys.path[:0] = [str(E2E_DIR), str(E2E_DIR.parent)]

import fake_gi  # noqa: E402
import server  # noqa: E402  (also puts app/ on sys.path)
from aiohttp import web  # noqa: E402

import admin_app  # noqa: E402
import local_webrtc_signaling  # noqa: E402

STUN_COOKIE = 0x2112A442
USERNAME, INTEGRITY, XOR_MAPPED_ADDRESS = 0x0006, 0x0008, 0x0020
USE_CANDIDATE, FINGERPRINT = 0x0025, 0x8028


def local_address():
    """Return the default-route address (a browser does not check loopback)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(('192.0.2.1', 9))  # selects a route; sends nothing
        except OSError:
            return '127.0.0.1'
        return probe.getsockname()[0]


def _attribute(kind, value):
    return struct.pack('!HH', kind, len(value)) + value + b'\0' * (-len(value) % 4)


def _header(message_type, length, transaction):
    return struct.pack('!HHI', message_type, length, STUN_COOKIE) + transaction


def binding_response(request, password, address):
    """Return ``(response, attributes)`` for an authentic binding request, else ``None``."""
    if len(request) < 20 or struct.unpack('!HHI', request[:8])[::2] != (1, STUN_COOKIE):
        return None
    attributes, offset, signed = {}, 20, False
    while offset + 4 <= len(request):
        kind, length = struct.unpack('!HH', request[offset : offset + 4])
        value = request[offset + 4 : offset + 4 + length]
        attributes[kind] = value
        if kind == INTEGRITY:
            covered = _header(1, offset + 4, request[8:20]) + request[20:offset]
            signed = hmac.compare_digest(value, hmac.digest(password, covered, 'sha1'))
        offset += 4 + length + (-length % 4)
    if not signed:
        return None
    host, port = address
    mapped = struct.pack(
        '!BBHI',
        0,
        1,
        port ^ (STUN_COOKIE >> 16),
        struct.unpack('!I', socket.inet_aton(host))[0] ^ STUN_COOKIE,
    )
    body = _attribute(XOR_MAPPED_ADDRESS, mapped)
    covered = _header(0x0101, len(body) + 24, request[8:20]) + body
    body += _attribute(INTEGRITY, hmac.digest(password, covered, 'sha1'))
    covered = _header(0x0101, len(body) + 8, request[8:20]) + body
    body += _attribute(FINGERPRINT, struct.pack('!I', zlib.crc32(covered) ^ 0x5354554E))
    return _header(0x0101, len(body), request[8:20]) + body, attributes


class IcePeer(fake_gi.Peer):
    def __init__(self):
        self.ufrag = secrets.token_hex(4)
        self.password = secrets.token_hex(16)
        self.answer = ''
        self.checks = 0
        self.element = None
        self.closed = threading.Event()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((local_address(), 0))
        self.socket.settimeout(0.1)

    def offer_sdp(self):
        fingerprint = secrets.token_bytes(32).hex(':').upper()
        # VP8 is listed because Playwright's Chromium has no H.264 and would
        # reject the whole video line; the camera itself offers only H.264.
        return '\r\n'.join(
            [
                'v=0',
                'o=- 1 1 IN IP4 0.0.0.0',
                's=-',
                't=0 0',
                'a=group:BUNDLE video0',
                'a=ice-lite',
                'm=video 9 UDP/TLS/RTP/SAVPF 96 97',
                'c=IN IP4 0.0.0.0',
                'a=mid:video0',
                f'a=ice-ufrag:{self.ufrag}',
                f'a=ice-pwd:{self.password}',
                f'a=fingerprint:sha-256 {fingerprint}',
                'a=setup:actpass',
                'a=sendonly',
                'a=rtcp-mux',
                'a=msid:camera video',
                'a=rtpmap:96 H264/90000',
                'a=fmtp:96 packetization-mode=1;profile-level-id=42e01f',
                'a=rtpmap:97 VP8/90000',
                '',
            ]
        )

    def local_description_set(self, element):
        self.element = element
        candidate = (
            f'candidate:1 1 UDP 2122260223 {local_address()} '
            f'{self.socket.getsockname()[1]} typ host'
        )
        # From the GLib thread, after the offer has gone out.
        element.gi.add_timer(0, lambda: element.fire('on-ice-candidate', 0, candidate))
        threading.Thread(target=self._serve, daemon=True).start()

    def remote_description_set(self, element, sdp_text):
        self.answer = sdp_text

    def _serve(self):
        while not self.closed.is_set():
            try:
                data, address = self.socket.recvfrom(2048)
            except TimeoutError:
                continue
            reply = binding_response(data, self.password.encode(), address)
            if reply is None or not reply[1].get(USERNAME, b'').startswith(
                f'{self.ufrag}:'.encode()
            ):
                continue
            self.socket.sendto(reply[0], address)
            self.checks += 1
            if USE_CANDIDATE in reply[1] and self.element.ice_state == fake_gi.NEW:
                self.element.gi.add_timer(0, lambda: self.element.set_ice_state(fake_gi.CONNECTED))
        self.socket.close()

    def close(self):
        self.closed.set()


def session_report(pipeline):
    element = pipeline.webrtc
    return {
        'states': pipeline.states,
        'answer': element.peer.answer,
        'remote_candidates': sum(a == 'add-ice-candidate' for a, _ in element.actions),
        'checks': element.peer.checks,
        'ice_state': element.ice_state,
    }


def build_app():
    """Return ``(application, environment)`` with the fake ``gi`` installed."""
    gi = fake_gi.FakeGi(run_timers=True, peer_factory=IcePeer)
    sys.modules.update(gi.modules())
    registry = local_webrtc_signaling.ViewerRegistry()
    server.Environment.webrtc_viewers = registry
    environment = server.Environment()

    @web.middleware
    async def control(request, handler):
        if request.path == '/__e2e/reset':
            gi.pipelines.clear()
        elif request.path == '/__e2e/ice-failed':
            element = gi.pipelines[-1].webrtc
            gi.add_timer(0, lambda: element.set_ice_state(fake_gi.FAILED))
        elif request.path != '/__e2e/webrtc':
            return await handler(request)
        return web.json_response(
            {
                'viewers': registry.metrics()['active'],
                'sessions': [session_report(p) for p in gi.pipelines],
            }
        )

    application = admin_app.create_app(environment.app)
    application.middlewares.append(control)
    return application, environment


def main():
    application, environment = build_app()
    listener = socket.create_server(('127.0.0.1', 0))
    print(f'E2E_READY http://127.0.0.1:{listener.getsockname()[1]}', flush=True)
    try:
        web.run_app(application, sock=listener, print=None, shutdown_timeout=1)
    finally:
        environment.close()


if __name__ == '__main__':
    main()
