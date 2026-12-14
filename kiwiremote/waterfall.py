# SPDX-License-Identifier: GPL-3.0-or-later
"""Waterfall (W/F) stream and its view model. Qt-free.

Ported from the iOS app (KiwiKit WaterfallFrame/WaterfallSession and
KiwiRemoteCore Waterfall), whose protocol notes were checked against real
Kiwis: frames carry their own axis and compression flag, compressed frames
drop the first 10 ADPCM values, dBm = value - 255 + wf_cal, and the server
does not compress zoom 0.

Threading follows radio.py: one worker thread owns the W/F socket and applies
pending view/speed changes between messages. The GUI calls the controller's
methods (they only update state under a lock) and polls `generation` to
repaint. The waterfall is subordinate to audio: the GUI attaches it when the
SND stream connects and detaches it when that stream stops. A waterfall
failure never touches audio; it retries on its own while attached.
"""

import logging
import math
import select
import socket
import struct
import threading
import time
from dataclasses import dataclass, replace
from urllib.parse import urlparse

import numpy as np

from . import kiwi_import as K
from .radio import (ConnectionTerminatedException, KiwiTlsError, _SafeStreamMixin,
                    _check_redirect, _make_options)
from .state import ServerSpec, TuneState

log = logging.getLogger(__name__)

COUNTER_UNITS = float(1 << 24)     # start= / x_bin unit: full span / 2^24
PROTOCOL_MAX_ZOOM = 14
DEFAULT_FULL_SPAN_KHZ = 30_000.0
COMPRESSED_FLAG = 0x0001_0000      # bit 16 of the zoom word: payload is IMA ADPCM
COMPRESSED_PADDING = 10            # decoder settling values at the start of each frame
HISTORY_LINES = 200
KEEPALIVE_S = 1.0
RECEIVE_TIMEOUT_S = 10.0
RETRY_DELAY_S = 10.0
REDIRECT_DELAY_S = 1.0
MAX_REDIRECTS = 5
VIEW_INTERVAL_S = 0.25             # at most 4 zoom/centre commands per second
POLL_S = 0.05                      # worker wakes this often to send pending commands
AUTO_RANGE_DB = 55.0
DEFAULT_SPEED = 3
SPEEDS = {1: "1 Hz", 2: "Slow", 3: "Medium", 4: "Fast"}   # Kiwi web UI names


# ---------------------------------------------------------------------- bands
@dataclass(frozen=True)
class Band:
    name: str
    low_khz: float
    high_khz: float

    @property
    def center_khz(self):
        return (self.low_khz + self.high_khz) / 2

    @property
    def width_khz(self):
        return self.high_khz - self.low_khz

    def contains(self, khz):
        return self.low_khz <= khz <= self.high_khz


# HF amateur (ITU region 2 edges), shortwave broadcast, time-signal and a few
# utility bands, in displayed (dial) kHz. Same table as the iOS app.
BANDS = tuple(Band(*b) for b in (
    ("LW", 148.5, 283.5), ("MW", 530, 1700), ("160 m", 1800, 2000),
    ("120 m", 2300, 2495), ("WWV 2.5", 2495, 2505), ("90 m", 3200, 3400),
    ("80 m", 3500, 4000), ("75 m BC", 3900, 4000), ("WWV 5", 4995, 5005),
    ("60 m BC", 4750, 5060), ("60 m", 5330, 5410), ("49 m", 5900, 6200),
    ("40 m", 7000, 7300), ("41 m BC", 7200, 7450), ("31 m", 9400, 9900),
    ("WWV 10", 9995, 10005), ("30 m", 10100, 10150), ("25 m", 11600, 12100),
    ("22 m", 13570, 13870), ("20 m", 14000, 14350), ("WWV 15", 14995, 15005),
    ("19 m", 15100, 15800), ("16 m", 17480, 17900), ("17 m", 18068, 18168),
    ("15 m BC", 18900, 19020), ("WWV 20", 19995, 20005), ("15 m", 21000, 21450),
    ("13 m", 21450, 21850), ("12 m", 24890, 24990), ("WWV 25", 24995, 25005),
    ("11 m", 25670, 26100), ("CB", 26965, 27405), ("10 m", 28000, 29700),
))


def band_containing(khz, minimum_width_khz=50.0):
    """The narrowest band at least `minimum_width_khz` wide containing `khz`."""
    fits = [b for b in BANDS if b.contains(khz) and b.width_khz >= minimum_width_khz]
    return min(fits, key=lambda b: b.width_khz) if fits else None


# ---------------------------------------------------------------------- maths
def span_khz(zoom, full_span_khz):
    return full_span_khz / float(1 << max(0, min(int(zoom), 30)))


def zoom_fitting(width_khz, full_span_khz, max_zoom):
    """The largest zoom whose span is still at least `width_khz`."""
    zoom = 0
    while zoom < max_zoom and span_khz(zoom + 1, full_span_khz) >= width_khz:
        zoom += 1
    return zoom


def start_counter(center_khz, zoom, full_span_khz):
    """`start=` counter for a view centred on `center_khz` (baseband): the start
    clamped into 0..full span, in full_span/2^24 units, rounded down as the
    server does."""
    if not (math.isfinite(full_span_khz) and full_span_khz > 0):
        return 0
    span = span_khz(zoom, full_span_khz)
    center = center_khz if math.isfinite(center_khz) else full_span_khz / 2
    start = min(max(center - span / 2, 0.0), max(0.0, full_span_khz - span))
    return max(0, math.floor(start / full_span_khz * COUNTER_UNITS))


def clamped_center(center_khz, zoom, full_span_khz):
    span = span_khz(zoom, full_span_khz)
    start = min(max(center_khz - span / 2, 0.0), max(0.0, full_span_khz - span))
    return start + span / 2


def supports_center_form(major, minor):
    """Servers from v1.329 take `SET zoom= cf=`; older ones the `start=` form."""
    if major is None or minor is None:
        return False
    return major > 1 or (major == 1 and minor >= 329)


def view_command(zoom, center_khz, full_span_khz, center_form):
    """`SET zoom=<z> cf=<kHz>` or `SET zoom=<z> start=<counter>`; centre in
    baseband kHz, zoom clamped to 0..14."""
    z = max(0, min(int(zoom), PROTOCOL_MAX_ZOOM))
    if center_form:
        return "SET zoom=%d cf=%.6f" % (z, clamped_center(center_khz, z, full_span_khz))
    return "SET zoom=%d start=%.6f" % (z, start_counter(center_khz, z, full_span_khz))


def decode_compressed(payload):
    """IMA ADPCM, fresh decoder per frame, low nibble first; the first 10 values
    are decoder settling, the rest are clamped to 0..255."""
    samples = K.ImaAdpcmDecoder().decode(bytes(payload))
    if len(samples) <= COMPRESSED_PADDING:
        return np.zeros(0, np.uint8)
    return np.clip(np.asarray(samples[COMPRESSED_PADDING:], np.int32), 0, 255).astype(np.uint8)


@dataclass(frozen=True)
class Frame:
    sequence: int
    zoom: int
    compressed: bool
    x_bin: int                  # start in full_span / 2^24 units
    values: np.ndarray          # uint8 per bin, increasing frequency

    def start_khz(self, full_span_khz):
        return self.x_bin * full_span_khz / COUNTER_UNITS

    def span_khz(self, full_span_khz):
        return span_khz(self.zoom, full_span_khz)


def parse_frame(body):
    """`body` is a W/F message after its 3-byte tag: a skip byte, then x_bin,
    the zoom/flags word and the sequence (u32 little-endian), then the payload."""
    if len(body) < 13:
        raise ValueError("W/F frame too short (%d bytes)" % (len(body) + 3))
    x_bin, word, seq = struct.unpack_from("<III", bytes(body[1:13]))
    payload = bytes(body[13:])
    compressed = bool(word & COMPRESSED_FLAG)
    values = decode_compressed(payload) if compressed else np.frombuffer(payload, np.uint8).copy()
    return Frame(seq, word & 0xFFFF, compressed, x_bin, values)


# ---------------------------------------------------------------------- view
@dataclass(frozen=True)
class Axis:
    """The frequency axis of the frames shown, in displayed kHz."""
    start_khz: float
    span_khz: float

    @property
    def end_khz(self):
        return self.start_khz + self.span_khz

    def fraction(self, khz):
        return (khz - self.start_khz) / self.span_khz if self.span_khz > 0 else 0.0

    def khz_at(self, fraction):
        return self.start_khz + fraction * self.span_khz

    def tune_target(self, fraction, step_khz):
        """The frequency under `fraction` (0 = left edge), snapped to the step."""
        raw = self.khz_at(min(max(fraction, 0.0), 1.0))
        return round(raw / step_khz) * step_khz if step_khz > 0 else raw


@dataclass(frozen=True)
class Viewport:
    """What the waterfall shows: a zoom level and a centre in displayed kHz."""
    zoom: int
    center_khz: float

    def span(self, full_span_khz):
        return span_khz(self.zoom, full_span_khz)

    def clamped(self, full_span_khz, offset_khz, max_zoom):
        z = max(0, min(self.zoom, max_zoom))
        span = span_khz(z, full_span_khz)
        low, high = offset_khz + span / 2, offset_khz + full_span_khz - span / 2
        c = offset_khz + full_span_khz / 2 if high < low else min(max(self.center_khz, low), high)
        return Viewport(z, c)

    def zoomed(self, steps, anchor, full_span_khz, offset_khz, max_zoom):
        """`steps` zoom levels in (+) or out (-), keeping the frequency at
        `anchor` (0..1 across the view) in place."""
        z = max(0, min(self.zoom + steps, max_zoom))
        old, new = self.span(full_span_khz), span_khz(z, full_span_khz)
        a = min(max(anchor, 0.0), 1.0)
        anchor_khz = self.center_khz - old / 2 + a * old
        return Viewport(z, anchor_khz - (a - 0.5) * new).clamped(full_span_khz, offset_khz, max_zoom)

    def panned(self, fraction, full_span_khz, offset_khz, max_zoom):
        """Move by a fraction of the view width (positive = up in frequency)."""
        return replace(self, center_khz=self.center_khz + fraction * self.span(full_span_khz)
                       ).clamped(full_span_khz, offset_khz, max_zoom)


def default_view(khz, full_span_khz=DEFAULT_FULL_SPAN_KHZ, offset_khz=0.0, max_zoom=PROTOCOL_MAX_ZOOM):
    """The band around `khz`, zoomed out just far enough to show all of it;
    outside known bands a ~230 kHz view centred on `khz`."""
    band = band_containing(khz)
    if band is None:
        return Viewport(zoom_fitting(230, full_span_khz, max_zoom), khz).clamped(
            full_span_khz, offset_khz, max_zoom)
    return Viewport(zoom_fitting(band.width_khz * 1.1, full_span_khz, max_zoom),
                    band.center_khz).clamped(full_span_khz, offset_khz, max_zoom)


# ---------------------------------------------------------------------- colour
_STOPS = ((0.00, (0.00, 0.00, 0.00)), (0.20, (0.00, 0.00, 0.55)), (0.40, (0.00, 0.60, 0.90)),
          (0.60, (0.95, 0.90, 0.10)), (0.80, (0.95, 0.15, 0.05)), (1.00, (1.00, 1.00, 1.00)))


def _make_palette():
    out = []
    for i in range(256):
        t = i / 255
        for (t0, c0), (t1, c1) in zip(_STOPS, _STOPS[1:]):
            if t0 <= t <= t1:
                f = (t - t0) / (t1 - t0)
                r, g, b = (round((a + (b_ - a) * f) * 255) for a, b_ in zip(c0, c1))
                out.append(0xFF000000 | (r << 16) | (g << 8) | b)
                break
    return tuple(out)


PALETTE = _make_palette()   # 0xAARRGGBB, black -> blue -> cyan -> yellow -> red -> white


def color_table(floor_dbm, ceiling_dbm, cal_db):
    """Colour for every raw value 0..255 (dBm = value - 255 + cal)."""
    rng = ceiling_dbm - floor_dbm
    table = []
    for v in range(256):
        x = (v - 255 + cal_db - floor_dbm) / rng if rng > 0 else 0.0
        table.append(PALETTE[int(round(min(max(x, 0.0), 1.0) * 255))])
    return table


def auto_floor(values, cal_db):
    """A little under the median of a line: the noise floor."""
    return float(np.median(values)) - 255 + cal_db - 5 if len(values) else -120.0


# ---------------------------------------------------------------------- stream
@dataclass
class ServerInfo:
    full_span_khz: float = DEFAULT_FULL_SPAN_KHZ
    offset_khz: float = 0.0
    max_zoom: int = PROTOCOL_MAX_ZOOM
    cal_db: int = 0
    version: tuple = (None, None)


class _KiwiWaterfallStream(_SafeStreamMixin, K.KiwiSDRStream):
    """W/F stream: never sends SND commands, decodes frames by their own flag."""

    def __init__(self, options, owner, stop):
        super().__init__()
        self._options = options
        self._type = "W/F"
        self._owner = owner
        self._stop_event = stop
        self._start_time = None
        self._camp_wait_event = None
        self.zoom_limits = {}
        self.ready = False

    def _process_msg_param(self, name, value):
        if name == "mkr":           # waterfall markers; kiwiclient has no handler
            return
        if name in ("sample_rate", "audio_rate"):
            return                  # SND-only: never answered on W/F
        if name in ("zoom_max", "zoom_cap") and value is not None:
            try:
                self.zoom_limits[name] = int(value)
            except ValueError:
                pass
            else:
                if self.ready:
                    self._owner._limits_changed(self, self._stop_event)
            return
        super()._process_msg_param(name, value)

    def _process_message(self, tag, body):
        if tag == "W/F":
            try:
                frame = parse_frame(body)
            except ValueError as e:
                log.debug("skipping W/F frame: %s", e)
                return
            self._owner._on_frame(frame, self._stop_event)
            return
        if tag in ("SND", "EXT"):
            return
        super()._process_message(tag, body)

    # kiwiclient calls this on 'wf_setup': send the setup burst (keepalive follows).
    def _setup_rx_params(self):
        if self._stop_event.is_set():
            raise K.KiwiConnectionError("connection cancelled")
        for command in self._owner._setup_commands(self, self._stop_event):
            self._send_message(command)
        self.ready = True


class WaterfallController:
    """Runs the waterfall next to the audio stream and keeps its picture.

    Not thread-affine: the GUI calls the public methods, the worker thread the
    private callbacks; shared state is guarded by one lock."""

    def __init__(self, history_lines=HISTORY_LINES, clock=time.monotonic):
        self._lock = threading.RLock()
        self._clock = clock
        self._history_lines = history_lines
        self.enabled = True
        self.visible = True         # False while the panel is off screen: the stream pauses
        self.speed = DEFAULT_SPEED
        self.auto_levels = True
        self.floor_dbm = -120.0
        self.ceiling_dbm = -60.0
        self.info = ServerInfo()
        self.viewport = default_view(7074.0)
        self.axis = None
        self.status = "off"         # off / waiting / streaming / failed
        self.status_text = None
        self.generation = 0         # bumped for every new line or status change
        self.frames = 0
        self._history = None
        self._auto_floor = None
        self._tuned_khz = 7074.0
        self._user_moved = False
        self._server = None
        self._timestamp = None
        self._server_key = None
        self._thread = None
        self._stop = threading.Event()
        self._stream = None
        self._view_dirty = False
        self._speed_dirty = False
        self._sent_speed = None
        self._last_view_sent = 0.0

    # ------------------------------------------------------------------ audio lifecycle
    def attach(self, server, timestamp=None, tuned_khz=None):
        """Audio is streaming from `server`. Starts (or keeps) the waterfall.
        A different receiver starts from the band view; the same one (periodic
        reset, reconnect) keeps the user's view and picture."""
        key = (server.host.lower(), server.port, server.tls)
        with self._lock:
            if tuned_khz is not None:
                self._tuned_khz = tuned_khz
            if key != self._server_key:
                self._server_key = key
                self._user_moved = False
                self.info = ServerInfo()
                self.viewport = default_view(self._tuned_khz)
                self._clear_picture()
            self._server, self._timestamp = server, timestamp
        self._reconcile()

    def detach(self, keep_view=True):
        """Audio stopped. With keep_view=False (user disconnect, failure) the
        next connection, even to the same receiver, starts fresh."""
        with self._lock:
            self._server = None
            if not keep_view:
                self._server_key = None
                self._clear_picture()
        self._reconcile()

    def shutdown(self, timeout=2.0):
        with self._lock:
            self._server = None
            thread = self._thread
        self._reconcile()
        if thread is not None:
            thread.join(timeout)

    @property
    def running(self):
        """The W/F socket is open (it may be paused)."""
        t = self._thread
        return t is not None and t.is_alive()

    @property
    def active(self):
        """Lines are wanted: switched on and on screen."""
        return self.enabled and self.visible

    @property
    def paused(self):
        return self.running and not self.active

    def _wire_speed(self):
        return self.speed if self.active else 0        # 0: the Kiwi sends no lines

    # ------------------------------------------------------------------ settings
    def set_enabled(self, enabled):
        with self._lock:
            self.enabled = bool(enabled)
        self._reconcile()

    def set_visible(self, visible):
        """Pause the stream while nobody can see it (another tab, minimised).
        Unlike set_enabled this is not a user setting."""
        with self._lock:
            self.visible = bool(visible)
        self._reconcile()

    def set_speed(self, speed):
        with self._lock:
            speed = max(1, min(int(speed), 4))
            if speed != self.speed:
                self.speed = speed
                self._speed_dirty = self.active

    def set_levels(self, auto, floor_dbm=None, ceiling_dbm=None):
        with self._lock:
            self.auto_levels = bool(auto)
            if floor_dbm is not None and ceiling_dbm is not None and ceiling_dbm > floor_dbm:
                self.floor_dbm, self.ceiling_dbm = float(floor_dbm), float(ceiling_dbm)
            self.generation += 1

    def levels(self):
        """(floor, ceiling) in dBm currently used for colours."""
        with self._lock:
            if self.auto_levels and self._auto_floor is not None:
                return self._auto_floor, self._auto_floor + AUTO_RANGE_DB
            return self.floor_dbm, self.ceiling_dbm

    # ------------------------------------------------------------------ view
    def _limits(self):
        i = self.info
        return i.full_span_khz, i.offset_khz, i.max_zoom

    def _set_viewport(self, viewport, by_user):
        clamped = viewport.clamped(*self._limits())
        if by_user:
            self._user_moved = True
        if clamped != self.viewport:
            self.viewport = clamped
            self._view_dirty = True

    def follow_tuning(self, khz):
        """Keep the tuned frequency in view (outside the middle 90 %, recentre:
        on the band, or at the user's own zoom once they moved the view)."""
        with self._lock:
            self._tuned_khz = khz
            span = self.viewport.span(self.info.full_span_khz)
            low = self.viewport.center_khz - span / 2
            if low + span * 0.05 < khz < low + span * 0.95:
                return
            if self._user_moved:
                self._set_viewport(Viewport(self.viewport.zoom, khz), False)
            else:
                self._set_viewport(default_view(khz, *self._limits()), False)

    def zoom(self, steps, anchor_khz=None):
        """Zoom in (+) or out (-) around `anchor_khz`, else the tuned frequency
        when it is in view, else the centre."""
        with self._lock:
            span = self.viewport.span(self.info.full_span_khz)
            low = self.viewport.center_khz - span / 2
            khz = self._tuned_khz if anchor_khz is None else anchor_khz
            anchor = (khz - low) / span if span > 0 else 0.5
            if not 0.0 <= anchor <= 1.0:
                anchor = 0.5
            self._set_viewport(self.viewport.zoomed(steps, anchor, *self._limits()), True)

    def pan(self, fraction):
        with self._lock:
            self._set_viewport(self.viewport.panned(fraction, *self._limits()), True)

    def reset_view(self):
        """Back to the band around the tuned frequency."""
        with self._lock:
            self._user_moved = False
            self._set_viewport(default_view(self._tuned_khz, *self._limits()), False)

    @property
    def can_zoom_in(self):
        return self.viewport.zoom < self.info.max_zoom

    @property
    def can_zoom_out(self):
        return self.viewport.zoom > 0

    def snapshot(self):
        """(lines, axis, colour table) for painting; lines is a copy, newest first,
        or None while there is no picture."""
        with self._lock:
            floor, ceiling = self.levels()
            table = color_table(floor, ceiling, self.info.cal_db)
            lines = None if self._history is None else self._history.copy()
            return lines, self.axis, table

    # ------------------------------------------------------------------ worker control
    def _clear_picture(self):
        self._history = None
        self.axis = None
        self._auto_floor = None
        self.generation += 1

    def _set_status(self, status, text=None, stop=None):
        with self._lock:
            if stop is not None and stop.is_set():
                return
            if (status, text) != (self.status, self.status_text):
                self.status, self.status_text = status, text
                self.generation += 1

    # Closing the W/F socket makes the Kiwi close the audio socket that shares its
    # URL timestamp (seen on v1.902), so switching off or going off screen never
    # closes it: it pauses at wf_speed=0. Only detach (audio gone) closes it.
    def _reconcile(self):
        with self._lock:
            have_server = self._server is not None
            if have_server and self.active and not self.running:
                self._stop = threading.Event()
                self._view_dirty = self._speed_dirty = False
                self._thread = threading.Thread(
                    target=self._run, args=(self._server, self._timestamp, self._stop),
                    name="kiwi-waterfall", daemon=True)
                self._thread.start()
            elif have_server and self.running:
                if self._sent_speed != self._wire_speed():
                    self._speed_dirty = True
            elif not have_server:
                self._stop.set()
                stream = self._stream
                if stream is not None and stream._socket is not None:
                    try:
                        stream._socket.shutdown(socket.SHUT_RDWR)   # unblock the reader
                    except OSError:
                        pass
                self._thread = None
                self.status, self.status_text = ("off", None)
                self.generation += 1

    def _run(self, server, timestamp, stop):
        redirects = 0
        while not stop.is_set():
            delay = RETRY_DELAY_S
            stream = None
            try:
                self._set_status("waiting", "Starting waterfall…", stop)
                opts = _make_options(server, TuneState(), False)
                if timestamp is not None:
                    opts.ws_timestamp = timestamp     # pairs W/F with the SND socket
                stream = _KiwiWaterfallStream(opts, self, stop)
                with self._lock:
                    self._stream = stream
                stream.connect(server.host, server.port)
                if stop.is_set():
                    break
                stream.open()
                self._stream_loop(stream, stop)
            except K.KiwiRedirectError as e:
                redirects += 1
                u = urlparse(str(e))
                if redirects > MAX_REDIRECTS or not u.hostname:
                    self._set_status("failed", "Waterfall unavailable: too many redirects", stop)
                    break
                tls = u.scheme in ("https", "wss") if u.scheme else server.tls
                port = u.port or (server.port if tls == server.tls else 443 if tls else 8073)
                try:
                    _check_redirect(server.host, server.port, server.tls, u.hostname, port, tls,
                                    server.password)
                except KiwiTlsError as error:
                    self._set_status("failed", "Waterfall unavailable: %s" % error, stop)
                    break
                server = ServerSpec(u.hostname, port, server.password, server.user, tls)
                delay = REDIRECT_DELAY_S
            except (K.KiwiBadPasswordError, K.KiwiDownError) as e:
                self._set_status("failed", "Waterfall unavailable: %s" % e, stop)
                if not stop.is_set():
                    log.warning("waterfall stopped: %s", e)
                break
            except K.KiwiTooBusyError:
                self._set_status("failed", "No waterfall channel free; retrying", stop)
            except (K.KiwiServerTerminatedConnection, ConnectionTerminatedException,
                    K.KiwiConnectionError, OSError, ValueError) as e:
                if stop.is_set():
                    break
                self._set_status("failed", "Waterfall lost (%s); retrying in %d s"
                                 % (e or type(e).__name__, RETRY_DELAY_S), stop)
            except Exception as e:
                if stop.is_set():
                    break
                log.exception("waterfall worker error")
                self._set_status("failed", "Waterfall error: %s; retrying in %d s"
                                 % (e, RETRY_DELAY_S), stop)
            finally:
                with self._lock:
                    if self._stream is stream:
                        self._stream = None
                if stream is not None:
                    if stream.ready:
                        redirects = 0
                    try:
                        stream.close()
                    except Exception:
                        pass
            stop.wait(delay)

    def _stream_loop(self, stream, stop):
        sock = stream._socket
        last_rx = last_keepalive = self._clock()
        while not stop.is_set():
            now = self._clock()
            if stream.ready:
                if now - last_keepalive >= KEEPALIVE_S:
                    stream._set_keepalive()
                    last_keepalive = now
                for command in self._pending_commands(stream, now):
                    stream._send_message(command)
            if _readable(sock, POLL_S):
                stream.run()                       # one whole message
                last_rx = self._clock()
            elif not self.active:
                last_rx = self._clock()            # paused: no lines expected
            elif self._clock() - last_rx >= RECEIVE_TIMEOUT_S:
                raise K.KiwiConnectionError("no data for %d s" % RECEIVE_TIMEOUT_S)

    # ------------------------------------------------------------------ worker callbacks
    def _view_command_locked(self, stream):
        i = self.info
        center_form = supports_center_form(*i.version)
        return view_command(self.viewport.zoom, self.viewport.center_khz - i.offset_khz,
                            i.full_span_khz, center_form)

    def _update_info_locked(self, stream):
        cal = stream._options.wf_cal
        limits = [v for v in stream.zoom_limits.values()]
        self.info = ServerInfo(
            full_span_khz=float(stream.MAX_FREQ) if stream.MAX_FREQ > 0 else DEFAULT_FULL_SPAN_KHZ,
            offset_khz=float(stream._kiwi_foff or 0.0),
            max_zoom=max(0, min(min(limits) if limits else PROTOCOL_MAX_ZOOM, PROTOCOL_MAX_ZOOM)),
            cal_db=int(cal) if cal is not None else 0,
            version=(stream._version_major, stream._version_minor))
        self.viewport = self.viewport.clamped(*self._limits())

    def _setup_commands(self, stream, stop):
        with self._lock:
            if stop.is_set():
                return []
            self._update_info_locked(stream)
            self._view_dirty = self._speed_dirty = False
            self._last_view_sent = self._clock()
            return [self._view_command_locked(stream), "SET maxdb=-10 mindb=-110",
                    "SET wf_speed=%d" % self._note_speed(), "SET interp=13", "SET wf_comp=1"]

    def _note_speed(self):
        self._sent_speed = self._wire_speed()
        return self._sent_speed

    def _limits_changed(self, stream, stop):
        with self._lock:
            if stop.is_set():
                return
            before = self.viewport
            self._update_info_locked(stream)
            if self.viewport != before:
                self._view_dirty = True

    def _pending_commands(self, stream, now):
        with self._lock:
            out = []
            if self._view_dirty and now - self._last_view_sent >= VIEW_INTERVAL_S:
                self._view_dirty = False
                self._last_view_sent = now
                out.append(self._view_command_locked(stream))
            if self._speed_dirty:
                self._speed_dirty = False
                out.append("SET wf_speed=%d" % self._note_speed())
            return out

    def _on_frame(self, frame, stop):
        values = frame.values
        if not len(values):
            return
        with self._lock:
            if stop.is_set():
                return
            i = self.info
            axis = Axis(frame.start_khz(i.full_span_khz) + i.offset_khz, frame.span_khz(i.full_span_khz))
            h = self._history
            if h is None or h.shape[1] != len(values) or not _same_axis(axis, self.axis):
                # Old lines would sit at the wrong frequencies.
                h = self._history = np.zeros((self._history_lines, len(values)), np.uint8)
            else:
                h[1:] = h[:-1]
            h[0] = values
            self.axis = axis
            floor = auto_floor(values, i.cal_db)
            self._auto_floor = floor if self._auto_floor is None else self._auto_floor * 0.9 + floor * 0.1
            self.frames += 1
            self.status, self.status_text = "streaming", None
            self.generation += 1


def _same_axis(a, b):
    return b is not None and abs(a.start_khz - b.start_khz) < 1e-6 and abs(a.span_khz - b.span_khz) < 1e-6


def _readable(sock, timeout):
    if sock is None:
        return False
    pending = getattr(sock, "pending", None)      # TLS may hold decrypted bytes
    if pending is not None and pending():
        return True
    readable, _, _ = select.select([sock], [], [], timeout)
    return bool(readable)
