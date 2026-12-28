# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTP/JSON remote-control API (stdlib only).

All routes live under /api/v1 so a later, incompatible API can be added as
/api/v2 next to it. Requests and responses are JSON. Every response has
"ok": true|false; errors carry {"error": {"code", "message"}} with a stable
code. See docs/API.md.

Security model (local-only by default)
--------------------------------------
* Binds to 127.0.0.1. Binding to any other address requires a token.
* Optional token: "Authorization: Bearer <token>" (or "X-Api-Token").
* POST bodies must be Content-Type application/json. A web page can't send
  that cross-origin without a CORS preflight, which this server never
  approves, so a browser can't be used to drive the API (CSRF).
* The Host header must name a loopback host (or the configured bind
  address), which defeats DNS-rebinding attacks.
"""

import hmac
import ipaddress
import json
import logging
import math
import queue
import socket
import socketserver
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .service import ApiError
from .network import BoundedConnections

API_DATA_MODES = ("AUTO", "MFSK16", "MFSK32", "MFSK64", "CONTESTIA-4-250")

log = logging.getLogger(__name__)

API_VERSION = 1
PREFIX = "/api/v1"
DEFAULT_PORT = 7373
MAX_BODY = 64 * 1024
MAX_WAIT = 60.0

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _is_loopback(host):
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _num(body, key, kind=float):
    v = body.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ApiError("bad_request", "%s must be a number" % key)
    try:
        if not math.isfinite(v):
            raise ValueError("non-finite")
        return kind(v)
    except (ValueError, OverflowError):
        raise ApiError("bad_request", "%s must be a finite number in range" % key)


def _str(body, key):
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise ApiError("bad_request", "%s must be a string" % key)
    return v


def _bool(body, key):
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, bool):
        raise ApiError("bad_request", "%s must be a boolean" % key)
    return v


def _qbool(query, key, default=False):
    if key not in query:
        return default
    raw = query[key][0].strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ApiError("bad_request", "%s must be true or false" % key)


def _qrate(query, default=48000):
    if "rate" not in query:
        return default
    try:
        rate = int(query["rate"][0])
    except ValueError as e:
        raise ApiError("bad_request", "rate must be one of 8000, 16000, 24000, 48000") from e
    if rate not in (8000, 16000, 24000, 48000):
        raise ApiError("bad_request", "rate must be one of 8000, 16000, 24000, 48000")
    return rate


def _streaming_wav_header(rate):
    # Standard 44-byte PCM WAV header with unknown (0xFFFFFFFF) length for live streaming.
    byte_rate = rate * 2
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 0xFFFFFFFF, b"WAVE",
        b"fmt ", 16, 1, 1, rate, byte_rate, 2, 16,
        b"data", 0xFFFFFFFF,
    )


class _Handler(BaseHTTPRequestHandler):
    server_version = "KiwiSDR-Remote/%s" % __version__
    protocol_version = "HTTP/1.1"
    timeout = 10.0

    # quiet default logging; route through logging at debug level
    def log_message(self, fmt, *args):
        log.debug("api %s - %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------------ plumbing
    def _send(self, status, payload):
        data = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status, code, message):
        self.close_connection = True
        self._send(status, {"ok": False, "error": {"code": code, "message": message}})

    def _check_access(self):
        api = self.server.api
        host = (self.headers.get("Host") or "").strip()
        if host.startswith("[") and "]" in host:        # [::1]:7373
            hostname = host[:host.index("]") + 1]
        elif host.count(":") == 1:                       # 127.0.0.1:7373
            hostname = host.split(":")[0]
        else:
            hostname = host
        if not (_is_loopback(hostname)
                or hostname in api.extra_hosts
                or hostname.strip("[]") in api.extra_hosts):
            raise ApiError("forbidden_host", "Host header %r not allowed" % host, 403)
        if api.token:
            auth = self.headers.get("Authorization", "")
            given = auth[7:].strip() if auth.lower().startswith("bearer ") else self.headers.get("X-Api-Token", "")
            if not hmac.compare_digest(given.encode(), api.token.encode()):
                raise ApiError("unauthorized", "missing or wrong API token", 401)

    def _body(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ApiError("bad_request", "Transfer-Encoding is not supported")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1 or (lengths and not lengths[0].isascii()) or (lengths and not lengths[0].isdigit()):
            self.close_connection = True
            raise ApiError("bad_request", "invalid Content-Length")
        if lengths and len(lengths[0]) > 10:
            raise ApiError("too_large", "request body too large", 413)
        length = int(lengths[0]) if lengths else 0
        if length > MAX_BODY:
            self.close_connection = True
            raise ApiError("too_large", "request body too large", 413)
        if ctype != "application/json":
            raise ApiError("unsupported_media_type", "POST bodies must be application/json", 415)
        raw = self.rfile.read(length) if length else b""
        if len(raw) != length:
            raise ApiError("bad_request", "incomplete request body")
        if not raw.strip():
            return {}
        try:
            body = json.loads(raw)
        except ValueError as e:
            raise ApiError("bad_json", "invalid JSON: %s" % e)
        if not isinstance(body, dict):
            raise ApiError("bad_json", "JSON body must be an object")
        return body

    def _dispatch(self, method):
        try:
            if self.server.closing.is_set():
                raise ApiError("unavailable", "API is disabled", 503)
            self._check_access()
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/") or "/"
            query = parse_qs(parts.query, keep_blank_values=False)
            routes = self.server.api.routes
            handler = routes.get((method, path))
            if handler is None:
                if any(p == path for _, p in routes):
                    raise ApiError("method_not_allowed", "%s not allowed on %s" % (method, path), 405)
                raise ApiError("not_found", "no such endpoint: %s" % path, 404)
            body = self._body() if method == "POST" else query
            if path == PREFIX + "/audio/clip":
                self._serve_audio_clip(query)
                return
            if path == PREFIX + "/audio/stream":
                self._serve_audio_stream(query)
                return
            status, payload = handler(body)
            payload = dict(payload)
            payload.setdefault("ok", status < 400)
            self._send(status, payload)
        except ApiError as e:
            self._error(e.http_status, e.code, str(e))
        except TimeoutError:
            self._error(408, "timeout", "request read timed out")
        except Exception as e:                     # never kill the server thread
            log.exception("api handler failed")
            self._error(500, "internal_error", "request could not be completed")

    def _serve_audio_clip(self, query):
        seconds = 10.0
        if "seconds" in query:
            try:
                seconds = float(query["seconds"][0])
            except ValueError as e:
                raise ApiError("bad_request", "seconds must be a number between 0.5 and 60") from e
        source = query["source"][0].strip().lower() if "source" in query else "recent"
        raw = _qbool(query, "raw", False)
        rate = _qrate(query, 48000)
        wav_data = self.server.api.service.capture_audio_clip(
            seconds=seconds, source=source, raw=raw, rate=rate)
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(wav_data)))
        self.send_header("Content-Disposition", 'inline; filename="kiwi_clip.wav"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(wav_data)

    def _serve_audio_stream(self, query):
        raw = _qbool(query, "raw", False)
        rate = _qrate(query, 48000)
        radio = self.server.api.service.radio
        try:
            q = radio.subscribe_audio(raw=raw)
        except RuntimeError as e:
            raise ApiError("conflict", str(e), 409) from e
        resampler = None
        cur_rate = None
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            self.wfile.write(_streaming_wav_header(rate))
            self.wfile.flush()
            while not self.server.closing.is_set():
                try:
                    item = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if item is None:
                    break
                in_rate, chunk = item
                if not chunk:
                    continue
                if abs(float(in_rate) - float(rate)) >= 1e-3:
                    if resampler is None or cur_rate != in_rate:
                        from .resample import StreamResampler
                        resampler = StreamResampler(in_rate, rate)
                        cur_rate = in_rate
                    import numpy as np
                    samples = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                    out = resampler.process(samples)
                    chunk = np.clip(np.rint(out * 32767.0), -32768, 32767).astype("<i2").tobytes()
                if chunk:
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            radio.unsubscribe_audio(q)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_OPTIONS(self):                          # no CORS, ever
        self._error(405, "method_not_allowed", "CORS is not supported")


class _Server(BoundedConnections, ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        # HTTPServer.server_bind() calls socket.getfqdn(), a reverse DNS lookup
        # that can block for 30 s+ on macOS. The name is never used here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class _Server6(_Server):
    address_family = socket.AF_INET6


class ApiServer:
    def __init__(self, service, host="127.0.0.1", port=DEFAULT_PORT, token=None):
        self.service = service
        self.host = host
        self.port = int(port)
        self.token = token or None
        self.extra_hosts = set()
        if not _is_loopback(host):
            if not self.token:
                raise ValueError("an API token is required when binding to %s (not loopback)" % host)
            self.extra_hosts.add(host)
            self.extra_hosts.add(host.strip("[]"))
        self._httpd = None
        self._thread = None
        self.routes = {
            ("GET", PREFIX): self._r_info,
            ("GET", PREFIX + "/status"): self._r_status,
            ("POST", PREFIX + "/connect"): self._r_connect,
            ("POST", PREFIX + "/disconnect"): self._r_disconnect,
            ("POST", PREFIX + "/tune"): self._r_tune,
            ("POST", PREFIX + "/record/start"): self._r_record_start,
            ("POST", PREFIX + "/record/stop"): self._r_record_stop,
            ("POST", PREFIX + "/data/start"): self._r_data_start,
            ("POST", PREFIX + "/data/stop"): self._r_data_stop,
            ("POST", PREFIX + "/data/squelch"): self._r_data_squelch,
            ("GET", PREFIX + "/data/text"): self._r_data_text,
            ("POST", PREFIX + "/flamp/configure"): self._r_flamp_configure,
            ("POST", PREFIX + "/flamp/clear"): self._r_flamp_clear,
            ("POST", PREFIX + "/dsp"): self._r_dsp,
            ("POST", PREFIX + "/audio"): self._r_audio,
            ("GET", PREFIX + "/audio/clip"): self._r_audio,
            ("GET", PREFIX + "/audio/stream"): self._r_audio,
        }

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        cls = _Server6 if ":" in self.host else _Server
        self._httpd = cls((self.host, self.port), _Handler)
        self._httpd.api = self
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="kiwi-api", daemon=True)
        self._thread.start()
        log.info("API listening on http://%s:%d%s%s", self.host, self.port, PREFIX,
                 " (token required)" if self.token else "")

    def stop(self):
        if self._httpd is not None:
            self._httpd.closing.set()
            self.service.radio.close_audio_streams()
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    @property
    def running(self):
        return self._httpd is not None

    @property
    def url(self):
        h = "[%s]" % self.host if ":" in self.host else self.host
        return "http://%s:%d%s" % (h, self.port, PREFIX)

    # ------------------------------------------------------------------ routes
    def _r_info(self, body):
        return 200, {
            "api": "kiwisdr-remote",
            "api_version": API_VERSION,
            "app_version": __version__,
            "endpoints": sorted("%s %s" % k for k in self.routes),
            "capabilities": {
                "connect": True, "tune": True, "record": True,
                "data": True, "flamp": True, "dsp": True, "audio": True,
                "audio_clip": True, "audio_stream": True, "tx": False,
            },
            "data_modes": list(API_DATA_MODES),
        }

    def _r_status(self, body):
        return 200, self.service.status()

    def _r_connect(self, body):
        server = _str(body, "server")
        if not server:
            raise ApiError("bad_request", "'server' is required, e.g. \"kiwi.example.net:8073\"")
        wait = min(MAX_WAIT, max(0.0, _num(body, "wait") or 0.0))
        compression = body.get("compression")
        if compression is not None and not isinstance(compression, bool):
            raise ApiError("bad_request", "compression must be true or false")
        tls = body.get("tls", False)
        if not isinstance(tls, bool):
            raise ApiError("bad_request", "tls must be true or false")
        st = self.service.connect(server, password=_str(body, "password") or "",
                                  user=_str(body, "user"), wait=wait,
                                  session_limit_min=_num(body, "session_limit_min"),
                                  reset_interval_min=_num(body, "reset_interval_min"),
                                  compression=compression, tls=tls)
        if wait:
            if st["state"] == "connected":
                return 200, st
            if st["state"] == "busy":
                return 503, dict(st, ok=False, error={"code": "busy", "message": st["last_error"]})
            if st["state"] == "failed":
                return 502, dict(st, ok=False, error={"code": "connect_failed", "message": st["last_error"]})
            return 504, dict(st, ok=False, error={"code": "timeout",
                                                  "message": "not connected after %g s; still trying" % wait})
        return 202, st

    def _r_disconnect(self, body):
        return 200, self.service.disconnect(reason="api")

    def _r_tune(self, body):
        freq = _num(body, "freq_hz")
        khz = _num(body, "freq_khz")
        if freq is not None and khz is not None:
            raise ApiError("bad_request", "give freq_hz or freq_khz, not both")
        if khz is not None:
            freq = khz * 1000.0
        mode = _str(body, "mode")
        pb = _num(body, "passband", int)
        if freq is None and mode is None and pb is None:
            raise ApiError("bad_request", "nothing to change: give freq_hz/freq_khz, mode or passband")
        return 200, {"tune": self.service.tune(freq, mode, pb, source="api")}

    def _r_record_start(self, body):
        info = self.service.start_recording(path=_str(body, "path"), directory=_str(body, "dir"),
                                            name=_str(body, "name"), max_seconds=_num(body, "max_seconds"))
        return 200, {"recording": info}

    def _r_record_stop(self, body):
        info = self.service.stop_recording(reason="api")
        return 200, {"recording": info or {"active": False}, "was_recording": info is not None}

    def _r_data_start(self, body):
        mode = _str(body, "mode")
        if mode is None:
            raise ApiError("bad_request", "mode is required (use %s)" % ", ".join(API_DATA_MODES))
        sweetspot = _num(body, "sweetspot_hz")
        if sweetspot is None:
            sweetspot = 1500.0
        squelch = _bool(body, "squelch")
        if squelch is None:
            squelch = True
        threshold = _num(body, "threshold", int)
        if threshold is None:
            threshold = 20
        info = self.service.api_start_data(
            mode, sweetspot, squelch=squelch, threshold=threshold,
            log_path=_str(body, "log_path"), log_dir=_str(body, "log_dir"),
            log_name=_str(body, "log_name"),
        )
        return 200, {"data": info}

    def _r_data_stop(self, body):
        was_active, info = self.service.api_stop_data()
        return 200, {"data": info, "was_active": was_active}

    def _r_data_squelch(self, body):
        squelch = _bool(body, "squelch")
        threshold = _num(body, "threshold", int)
        if squelch is None and threshold is None:
            raise ApiError("bad_request", "give squelch and/or threshold")
        return 200, {"data": self.service.api_set_data_squelch(squelch=squelch, threshold=threshold)}

    def _r_data_text(self, query):
        since = 0
        if "since" in query:
            raw = query["since"][0]
            try:
                since = int(raw)
            except ValueError as e:
                raise ApiError("bad_request", "since must be a non-negative integer") from e
        return 200, self.service.data_text_since(since)

    def _r_flamp_configure(self, body):
        directory = _str(body, "dir")
        auto_save = _bool(body, "auto_save")
        if directory is None and auto_save is None:
            raise ApiError("bad_request", "give dir and/or auto_save")
        return 200, {"flamp": self.service.api_configure_flamp(directory=directory, auto_save=auto_save)}

    def _r_flamp_clear(self, body):
        return 200, {"flamp": self.service.api_clear_flamp(identifier=_str(body, "id"))}

    def _r_dsp(self, body):
        settings = {}
        for k in ("bandpass_enabled", "notch_enabled", "nr", "auto_notch", "nb", "manual_notch"):
            v = _bool(body, k)
            if v is not None:
                settings[k] = v
        for k in ("bandpass_center", "bandpass_width", "notch_center", "notch_width",
                  "nb_gate_us", "nb_threshold"):
            v = _num(body, k)
            if v is not None:
                settings[k] = v
        return 200, {"dsp": self.service.api_set_dsp(settings)}

    def _r_audio(self, body):
        mute = _bool(body, "mute")
        return 200, {"audio": self.service.api_set_audio(mute=mute)}
