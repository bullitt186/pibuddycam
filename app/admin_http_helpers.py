"""Request parsing, integration and status helpers of the admin console.

Pure helpers for :class:`admin_http.AdminApp` and its handler mixins, moved out of
``admin_http`` unchanged so that module stays reviewable (#9). ``admin_http``
re-imports every name below, so ``admin_http._name`` keeps working. The module is
imported by ``admin_http`` after the constants it needs exist, so it must not be
imported on its own.
"""

import hashlib
import http.cookies
import json
import urllib.parse

import admin_auth
import mqtt_service
import mqtt_topics
import runtime_ipc
import ssh_control
from admin_http import (  # noqa: E402 - partially initialised, see above
    FINGERPRINT_BINDING_WARNING,
    MAX_INTEGRATION_BODY_BYTES,
    MAX_INTEGRATION_FIELD_CHARS,
    MAX_MQTT_TEST_REASON,
    MAX_SYSTEM_ACTION_BODY_BYTES,
    Response,
)

# --------------------------------------------------------------------------- #
# Request parsing helpers
# --------------------------------------------------------------------------- #


def _host_name(host):
    """Return the lowercase host of a ``Host`` header value, port stripped."""
    value = host.strip().lower()
    if value.startswith('['):
        end = value.find(']')
        return value[: end + 1] if end >= 0 else value
    return value.rsplit(':', 1)[0] if value.count(':') == 1 else value


def _scan_entries(results):
    """Return a bounded, typed copy of wizard scan results for the setup page."""
    entries = []
    for item in list(results or ())[:64]:
        if not isinstance(item, dict):
            continue
        ssid = item.get('ssid')
        if not isinstance(ssid, str) or not ssid:
            continue
        signal = item.get('signal')
        entries.append(
            {
                'ssid': ssid,
                'signal': signal if isinstance(signal, int) else 0,
                'secured': bool(item.get('secured', True)),
            }
        )
    return entries


def _header(headers, name):
    """Case-insensitive header lookup returning the first match or ``None``."""
    if not isinstance(headers, dict) or not isinstance(name, str):
        return None
    lowered = name.lower()
    for key, value in headers.items():
        if isinstance(key, str) and key.lower() == lowered:
            return value
    return None


def _query_int(value, default, low, high):
    """Parse a strict bounded integer query parameter, or ``None`` if invalid.

    An absent/empty value uses ``default``; a repeated value uses its first
    element. Anything non-integral or outside ``[low, high]`` is rejected.
    """
    if value is None or value == '':
        return default
    if isinstance(value, list):
        value = value[0] if value else ''
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed < low or parsed > high:
        return None
    return parsed


def _etag(data):
    """Return a strong, quoted ETag for ``data`` (a content hash)."""
    return '"' + hashlib.sha256(data).hexdigest()[:32] + '"'


def _if_none_match(request):
    """Return the request's ``If-None-Match`` value, or ``''``."""
    value = _header(request.headers, 'If-None-Match')
    return value if isinstance(value, str) else ''


def _without_csrf_header(headers):
    """Return ``headers`` with any ``X-CSRF-Token`` entry removed.

    The CSRF token is a per-session secret, so it is excluded from logs by name
    rather than relying on :data:`admin_auth.SENSITIVE_HEADERS`. The shape of
    ``headers`` (mapping or ``(name, value)`` pair sequence) is preserved.
    """
    if isinstance(headers, dict):
        return {
            name: value
            for name, value in headers.items()
            if not (isinstance(name, str) and name.lower() == 'x-csrf-token')
        }
    if isinstance(headers, (list, tuple)):
        return type(headers)(
            item
            for item in headers
            if not (
                isinstance(item, (list, tuple))
                and len(item) == 2
                and isinstance(item[0], str)
                and item[0].lower() == 'x-csrf-token'
            )
        )
    return headers


def session_token_from_cookie(cookie_header):
    """Return the session token from a raw ``Cookie`` header value, or ``''``.

    Extracted so a non-``admin_http.Request`` transport (the aiohttp adapter's
    WebSocket upgrade, which reads the header/cookie a different way) can
    reuse the exact same parsing instead of duplicating it.
    """
    if not isinstance(cookie_header, str) or not cookie_header:
        return ''
    cookie = http.cookies.SimpleCookie()
    try:
        cookie.load(cookie_header)
    except http.cookies.CookieError:
        return ''
    morsel = cookie.get(admin_auth.SESSION_COOKIE_NAME)
    return morsel.value if morsel is not None else ''


def _session_token(request):
    """Return the session token from the Cookie header, or ``''``."""
    return session_token_from_cookie(_header(request.headers, 'Cookie'))


def _csrf_token(request, body_data):
    """Return the CSRF token from ``X-CSRF-Token`` or the parsed body."""
    value = _header(request.headers, 'X-CSRF-Token')
    if isinstance(value, str) and value:
        return value
    value = body_data.get('csrf') if isinstance(body_data, dict) else None
    return value if isinstance(value, str) else ''


def _parse_body(request):
    """Parse a request body as JSON or form-encoded data; always a dict."""
    body = request.body
    if isinstance(body, bytes):
        try:
            text = body.decode('utf-8')
        except UnicodeDecodeError:
            text = body.decode('utf-8', 'replace')
    elif isinstance(body, str):
        text = body
    else:
        return {}
    if not text.strip():
        return {}

    content_type = _header(request.headers, 'Content-Type') or ''
    stripped = text.lstrip()
    if 'json' in content_type.lower() or stripped[:1] in ('{', '['):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return data
        if data is not None:
            return {}
    try:
        parsed = urllib.parse.parse_qs(text, keep_blank_values=True)
    except ValueError:
        return {}
    return {key: (values[0] if len(values) == 1 else values) for key, values in parsed.items()}


# --------------------------------------------------------------------------- #
# Integration request helpers (WP-UI3/WP-UI4; AC-5..AC-9/AC-17)
# --------------------------------------------------------------------------- #


def _body_size(request):
    """Return the byte length of ``request.body`` (0 for an unsupported type)."""
    body = request.body
    if isinstance(body, (bytes, bytearray)):
        return len(body)
    if isinstance(body, str):
        return len(body.encode('utf-8', 'replace'))
    return 0


def _bounded_reason(value):
    """Return a bounded, printable reason string (never a raw object)."""
    if isinstance(value, BaseException):
        value = str(value)
    return runtime_ipc.bounded_text(value, MAX_MQTT_TEST_REASON).strip()


def _system_action_body_error(request, body_data, allow_password=False):
    """Validate an update/reboot action body; return an error Response or None.

    These actions are fixed-command only, so their body must be empty apart from
    an optional inline re-auth ``password`` (which the route policy has already
    consumed). No submitted value is echoed. Anything larger than the bound is
    rejected before an action can run.
    """
    if _body_size(request) > MAX_SYSTEM_ACTION_BODY_BYTES:
        return Response(
            413,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "request body too large", "ok": false}',
        )
    if not isinstance(body_data, dict):
        return Response(
            400,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "invalid request body", "ok": false}',
        )
    allowed = {'password'} if allow_password else set()
    if any(key not in allowed for key in body_data):
        return Response(
            400,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "unknown field", "ok": false}',
        )
    return None


def _reset_body_error(request, body_data, allowed):
    """Validate a factory-reset body against an exact field allowlist.

    Fresh-window-only reset routes must never interpret a body field as the
    admin password, so any field outside ``allowed`` (including ``password``) is
    a bounded ``400``. No submitted value is echoed.
    """
    if _body_size(request) > MAX_INTEGRATION_BODY_BYTES:
        return Response(
            413,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "request body too large", "ok": false}',
        )
    if not isinstance(body_data, dict):
        return Response(
            400,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "invalid request body", "ok": false}',
        )
    if any(key not in allowed for key in body_data):
        return Response(
            400,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "unknown field", "ok": false}',
        )
    return None


def _bounded_hostname(hostname_fn):
    """Return the bounded local hostname from an injected source (never raises)."""
    try:
        value = hostname_fn()
    except Exception:  # noqa: BLE001 - a hostname must never crash a request
        return ''
    return runtime_ipc.bounded_text(value, 64)


def _integration_size_error(request):
    """Return a 413 response when the integration body is oversize, else ``None``."""
    if _body_size(request) > MAX_INTEGRATION_BODY_BYTES:
        return Response(
            413,
            {'Content-Type': 'application/json; charset=utf-8'},
            b'{"error": "request body too large", "ok": false}',
        )
    return None


def _integration_strings(body_data, names):
    """Return ``({name: str}, None)`` or ``(None, error_response)``.

    Every value is coerced to a string (``None`` becomes ``''``), bounded, and
    rejected on the wrong type so a JSON object/array can never be smuggled
    into a configuration document. Error responses carry no submitted value.
    """
    result = {}
    for name in names:
        value = body_data.get(name, '')
        if value is None:
            value = ''
        if not isinstance(value, str):
            return None, Response(
                400,
                {'Content-Type': 'application/json; charset=utf-8'},
                json.dumps(
                    {'ok': False, 'error': f'{name} must be a string'}, sort_keys=True
                ).encode('utf-8'),
            )
        if len(value) > MAX_INTEGRATION_FIELD_CHARS:
            return None, Response(
                400,
                {'Content-Type': 'application/json; charset=utf-8'},
                json.dumps({'ok': False, 'error': f'{name} is too long'}, sort_keys=True).encode(
                    'utf-8'
                ),
            )
        result[name] = value
    return result, None


def _redacted_uri(value):
    """Return ``value`` with any embedded userinfo removed (or ``''``).

    The schema already rejects an MQTT URI with userinfo, but a hand-written
    document could carry one; stripping it here means a credential in the URI
    can never reach the browser (AC-8/AC-17).
    """
    if not isinstance(value, str) or not value:
        return ''
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        return ''
    if parts.username is None and parts.password is None:
        return value
    host = parts.hostname or ''
    netloc = host
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is not None:
        netloc = f'{host}:{port}'
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _prusa_integration_view(device, secrets):
    """Return the redacted Prusa configured state (never the token/fingerprint)."""
    device = device if isinstance(device, dict) else {}
    secrets = secrets if isinstance(secrets, dict) else {}
    prusa = device.get('prusa') if isinstance(device.get('prusa'), dict) else {}
    server = prusa.get('server') if isinstance(prusa.get('server'), str) else ''
    token = ''
    secret_prusa = secrets.get('prusa')
    if isinstance(secret_prusa, dict) and isinstance(secret_prusa.get('token'), str):
        token = secret_prusa['token']
    fingerprint = device.get('fingerprint') if isinstance(device.get('fingerprint'), str) else ''
    return {
        'server': runtime_ipc.bounded_text(server, 256),
        'server_configured': bool(server),
        'token_configured': bool(token),
        'fingerprint_configured': bool(fingerprint),
        'fingerprint_warning': FINGERPRINT_BINDING_WARNING,
    }


def _mqtt_integration_view(device, secrets):
    """Return the redacted MQTT configured state and effective topic preview."""
    device = device if isinstance(device, dict) else {}
    secrets = secrets if isinstance(secrets, dict) else {}
    mqtt = device.get('mqtt') if isinstance(device.get('mqtt'), dict) else {}
    secret_mqtt = secrets.get('mqtt') if isinstance(secrets.get('mqtt'), dict) else {}
    uri = _redacted_uri(mqtt.get('uri'))
    client_id = mqtt.get('client_id') if isinstance(mqtt.get('client_id'), str) else ''
    ca_file = mqtt.get('ca_file') if isinstance(mqtt.get('ca_file'), str) else ''
    discovery_prefix = (
        mqtt.get('discovery_prefix')
        if isinstance(mqtt.get('discovery_prefix'), str) and mqtt.get('discovery_prefix')
        else mqtt_topics.DEFAULT_DISCOVERY_PREFIX
    )
    topic_prefix = (
        mqtt.get('topic_prefix')
        if isinstance(mqtt.get('topic_prefix'), str) and mqtt.get('topic_prefix')
        else mqtt_topics.DEFAULT_BASE_PREFIX
    )
    username = secret_mqtt.get('username') if isinstance(secret_mqtt.get('username'), str) else ''
    password = secret_mqtt.get('password') if isinstance(secret_mqtt.get('password'), str) else ''
    return {
        'enabled': mqtt.get('enabled') is True,
        'uri': runtime_ipc.bounded_text(uri, 256),
        'uri_configured': bool(uri),
        'client_id': runtime_ipc.bounded_text(client_id, 128),
        'ca_file_configured': bool(ca_file),
        'discovery_prefix': runtime_ipc.bounded_text(discovery_prefix, 128),
        'topic_prefix': runtime_ipc.bounded_text(topic_prefix, 128),
        'username_configured': bool(username),
        'password_configured': bool(password),
        'effective_topics': _effective_mqtt_topics(device, secrets),
    }


def _effective_mqtt_topics(device, secrets):
    """Return the bounded effective topic preview, or ``None`` when unavailable.

    Uses the same builders the MQTT service uses so the preview cannot drift
    from the published tree; a missing device identity yields ``None`` rather
    than a fabricated topic.
    """
    try:
        config = mqtt_service.MqttConfig.from_documents(
            device, secrets, device_seed=(device or {}).get('fingerprint')
        )
    except Exception:  # noqa: BLE001 - a preview must never crash a request
        return None
    device_id = getattr(config, 'device_id', '')
    base = getattr(config, 'topic_prefix', '') or mqtt_topics.DEFAULT_BASE_PREFIX
    discovery = getattr(config, 'discovery_prefix', '') or mqtt_topics.DEFAULT_DISCOVERY_PREFIX
    try:
        return {
            'availability': mqtt_topics.availability(device_id, base),
            'state': mqtt_topics.state(device_id, base),
            'update_state': mqtt_topics.update_state(device_id, base),
            'update_install': mqtt_topics.update_install(device_id, base),
            'discovery': mqtt_topics.discovery_device_topic(discovery, device_id),
        }
    except (ValueError, TypeError):
        return None


# --------------------------------------------------------------------------- #
# Status sub-views (defensive; injected callables must never crash a request)
# --------------------------------------------------------------------------- #


def _hotspot_view(controller):
    """Best-effort hotspot status view (never raises, never carries a secret)."""
    try:
        result = controller.status()
    except Exception:  # noqa: BLE001
        return {'ok': False, 'reason': 'hotspot status unavailable'}
    return {
        'ok': bool(getattr(result, 'ok', False)),
        'active': bool(getattr(result, 'active', False)),
        'ssid': getattr(result, 'ssid', ''),
        'address': getattr(result, 'address', ''),
        'reason': getattr(result, 'reason', ''),
    }


def _probe_view(probe):
    """Best-effort camera probe view (never raises)."""
    try:
        result = probe()
    except Exception:  # noqa: BLE001
        return {'ok': False, 'reason': 'camera probe unavailable'}
    return {
        'ok': bool(getattr(result, 'ok', False)),
        'reason': getattr(result, 'reason', ''),
        'sensors': getattr(result, 'sensors', 0),
    }


def _ssh_view(runner):
    """Best-effort SSH enabled view (never raises)."""
    try:
        result = ssh_control.ssh_enabled(runner)
    except Exception:  # noqa: BLE001
        return {'ok': False, 'enabled': None}
    return {
        'ok': bool(getattr(result, 'ok', False)),
        'enabled': bool(getattr(result, 'enabled', False)),
    }
