# SPDX-License-Identifier: GPL-3.0-or-later
"""Qt-free application service: the one place that connects, tunes, records and
enforces the session policy. The GUI, the HTTP API and headless mode all drive
this class, so whatever one of them does, the others see.

Session policy (all values configurable; 0 turns an item off)
--------------------------------------------------------------
* Session limit: total connected time per connect() call. Default: none when
  a password was given (the session keeps going, with periodic resets), 45 min
  without. At the limit the recording is closed and the connection dropped.
* Periodic reset: every 120 min of connection, disconnect for 15 s and
  reconnect, which is polite to Kiwi operators. A session limit, if any,
  keeps counting across resets.
* Servers reached over loopback, private (RFC 1918 / ULA) or link-local
  addresses are exempt from both by default: that is your own Kiwi.
  Locality is decided from the address actually connected to, after connecting.
* Explicit per-connect overrides (session_limit_min / reset_interval_min)
  always win, including for local servers.

Locking: the radio emits events from its worker thread, and disconnect()
joins that thread. Never call radio.connect()/disconnect() while holding
self._lock, and never take self._lock in the event handler.
"""

import dataclasses
import ipaddress
import logging
import math
import os
import re
import string
import threading
import time

from .commands import CommandQueue, command
from . import __version__
from .radio import BUSY, CONNECTED, FAILED, RadioController
from .state import ServerSpec

log = logging.getLogger(__name__)

TICK_SECONDS = 0.5


@dataclasses.dataclass
class SessionPolicy:
    limit_with_password_min: float = 0.0     # 0 = no limit: keep going, reset every 2 h
    limit_without_password_min: float = 45.0
    reset_interval_min: float = 120.0
    reset_pause_s: float = 15.0
    exempt_local: bool = True

    @classmethod
    def from_dict(cls, d):
        p = cls()
        for f in dataclasses.fields(cls):
            if f.name in (d or {}):
                setattr(p, f.name, f.type(d[f.name]) if f.type is not bool else bool(d[f.name]))
        return p


def is_local_address(addr):
    """True for loopback, private, link-local and unique-local addresses."""
    if not addr:
        return False
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local


class ApiError(Exception):
    """Error with a stable machine-readable code (used by the HTTP API)."""

    def __init__(self, code, message, http_status=400):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


_SAFE = re.compile(r"[^A-Za-z0-9._+-]+")


def _safe(text):
    return _SAFE.sub("_", str(text)).strip("._") or "x"


def s_units(dbm):
    """dBm -> 'S7', 'S9+20' (HF convention: S9 = -73 dBm, 6 dB per S-unit)."""
    if dbm >= -73:
        over = int(round(dbm + 73))
        return "S9+%d" % over if over >= 1 else "S9"
    s = max(0, 9 + int(round((dbm + 73) / 6)))
    return "S%d" % s


class _Session:
    def __init__(self, spec, limit_override, reset_override):
        self.spec = spec
        self.limit_override = limit_override      # minutes, None = use policy
        self.reset_override = reset_override
        self.started = None        # service clock at first CONNECTED
        self.connected_at = None   # service clock at the latest CONNECTED
        self.local = None          # decided after connecting
        self.limit_s = None
        self.reset_s = None
        self.resets = 0
        self.reset_until = None    # service clock when a reset pause ends
        self.ended = None          # reason, once over


class KiwiService:
    def __init__(self, on_event=None, policy=None, compression=True, record_dir=None,
                 clock=time.monotonic, start_ticker=True):
        self._on_event = on_event or (lambda kind, payload: None)
        self.policy = policy or SessionPolicy()
        self.record_dir = record_dir or default_record_dir()
        self._clock = clock
        self._lock = threading.RLock()
        self._commands = CommandQueue()
        self._session = None
        self._rec_deadline = None
        self._rec_max = None
        self._data_session = 0
        self._data_decoder = None
        self._data_lock = threading.Lock()
        self._data_log_file = None
        self._data_log_path = None
        self._data_text_buf = ""
        self._data_text_base = 0
        self._data_text_seq = 0
        self._data_info = {
            "active": False, "state": "stopped", "mode": None,
            "sweetspot_hz": None, "squelch": True, "threshold": 20,
            "quality": 0, "log_path": None,
        }
        from .flamp import FlampWorker
        self._flamp = FlampWorker(self._emit)
        self.radio = RadioController(on_event=self._on_radio_event, compression=compression)
        self._stop = threading.Event()
        self._shutdown_lock = threading.Lock()
        self._closed = False
        self._ticker = None
        if start_ticker:
            self._ticker = threading.Thread(target=self._tick_loop, name="kiwi-service", daemon=True)
            self._ticker.start()

    # ------------------------------------------------------------------ events
    def _emit(self, kind, payload=None):
        try:
            self._on_event(kind, payload)
        except Exception:
            log.exception("event handler failed for %s", kind)

    def _on_radio_event(self, kind, payload):
        # Runs on the worker thread: no self._lock here (see module docstring).
        if kind == "state" and payload[0] == CONNECTED:
            s = self._session
            if s is not None and s.ended is None:
                now = self._clock()
                if s.started is None:
                    s.started = now
                s.connected_at = now
                if s.local is None:
                    s.local = is_local_address(self.radio.peer_address())
                    self._apply_policy(s)
                self._emit("session", self.session_info())
        self._emit(kind, payload)

    def _on_data_event(self, kind, payload):
        if payload["session"] != self._data_session:
            return
        if kind == "data_raw":
            self._flamp.feed(payload["data"])
            return
        if kind == "data_text":
            text = payload["text"]
            with self._data_lock:
                self._data_text_buf += text
                self._data_text_seq += len(text)
                if len(self._data_text_buf) > 65536:
                    drop = len(self._data_text_buf) - 65536
                    self._data_text_buf = self._data_text_buf[drop:]
                    self._data_text_base += drop
                log_file = self._data_log_file
                if log_file is not None:
                    try:
                        log_file.write(text)
                        log_file.flush()
                    except OSError:
                        log.exception("digital text log write failed")
                        self._close_data_log_locked()
        elif kind == "data_quality":
            with self._data_lock:
                self._data_info["quality"] = round(payload["value"])
        elif kind == "data_state":
            from .digital import api_data_mode
            with self._data_lock:
                self._data_info["active"] = bool(payload["active"])
                self._data_info["state"] = payload["state"]
                if "mode" in payload:
                    self._data_info["mode"] = api_data_mode(payload["mode"])
                if "sweetspot_hz" in payload:
                    self._data_info["sweetspot_hz"] = payload["sweetspot_hz"]
                if not payload["active"]:
                    self._data_info["quality"] = 0
                    self._close_data_log_locked()
                    self._data_info["log_path"] = None
            if not payload["active"]:
                try:
                    self._flamp.submit("flush")
                except RuntimeError as error:
                    self._emit("flamp_status", str(error))
        self._emit(kind, payload)

    def _close_data_log_locked(self):
        f, self._data_log_file = self._data_log_file, None
        self._data_log_path = None
        if f is not None:
            try:
                f.close()
            except OSError:
                pass

    def _apply_policy(self, s):
        p = self.policy
        exempt = p.exempt_local and s.local
        if s.limit_override is not None:
            limit = s.limit_override
        elif exempt:
            limit = 0
        else:
            limit = p.limit_with_password_min if s.spec.password else p.limit_without_password_min
        if s.reset_override is not None:
            reset = s.reset_override
        else:
            reset = 0 if exempt else p.reset_interval_min
        s.limit_s = limit * 60.0 if limit and limit > 0 else None
        s.reset_s = reset * 60.0 if reset and reset > 0 else None

    @command
    def set_audio_output(self, device_key, gain=1.0, output=1):
        self._validate_audio_output(output, gain)
        ok = self.radio.set_audio_device(device_key, gain, output=output)
        self._emit("audio_output", {"output": output, "enabled": bool(device_key) and ok})
        return ok

    @command
    def set_audio_gain(self, gain, output=1):
        self._validate_audio_output(output, gain)
        self.radio.set_audio_gain(gain, output=output)

    @staticmethod
    def _validate_audio_output(output, gain):
        if output not in (1, 2):
            raise ValueError("audio output must be 1 or 2")
        if not math.isfinite(gain) or not 0 <= gain <= 2:
            raise ValueError("audio gain must be between 0 and 2")

    # ------------------------------------------------------------------ connection
    def connect(self, server, password="", user=None, wait=0.0,
                session_limit_min=None, reset_interval_min=None, compression=None, tls=False):
        session = self._connect(server, password, user, 0.0, session_limit_min,
                                reset_interval_min, compression, tls)
        # Waiting for network readiness must not block disconnect or timer commands.
        end = time.monotonic() + max(0.0, float(wait))
        while (time.monotonic() < end and self._session is session
               and session.ended is None and self.radio.state not in (CONNECTED, FAILED, BUSY)):
            time.sleep(0.05)
        return self.status()

    @command
    def _connect(self, server, password="", user=None, wait=0.0,
                session_limit_min=None, reset_interval_min=None, compression=None, tls=False):
        """server: 'host[:port]' text or ServerSpec. Returns the new session.
        tls applies to text only; an https:// address turns it on by itself."""
        if isinstance(server, ServerSpec):
            spec = server
        else:
            try:
                spec = ServerSpec.parse(server, password or "", user or "kiwiremote", tls=bool(tls))
            except (ValueError, TypeError) as e:
                raise ApiError("bad_request", "invalid server address: %s" % e)
        for name, v in (("session_limit_min", session_limit_min), ("reset_interval_min", reset_interval_min)):
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0):
                raise ApiError("bad_request", "%s must be a number >= 0" % name)
        self.radio.disconnect()
        if self.radio.running:
            raise ApiError("conflict", "previous connection is still stopping; retry shortly", 409)
        with self._lock:
            self._session = _Session(spec, session_limit_min, reset_interval_min)
        if compression is not None:
            self.radio._compression = bool(compression)
        self.radio.connect(spec)
        self._emit("session", self.session_info())
        return self._session

    @command
    def disconnect(self, reason="requested"):
        """Stops the recording too: a disconnected recording would only collect gaps."""
        try:
            rec = self.stop_recording(reason="disconnect")
        except Exception as e:
            log.warning("stopping recording during disconnect failed: %s", e)
            rec = None
        with self._lock:
            s = self._session
            if s is not None and s.ended is None:
                s.ended = reason
        self.radio.disconnect()
        self._emit("session", self.session_info())
        st = self.status()
        st["recording_stopped"] = rec
        return st

    # ------------------------------------------------------------------ tuning
    @command
    def tune(self, freq_hz=None, mode=None, passband=None, source="api"):
        try:
            if mode is not None or passband is not None:
                self.radio.tune.with_mode(mode or self.radio.tune.mode, passband)
            if freq_hz is not None:
                hz = int(round(float(freq_hz)))
                lo, hi = self.radio.freq_limits
                if not lo <= hz <= hi:
                    raise ValueError("frequency outside receiver range")
            if mode is not None or passband is not None:
                self.radio.set_mode(mode or self.radio.tune.mode, passband, source=source)
            if freq_hz is not None:
                self.radio.set_frequency(freq_hz, source=source)
        except (ValueError, TypeError, OverflowError) as e:
            raise ApiError("bad_request", str(e))
        return self.tune_info()

    def tune_info(self):
        st = self.radio.tune
        return {"freq_hz": st.freq_hz, "mode": st.mode, "passband": st.passband}

    @command
    def set_noise_blanker(self, enabled, gate_us, threshold):
        if (type(gate_us) is not int or not 100 <= gate_us <= 5000
                or type(threshold) is not int or not 0 <= threshold <= 100):
            raise ValueError("noise blanker gate must be 100–5000 µs and threshold 0–100%")
        self.radio.set_noise_blanker(enabled, gate_us, threshold)

    @command
    def set_audio_filter(self, enabled, center_hz, width_hz, *, notch=False):
        if (type(center_hz) is not int or center_hz <= 0
                or type(width_hz) is not int or width_hz <= 0):
            raise ValueError("audio filter frequency and width must be positive integers")
        self.radio.set_audio_filter(enabled, center_hz, width_hz, notch=notch)

    @command
    def set_noise_filters(self, denoise, auto_notch):
        self.radio.set_noise_filters(denoise, auto_notch)

    def _start_data_impl(self, mode, sweetspot_hz=1500, *, squelch=True, threshold=20,
                         source=None, log_path=None):
        from .digital import DataDecoderSink, api_data_mode, validate_data_mode
        from .sinks import _reserve_file
        center = validate_data_mode(mode, sweetspot_hz)
        if type(threshold) is not int or not 0 <= threshold <= 100:
            raise ValueError("squelch threshold must be between 0 and 100")
        if source is not None:
            from .audiofile import local_audio_path
            source = local_audio_path(source)
        self._stop_data_impl()
        self._flamp.submit("reset")
        opened_path = None
        opened_file = None
        if log_path is not None:
            import io
            os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
            opened_path, raw_file, _ = _reserve_file(log_path)
            opened_file = io.TextIOWrapper(raw_file, encoding="utf-8")
        self._data_session += 1
        with self._data_lock:
            self._data_log_file = opened_file
            self._data_log_path = opened_path
            self._data_info.update({
                "active": True, "state": "waiting",
                "mode": api_data_mode(mode), "sweetspot_hz": center,
                "squelch": bool(squelch), "threshold": threshold,
                "quality": 0, "log_path": opened_path,
            })
        try:
            sink = DataDecoderSink(mode, center, self._on_data_event, self._data_session,
                                   squelch=squelch, threshold=threshold, source=source)
            try:
                if source is None and not self.radio.set_data_decoder(sink):
                    raise RuntimeError("Could not start digital decoder")
            except Exception:
                sink.close()
                raise
        except Exception:
            with self._data_lock:
                self._close_data_log_locked()
                self._data_info.update({"active": False, "state": "stopped", "log_path": None})
            raise
        self._data_decoder = sink

    def _stop_data_impl(self):
        was_active = self._data_decoder is not None
        self.radio.set_data_decoder(None)
        sink, self._data_decoder = self._data_decoder, None
        if sink is not None and sink.source is not None:
            sink.close()
        with self._data_lock:
            self._close_data_log_locked()
            self._data_info["active"] = False
            self._data_info["state"] = "stopped"
            self._data_info["quality"] = 0
            self._data_info["log_path"] = None
        return was_active

    @command
    def start_data(self, mode, sweetspot_hz=1500, *, squelch=True, threshold=20, source=None, log_path=None):
        self._start_data_impl(mode, sweetspot_hz, squelch=squelch, threshold=threshold,
                              source=source, log_path=log_path)

    @command
    def stop_data(self):
        return self._stop_data_impl()

    @command
    def set_data_squelch(self, enabled, threshold):
        if type(threshold) is not int or not 0 <= threshold <= 100:
            raise ValueError("squelch threshold must be between 0 and 100")
        with self._data_lock:
            self._data_info["squelch"] = bool(enabled)
            self._data_info["threshold"] = threshold
        if self._data_decoder is not None:
            self._data_decoder.set_squelch(enabled, threshold)
        self._emit("data_squelch", {"squelch": bool(enabled), "threshold": threshold})

    def data_info(self):
        with self._data_lock:
            return dict(self._data_info)

    def data_text_since(self, since=0):
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise ApiError("bad_request", "since must be a non-negative integer")
        with self._data_lock:
            truncated = since < self._data_text_base
            start = 0 if truncated else min(since - self._data_text_base, len(self._data_text_buf))
            return {
                "seq": self._data_text_seq,
                "text": self._data_text_buf[start:],
                "truncated": truncated,
            }

    @command
    def api_start_data(self, mode, sweetspot_hz=1500, *, squelch=True, threshold=20,
                       log_path=None, log_dir=None, log_name=None):
        from .digital import normalize_api_data_mode
        try:
            _, ui_mode = normalize_api_data_mode(mode)
        except ValueError as e:
            raise ApiError("bad_request", str(e)) from e
        resolved_log = None
        if log_path is not None or log_dir is not None or log_name is not None:
            resolved_log = self.recording_path_for(
                path=log_path, directory=log_dir, name=log_name, ext=".txt", formats=(".txt",))
        try:
            self._start_data_impl(ui_mode, sweetspot_hz, squelch=bool(squelch),
                                  threshold=threshold, log_path=resolved_log)
        except ValueError as e:
            raise ApiError("bad_request", str(e)) from e
        except (OSError, RuntimeError) as e:
            raise ApiError("io_error", str(e), 500) from e
        return self.data_info()

    @command
    def api_stop_data(self):
        was_active = self._stop_data_impl()
        return was_active, self.data_info()

    @command
    def api_set_data_squelch(self, squelch=None, threshold=None):
        with self._data_lock:
            cur_sq = self._data_info["squelch"]
            cur_th = self._data_info["threshold"]
        sq = cur_sq if squelch is None else bool(squelch)
        th = cur_th if threshold is None else threshold
        if type(th) is not int or not 0 <= th <= 100:
            raise ApiError("bad_request", "threshold must be an integer between 0 and 100")
        with self._data_lock:
            self._data_info["squelch"] = sq
            self._data_info["threshold"] = th
        if self._data_decoder is not None:
            self._data_decoder.set_squelch(sq, th)
        self._emit("data_squelch", {"squelch": sq, "threshold": th})
        return self.data_info()

    def flamp_info(self):
        return self._flamp.state()

    @command
    def api_configure_flamp(self, directory=None, auto_save=None):
        cur = self._flamp.state()
        target_dir = cur["directory"] if directory is None else directory
        if target_dir is None or not str(target_dir).strip():
            raise ApiError("bad_request", "dir is required when no FLAMP receive folder is configured")
        folder = os.path.abspath(os.path.expanduser(str(target_dir)))
        target_auto = cur["auto_save"] if auto_save is None else bool(auto_save)
        try:
            self._flamp.submit("configure", (folder, target_auto))
        except RuntimeError as e:
            raise ApiError("internal_error", str(e), 500) from e
        self._emit("flamp_config", {"directory": folder, "auto_save": target_auto})
        return {"directory": folder, "auto_save": target_auto, "transfers": cur["transfers"]}

    @command
    def api_clear_flamp(self, identifier=None):
        if identifier is not None:
            identifier = str(identifier).strip().upper()
            if not re.fullmatch(r"[0-9A-F]{4}", identifier):
                raise ApiError("bad_request", "id must be a 4-character hex FLAMP transfer ID")
        try:
            self._flamp.submit("clear", identifier)
        except RuntimeError as e:
            raise ApiError("internal_error", str(e), 500) from e
        return self.flamp_info()

    def dsp_info(self):
        from .dsp import HAVE_SCIPY
        (bp_en, bp_c, bp_w), (n_en, n_c, n_w) = self.radio.audio_filters
        denoise, auto_notch = self.radio.noise_filters
        nb_en, nb_gate, nb_thresh = self.radio.noise_blanker
        return {
            "bandpass_enabled": bool(bp_en),
            "bandpass_center": float(bp_c),
            "bandpass_width": float(bp_w),
            "notch_enabled": bool(n_en),
            "notch_center": float(n_c),
            "notch_width": float(n_w),
            "nr": bool(denoise),
            "auto_notch": bool(auto_notch),
            "nb": bool(nb_en),
            "nb_gate_us": int(nb_gate),
            "nb_threshold": int(nb_thresh),
            "scipy_available": bool(HAVE_SCIPY),
        }

    @command
    def api_set_dsp(self, settings):
        from .dsp import HAVE_SCIPY
        allowed = (
            "bandpass_enabled", "bandpass_center", "bandpass_width",
            "notch_enabled", "notch_center", "notch_width",
            "nr", "auto_notch", "nb", "nb_gate_us", "nb_threshold",
        )
        if "manual_notch" in settings:
            raise ApiError("bad_request", "manual_notch is not supported on KiwiSDR; use notch_enabled or auto_notch")
        if not any(k in settings for k in allowed):
            raise ApiError("bad_request", "give at least one DSP setting (%s)" % ", ".join(allowed))

        (bp_en, bp_c, bp_w), (n_en, n_c, n_w) = self.radio.audio_filters
        denoise, auto_notch = self.radio.noise_filters
        nb_en, nb_gate, nb_thresh = self.radio.noise_blanker

        new_bp_en = settings.get("bandpass_enabled", bp_en)
        new_bp_c = int(round(settings["bandpass_center"])) if "bandpass_center" in settings else bp_c
        new_bp_w = int(round(settings["bandpass_width"])) if "bandpass_width" in settings else bp_w
        new_n_en = settings.get("notch_enabled", n_en)
        new_n_c = int(round(settings["notch_center"])) if "notch_center" in settings else n_c
        new_n_w = int(round(settings["notch_width"])) if "notch_width" in settings else n_w
        new_nr = settings.get("nr", denoise)
        new_an = settings.get("auto_notch", auto_notch)
        new_nb_en = settings.get("nb", nb_en)
        new_nb_gate = int(round(settings["nb_gate_us"])) if "nb_gate_us" in settings else nb_gate
        new_nb_thresh = int(round(settings["nb_threshold"])) if "nb_threshold" in settings else nb_thresh

        if (new_bp_en or new_n_en) and not HAVE_SCIPY:
            raise ApiError("bad_request", "SciPy is required to enable audio bandpass or notch filters")
        if new_bp_c <= 0 or new_bp_w <= 0:
            raise ApiError("bad_request", "bandpass_center and bandpass_width must be positive")
        if new_n_c <= 0 or new_n_w <= 0:
            raise ApiError("bad_request", "notch_center and notch_width must be positive")
        if not 100 <= new_nb_gate <= 5000 or not 0 <= new_nb_thresh <= 100:
            raise ApiError("bad_request", "nb_gate_us must be 100-5000 and nb_threshold 0-100")

        self.radio.set_audio_filter(new_bp_en, new_bp_c, new_bp_w, notch=False)
        self.radio.set_audio_filter(new_n_en, new_n_c, new_n_w, notch=True)
        self.radio.set_noise_filters(new_nr, new_an)
        self.radio.set_noise_blanker(new_nb_en, new_nb_gate, new_nb_thresh)
        info = self.dsp_info()
        self._emit("dsp", info)
        return info

    def audio_info(self):
        return {
            "output": any(name in self.radio._sinks for name in ("card", "card2")),
            "muted": bool(self.radio.audio_muted),
        }

    @command
    def api_set_audio(self, mute=None):
        if mute is None:
            raise ApiError("bad_request", "give mute (true or false)")
        if not isinstance(mute, bool):
            raise ApiError("bad_request", "mute must be a boolean")
        self.radio.set_audio_mute(mute)
        info = self.audio_info()
        self._emit("audio", info)
        return info

    def capture_audio_clip(self, seconds=10.0, *, source="recent", raw=False, rate=48000):
        """Return a mono 16-bit WAV clip from the rolling ring or live stream."""
        import io
        import queue
        import wave
        import numpy as np
        from .resample import StreamResampler

        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
            raise ApiError("bad_request", "seconds must be a finite number")
        seconds = float(seconds)
        if not 0.5 <= seconds <= 60.0:
            raise ApiError("bad_request", "seconds must be between 0.5 and 60")
        if source not in ("recent", "live"):
            raise ApiError("bad_request", "source must be 'recent' or 'live'")
        if rate not in (8000, 16000, 24000, 48000):
            raise ApiError("bad_request", "rate must be one of 8000, 16000, 24000, 48000")

        if source == "recent":
            segments = self.radio.recent_audio(seconds, raw=bool(raw))
        else:
            try:
                q = self.radio.subscribe_audio(raw=bool(raw))
            except RuntimeError as e:
                raise ApiError("conflict", str(e), 409) from e
            segments = []
            got_s = 0.0
            deadline = time.monotonic() + seconds + 2.0
            try:
                while got_s < seconds and time.monotonic() < deadline:
                    wait = min(0.2, max(0.01, deadline - time.monotonic()))
                    try:
                        item = q.get(timeout=wait)
                    except queue.Empty:
                        continue
                    if item is None:
                        break
                    in_rate, chunk = item
                    if chunk:
                        segments.append((in_rate, chunk))
                        got_s += (len(chunk) // 2) / float(in_rate)
            finally:
                self.radio.unsubscribe_audio(q)

        out_parts = []
        resampler = None
        cur_rate = None
        for in_rate, chunk in segments:
            if not chunk:
                continue
            if abs(float(in_rate) - float(rate)) < 1e-3:
                out_parts.append(chunk)
            else:
                if resampler is None or cur_rate != in_rate:
                    resampler = StreamResampler(in_rate, rate)
                    cur_rate = in_rate
                samples = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
                resampled = resampler.process(samples)
                out_parts.append(np.clip(np.rint(resampled * 32767.0), -32768, 32767).astype("<i2").tobytes())

        pcm = b"".join(out_parts)
        max_bytes = int(round(seconds * rate)) * 2
        if len(pcm) > max_bytes:
            pcm = pcm[:max_bytes] if source == "live" else pcm[-max_bytes:]

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm)
        return buf.getvalue()

    @command
    def configure_flamp(self, directory, auto_save=True):
        folder = os.path.abspath(os.path.expanduser(str(directory)))
        if not str(directory).strip():
            raise ValueError("Choose a FLAMP receive folder")
        self._flamp.submit("configure", (folder, bool(auto_save)))

    @command
    def save_flamp(self, identifier):
        self._flamp.submit("save", identifier)

    @command
    def clear_flamp(self, identifier=None):
        self._flamp.submit("clear", identifier)

    # ------------------------------------------------------------------ recording
    def recording_path_for(self, path=None, directory=None, name=None, formats=(".wav",), ext=".wav"):
        if path:
            path = os.path.expanduser(path)
            root, fext = os.path.splitext(path)
            if fext.lower() not in formats:
                if fext:
                    raise ApiError("bad_request", "only %s recordings are supported" % "/".join(formats))
                path = root + formats[0]
        else:
            directory = os.path.expanduser(directory or self.record_dir)
            st = self.radio.tune
            now = time.gmtime()
            spec = self._session.spec if self._session else None
            fields = {
                "date": time.strftime("%Y%m%d", now),
                "time": time.strftime("%H%M%SZ", now),
                "freq_khz": "%.3f" % (st.freq_hz / 1000.0),
                "mode": st.mode,
                "server": spec.host if spec else "none",
            }
            template = name or "kiwi_{date}T{time}_{freq_khz}kHz_{mode}"
            try:
                parts = list(string.Formatter().parse(template))
                if len(template) > 200 or any(
                    field is not None and (field not in fields or spec or conversion)
                    for _, field, spec, conversion in parts
                ):
                    raise ValueError("use simple recording fields without format specifications")
                base = template.format(**fields)
            except (KeyError, IndexError, ValueError) as e:
                raise ApiError("bad_request", "bad name template (fields: %s): %s"
                               % (", ".join(sorted(fields)), e))
            base = _safe(os.path.splitext(base)[0] if base.lower().endswith(ext) else base)
            path = os.path.join(directory, base + ext)
        root, fext = os.path.splitext(path)
        n = 1
        while os.path.exists(path):            # never overwrite an earlier recording
            path = "%s_%d%s" % (root, n, fext)
            n += 1
        return path

    @command
    def start_recording(self, path=None, directory=None, name=None, max_seconds=None,
                        formats=(".wav",)):
        """The API allows WAV only; the GUI passes formats to also allow .m4a/.mp4."""
        if max_seconds is not None and (isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float)) or not math.isfinite(max_seconds) or max_seconds <= 0):
            raise ApiError("bad_request", "max_seconds must be a number > 0")
        if self.radio.recording_path() is not None:
            raise ApiError("conflict", "already recording to %s" % self.radio.recording_path(), 409)
        path = self.recording_path_for(path, directory, name, formats)
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            if not self.radio.start_recording(path):
                raise RuntimeError("recording output could not be opened")
        except (OSError, RuntimeError, ValueError) as e:
            raise ApiError("io_error", "cannot record to %s: %s" % (path, e), 500)
        with self._lock:
            self._rec_max = float(max_seconds) if max_seconds else None
            self._rec_deadline = self._clock() + self._rec_max if self._rec_max else None
        return self.recording_info()

    @command
    def stop_recording(self, reason="requested"):
        with self._lock:
            self._rec_deadline = self._rec_max = None
        info = self.radio.stop_recording()
        if info is not None:
            info["reason"] = reason
            log.info("recording stopped (%s): %s, %.1f s", reason, info["path"], info["seconds"])
        return info

    def recording_info(self):
        path = self.radio.recording_path()
        if path is None:
            return {"active": False}
        d = {"active": True, "path": path,
             "seconds": round(self.radio.recording_seconds() or 0.0, 1),
             "gap_seconds": round(self.radio.gap_seconds, 1),
             "waiting_for_audio": not self.radio.connected}
        if self._rec_deadline is not None:
            d["max_seconds"] = self._rec_max
            d["remaining_s"] = max(0, round(self._rec_deadline - self._clock()))
        return d

    # ------------------------------------------------------------------ status
    def session_info(self):
        s = self._session
        if s is None:
            return None
        now = self._clock()
        d = {"server": s.spec.label(), "password": bool(s.spec.password), "tls": s.spec.tls,
             "local": s.local, "limit_s": s.limit_s, "reset_interval_s": s.reset_s,
             "resets": s.resets, "reconnects": self.radio.reconnects, "ended": s.ended}
        if s.started is not None:
            d["connected_for_s"] = round(now - s.started)
            if s.limit_s:
                d["remaining_s"] = max(0, round(s.started + s.limit_s - now))
        if s.reset_until is not None:
            d["reset_in_progress_s"] = max(0, round(s.reset_until - now))
        elif s.reset_s and s.connected_at is not None and self.radio.connected:
            d["next_reset_s"] = max(0, round(s.connected_at + s.reset_s - now))
        return d

    def status(self):
        r = self.radio
        audio = self.audio_info()
        return {
            "app_version": __version__,
            "state": r.state,
            "connected": r.connected,
            "server": r.server.label() if r.server else None,
            "last_error": r.last_error,
            "tune": self.tune_info(),
            "s_meter_dbm": None if r.rssi is None or not r.connected else round(r.rssi, 1),
            "s_meter": None if r.rssi is None or not r.connected else s_units(r.rssi),
            "session": self.session_info(),
            "recording": self.recording_info(),
            "audio_output": audio["output"],
            "audio": audio,
            "data": self.data_info(),
            "flamp": self.flamp_info(),
        }

    # ------------------------------------------------------------------ timers
    def _tick_loop(self):
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception:
                log.exception("service tick failed")

    @command
    def tick(self):
        """Enforce recording max length, session limit and periodic reset."""
        now = self._clock()
        action = None
        with self._lock:
            if self._rec_deadline is not None and now >= self._rec_deadline:
                action = ("rec_max",)
            s = self._session
            if action is None and s is not None and s.ended is None:
                if s.limit_s and s.started is not None and now - s.started >= s.limit_s:
                    s.ended = "session limit"
                    action = ("limit", s.limit_s)
                elif s.reset_until is not None:
                    if now >= s.reset_until:
                        s.reset_until = None
                        action = ("reconnect", s.spec)
                elif (s.reset_s and s.connected_at is not None and self.radio.connected
                        and now - s.connected_at >= s.reset_s):
                    s.reset_until = now + self.policy.reset_pause_s
                    s.connected_at = None
                    action = ("reset",)
        if action is None:
            return
        kind = action[0]
        if kind == "rec_max":
            info = self.stop_recording(reason="max_seconds")
            self._status("Recording reached its maximum length%s"
                         % (": %s" % os.path.basename(info["path"]) if info else ""))
        elif kind == "limit":
            info = self.stop_recording(reason="session limit")
            self.radio.disconnect()
            self._status("Session limit of %d min reached; disconnected%s"
                         % (round(action[1] / 60), " and recording closed" if info else ""), "error")
            self._emit("session", self.session_info())
        elif kind == "reset":
            self._status("Periodic session reset: reconnecting in %d s" % self.policy.reset_pause_s)
            self.radio.disconnect()
            self._emit("session", self.session_info())
        elif kind == "reconnect":
            try:
                self.radio.connect(action[1])
                with self._lock:
                    if self._session is not None:
                        self._session.resets += 1
            except Exception as e:
                log.warning("periodic reset reconnect failed; retrying in %d s: %s",
                            self.policy.reset_pause_s, e)
                with self._lock:
                    if self._session is not None:
                        self._session.reset_until = self._clock() + self.policy.reset_pause_s
            self._emit("session", self.session_info())

    def _status(self, text, level="info"):
        (log.warning if level == "error" else log.info)(text)
        self._emit("status", (text, level))

    # ------------------------------------------------------------------ lifecycle
    def shutdown(self):
        with self._shutdown_lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            if self._ticker is not None:
                self._ticker.join()
            try:
                self._commands.call(self._shutdown)
            finally:
                self._commands.close()

    def _shutdown(self):
        try:
            self.stop_data()
            self._flamp.close()
            self.stop_recording(reason="shutdown")
        finally:
            self.radio.shutdown()


def default_record_dir():
    return os.path.join(os.path.expanduser("~"), "Music", "KiwiSDR")
