# SPDX-License-Identifier: GPL-3.0-or-later
"""Command-line client for the KiwiSDR Remote API (stdlib only).

    python -m kiwiremote ctl status
    python -m kiwiremote ctl connect kiwi.example.net:8073 --password secret --wait 10
    python -m kiwiremote ctl tune --khz 7074 --mode USB
    python -m kiwiremote ctl record-start --name "{date}_net" --max-seconds 3600
    python -m kiwiremote ctl record-stop
    python -m kiwiremote ctl disconnect

Prints the JSON response. Exit codes: 0 ok, 1 the API reported an error,
2 the API could not be reached.  --token or $KIWIREMOTE_API_TOKEN supplies a token.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

from .api import API_DATA_MODES, DEFAULT_PORT, PREFIX
from .state import MODES


class ApiClient:
    """Tiny client usable from other Python programs (e.g. FLDigi Net Scheduler)."""

    def __init__(self, host="127.0.0.1", port=DEFAULT_PORT, token=None, timeout=70.0):
        h = "[%s]" % host if ":" in host else host
        self.base = "http://%s:%d%s" % (h, port, PREFIX)
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None):
        """Returns (http_status, response dict). Raises OSError if unreachable."""
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {"ok": False, "error": {"code": "http_%d" % e.code, "message": str(e)}}
            finally:
                e.close()

    def info(self):
        return self.request("GET", "")

    def status(self):
        return self.request("GET", "/status")

    def connect(self, server, password="", wait=10, **kw):
        return self.request("POST", "/connect", dict(kw, server=server, password=password, wait=wait))

    def disconnect(self):
        return self.request("POST", "/disconnect", {})

    def tune(self, **kw):
        return self.request("POST", "/tune", kw)

    def record_start(self, **kw):
        return self.request("POST", "/record/start", kw)

    def record_stop(self):
        return self.request("POST", "/record/stop", {})

    def data_start(self, **kw):
        return self.request("POST", "/data/start", kw)

    def data_stop(self):
        return self.request("POST", "/data/stop", {})

    def data_squelch(self, **kw):
        return self.request("POST", "/data/squelch", kw)

    def data_text(self, since=0):
        return self.request("GET", "/data/text?since=%d" % int(since))

    def flamp_configure(self, **kw):
        return self.request("POST", "/flamp/configure", kw)

    def flamp_clear(self, identifier=None):
        return self.request("POST", "/flamp/clear", {} if identifier is None else {"id": identifier})

    def dsp(self, **kw):
        return self.request("POST", "/dsp", kw)

    def audio(self, **kw):
        return self.request("POST", "/audio", kw)

    def audio_clip(self, seconds=10.0, source="recent", raw=False, rate=48000):
        """Returns (http_status, wav_bytes or error_dict)."""
        qs = "seconds=%g&source=%s&raw=%s&rate=%d" % (
            float(seconds), source, "true" if raw else "false", int(rate))
        req = urllib.request.Request(self.base + "/audio/clip?" + qs, method="GET")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with self._opener.open(req, timeout=max(self.timeout, float(seconds) + 5.0)) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {"ok": False, "error": {"code": "http_%d" % e.code, "message": str(e)}}
            finally:
                e.close()


def _drop_none(d):
    return {k: v for k, v in d.items() if v is not None}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kiwiremote ctl", description="Control a running KiwiSDR Remote")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--token", default=os.environ.get("KIWIREMOTE_API_TOKEN"))
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info")
    sub.add_parser("status")
    c = sub.add_parser("connect")
    c.add_argument("server", help="host[:port], or https://host[:port] for TLS")
    c.add_argument("--tls", action="store_true", help="connect over TLS (Kiwis served over https)")
    c.add_argument("--password", default="")
    c.add_argument("--user")
    c.add_argument("--wait", type=float, default=10.0, help="seconds to wait for audio (0 = return at once)")
    c.add_argument("--session-limit-min", type=float)
    c.add_argument("--reset-interval-min", type=float)
    sub.add_parser("disconnect")
    t = sub.add_parser("tune")
    g = t.add_mutually_exclusive_group()
    g.add_argument("--hz", type=float)
    g.add_argument("--khz", type=float)
    t.add_argument("--mode", type=str.upper, choices=MODES)
    t.add_argument("--passband", type=int)
    r = sub.add_parser("record-start")
    r.add_argument("--path")
    r.add_argument("--dir")
    r.add_argument("--name", help="template: {date} {time} {freq_khz} {mode} {server}")
    r.add_argument("--max-seconds", type=float)
    sub.add_parser("record-stop")
    ds = sub.add_parser("data-start")
    ds.add_argument("--mode", required=True, type=str.upper, choices=list(API_DATA_MODES))
    ds.add_argument("--sweetspot", type=float, default=1500.0)
    ds.add_argument("--no-squelch", action="store_true")
    ds.add_argument("--threshold", type=int, default=20)
    ds.add_argument("--log-path")
    ds.add_argument("--log-dir")
    ds.add_argument("--log-name")
    sub.add_parser("data-stop")
    dq = sub.add_parser("data-squelch")
    dq.add_argument("--on", dest="squelch", action="store_true", default=None)
    dq.add_argument("--off", dest="squelch", action="store_false")
    dq.add_argument("--threshold", type=int)
    dt = sub.add_parser("data-text")
    dt.add_argument("--since", type=int, default=0)
    fc = sub.add_parser("flamp-configure")
    fc.add_argument("--dir")
    fc.add_argument("--auto-save", dest="auto_save", action="store_true", default=None)
    fc.add_argument("--no-auto-save", dest="auto_save", action="store_false")
    fcl = sub.add_parser("flamp-clear")
    fcl.add_argument("--id")
    au = sub.add_parser("audio")
    au.add_argument("--mute", dest="mute", action="store_true", default=None)
    au.add_argument("--unmute", dest="mute", action="store_false")
    ac = sub.add_parser("audio-clip")
    ac.add_argument("--seconds", type=float, default=10.0)
    ac.add_argument("--source", choices=("recent", "live"), default="recent")
    ac.add_argument("--raw", action="store_true")
    ac.add_argument("--rate", type=int, choices=(8000, 16000, 24000, 48000), default=48000)
    ac.add_argument("--out", required=True, help="output .wav file path")
    a = ap.parse_args(argv)

    cl = ApiClient(a.host, a.port, a.token)
    try:
        if a.cmd == "info":
            code, resp = cl.info()
        elif a.cmd == "status":
            code, resp = cl.status()
        elif a.cmd == "connect":
            code, resp = cl.connect(a.server, a.password, a.wait, **_drop_none({
                "user": a.user, "session_limit_min": a.session_limit_min,
                "reset_interval_min": a.reset_interval_min, "tls": a.tls or None}))
        elif a.cmd == "disconnect":
            code, resp = cl.disconnect()
        elif a.cmd == "tune":
            code, resp = cl.tune(**_drop_none({"freq_hz": a.hz, "freq_khz": a.khz,
                                               "mode": a.mode.upper() if a.mode else None,
                                               "passband": a.passband}))
        elif a.cmd == "record-start":
            code, resp = cl.record_start(**_drop_none({"path": a.path, "dir": a.dir, "name": a.name,
                                                       "max_seconds": a.max_seconds}))
        elif a.cmd == "record-stop":
            code, resp = cl.record_stop()
        elif a.cmd == "data-start":
            code, resp = cl.data_start(**_drop_none({
                "mode": a.mode, "sweetspot_hz": a.sweetspot, "squelch": not a.no_squelch,
                "threshold": a.threshold, "log_path": a.log_path,
                "log_dir": a.log_dir, "log_name": a.log_name,
            }))
        elif a.cmd == "data-stop":
            code, resp = cl.data_stop()
        elif a.cmd == "data-squelch":
            code, resp = cl.data_squelch(**_drop_none({"squelch": a.squelch, "threshold": a.threshold}))
        elif a.cmd == "data-text":
            code, resp = cl.data_text(since=a.since)
        elif a.cmd == "flamp-configure":
            code, resp = cl.flamp_configure(**_drop_none({"dir": a.dir, "auto_save": a.auto_save}))
        elif a.cmd == "flamp-clear":
            code, resp = cl.flamp_clear(a.id)
        elif a.cmd == "audio-clip":
            code, payload = cl.audio_clip(seconds=a.seconds, source=a.source, raw=a.raw, rate=a.rate)
            if code == 200 and isinstance(payload, bytes):
                with open(a.out, "wb") as f:
                    f.write(payload)
                resp = {"ok": True, "path": a.out, "bytes": len(payload)}
            else:
                resp = payload
        else:
            code, resp = cl.audio(**_drop_none({"mute": a.mute}))
    except OSError as e:
        sys.stderr.write("cannot reach KiwiSDR Remote at %s: %s\n" % (cl.base, getattr(e, "reason", e)))
        return 2
    print(json.dumps(resp, indent=2))
    return 0 if resp.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
