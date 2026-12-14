# SPDX-License-Identifier: GPL-3.0-or-later
"""Waterfall panel for the Listen tab (Qt). The stream and view model live in
waterfall.py; this module only draws and turns input into requests.

- Click: tune there (snapped to the tuning step).
- Wheel, or − / +: zoom out / in (the wheel keeps the frequency under the
  pointer in place; the buttons keep the tuned frequency in place).
- Drag sideways: pan. Band: back to the whole band around the tuned frequency.
- Keyboard: + / − zoom, Left / Right pan, Home band view.

The picture is drawn with the axis of the frames it came from, so the markers
and clicks line up even while a zoom or pan is still on its way to the Kiwi.
"""

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QMenu, QPushButton, QSizePolicy, QSpinBox, QToolButton,
                               QVBoxLayout, QWidget, QWidgetAction)

from .state import passband_edges
from .waterfall import SPEEDS

SCALE_HEIGHT = 18
REFRESH_MS = 66              # at most ~15 repaints per second
CLICK_SLOP_PX = 4


def khz_text(khz):
    return "%.3f MHz" % (khz / 1000) if khz >= 1000 else "%.1f kHz" % khz


def span_text(khz):
    if khz >= 1000:
        return "%.1f MHz" % (khz / 1000)
    return "%.0f kHz" % khz if khz >= 10 else "%.1f kHz" % khz


def _tick_step(span_khz, width_px, min_px=70):
    """A 1/2/5 step in kHz giving ticks at least `min_px` apart."""
    if span_khz <= 0 or width_px <= 0:
        return 0.0
    raw = span_khz * min_px / width_px
    base = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if base * m >= raw:
            return base * m
    return base * 10


class WaterfallCanvas(QWidget):
    tune_requested = Signal(float)          # kHz

    def __init__(self, controller, tune_state, step_khz, parent=None):
        """`tune_state()` -> the current TuneState; `step_khz()` -> tuning step."""
        super().__init__(parent)
        self.controller = controller
        self._tune_state = tune_state
        self._step_khz = step_khz
        self._generation = None
        self._image = None
        self._lines = None              # keeps the QImage's buffer alive
        self._axis = None
        self._press = None
        self._drag_dx = 0.0
        self._hover_x = None
        self._wheel = 0
        self.connected_hint = "Connect to see the waterfall"
        self.setMinimumHeight(72)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.CrossCursor)
        self.setAccessibleName("Waterfall")
        self.setAccessibleDescription("Click to tune, wheel or plus and minus to zoom, "
                                      "drag or arrow keys to pan, Home for the band view")
        self._timer = QTimer(self, interval=REFRESH_MS, timeout=self._poll)
        self._timer.start()

    def sizeHint(self):
        return QSize(640, 72)          # grows into free space; a taller hint would force scrolling

    # ------------------------------------------------------------------ data
    def _poll(self):
        if not self.isVisible():
            return
        gen = self.controller.generation
        if gen != self._generation:
            self._generation = gen
            lines, axis, table = self.controller.snapshot()
            if lines is None:
                self._image, self._lines = None, None
            else:
                self._lines = lines
                h, w = lines.shape
                image = QImage(lines.data, w, h, w, QImage.Format_Indexed8)
                image.setColorTable(table)
                self._image = image
            self._axis = axis
            self.update()
            self.setAccessibleDescription(
                "%s to %s" % (khz_text(axis.start_khz), khz_text(axis.end_khz)) if axis else "No data")

    def plot_rect(self):
        return QRectF(0, 0, self.width(), max(1, self.height() - SCALE_HEIGHT))

    def _fraction(self, x):
        w = self.width()
        return (x - self._drag_dx) / w if w > 0 else 0.5

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _event):
        p = QPainter(self)
        plot = self.plot_rect()
        p.fillRect(plot, Qt.black)
        if self._image is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(plot.translated(self._drag_dx, 0), self._image)
        axis = self._axis
        if axis is not None:
            self._paint_passband(p, plot, axis)
        self._paint_scale(p, plot, axis)
        text = self._status_text()
        if text:
            p.setPen(QColor(255, 255, 255, 210))
            p.drawText(plot, Qt.AlignCenter | Qt.TextWordWrap, text)
        if axis is not None and self._hover_x is not None and self._press is None:
            khz = axis.khz_at(self._fraction(self._hover_x))
            p.setPen(QColor(255, 255, 255, 220))
            p.drawText(plot.adjusted(6, 4, -6, -4), Qt.AlignTop | Qt.AlignRight, khz_text(khz))
        if self.hasFocus():
            p.setPen(QPen(self.palette().color(QPalette.Highlight), 2))
            p.drawRect(plot.adjusted(1, 1, -1, -1))
        p.end()

    def _status_text(self):
        c = self.controller
        if c.status_text:
            return c.status_text
        if self._image is None:
            return "Waiting for waterfall…" if c.status == "waiting" else self.connected_hint
        return None

    def _paint_passband(self, p, plot, axis):
        st = self._tune_state()
        tuned = st.freq_hz / 1000.0
        lo, hi = passband_edges(st.mode, st.passband)
        w = plot.width()
        x0 = axis.fraction(tuned + lo / 1000.0) * w + self._drag_dx
        x1 = axis.fraction(tuned + hi / 1000.0) * w + self._drag_dx
        xc = axis.fraction(tuned) * w + self._drag_dx
        if x1 < -2 or x0 > w + 2:
            return
        p.fillRect(QRectF(x0, plot.top(), max(x1 - x0, 2.0), plot.height()), QColor(255, 220, 0, 50))
        p.setPen(QPen(QColor(255, 220, 0, 230), 1.5))
        p.drawLine(QPointF(xc, plot.top()), QPointF(xc, plot.bottom()))

    def _paint_scale(self, p, plot, axis):
        pal = self.palette()
        strip = QRectF(0, plot.bottom(), self.width(), SCALE_HEIGHT)
        p.fillRect(strip, pal.color(QPalette.Window))
        if axis is None:
            return
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() - 2))
        p.setFont(font)
        w = plot.width()
        step = _tick_step(axis.span_khz, w)
        if step <= 0:
            return
        decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
        p.setPen(pal.color(QPalette.WindowText))
        khz = math.ceil(axis.start_khz / step) * step
        while khz <= axis.end_khz:
            x = axis.fraction(khz) * w + self._drag_dx
            p.drawLine(QPointF(x, strip.top()), QPointF(x, strip.top() + 4))
            label = "%.*f" % (decimals, khz)
            box = QRectF(x - 40, strip.top() + 3, 80, SCALE_HEIGHT - 3)
            if box.left() >= -20 and box.right() <= w + 20:
                p.drawText(box, Qt.AlignHCenter | Qt.AlignTop, label)
            khz += step

    # ------------------------------------------------------------------ input
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._press = ev.position()
            self._drag_dx = 0.0
            self.setFocus(Qt.MouseFocusReason)

    def mouseMoveEvent(self, ev):
        self._hover_x = ev.position().x()
        if self._press is not None:
            dx = ev.position().x() - self._press.x()
            if abs(dx) > CLICK_SLOP_PX:
                self._drag_dx = dx
        self.update()

    def mouseReleaseEvent(self, ev):
        if ev.button() != Qt.LeftButton or self._press is None:
            return
        dx = self._drag_dx
        self._press = None
        self._drag_dx = 0.0
        if dx and self.width() > 0:
            self.controller.pan(-dx / self.width())       # dragging right shows lower frequencies
        elif self._axis is not None and self.width() > 0:
            khz = self._axis.tune_target(ev.position().x() / self.width(), self._step_khz())
            self.tune_requested.emit(khz)
        self.update()

    def leaveEvent(self, _ev):
        self._hover_x = None
        self.update()

    def wheelEvent(self, ev):
        delta = ev.angleDelta().y()
        if not delta:
            ev.ignore()
            return
        self._wheel += delta
        steps = int(self._wheel / 120)
        if steps:
            self._wheel -= steps * 120
            anchor = self._axis.khz_at(ev.position().x() / self.width()) if self._axis else None
            self.controller.zoom(steps, anchor)
        ev.accept()

    def keyPressEvent(self, ev):
        key = ev.key()
        if key in (Qt.Key_Plus, Qt.Key_Equal):
            self.controller.zoom(1)
        elif key in (Qt.Key_Minus, Qt.Key_Underscore):
            self.controller.zoom(-1)
        elif key == Qt.Key_Left:
            self.controller.pan(-0.1)
        elif key == Qt.Key_Right:
            self.controller.pan(0.1)
        elif key == Qt.Key_Home:
            self.controller.reset_view()
        else:
            super().keyPressEvent(ev)


class WaterfallPanel(QGroupBox):
    """The waterfall box. Its header checkbox closes the W/F stream and folds
    the box to one line; the controls share that line to save height."""

    def __init__(self, controller, tune_state, step_khz, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setObjectName("waterfallBox")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 2, 4, 2)
        outer.setSpacing(4)

        row = QHBoxLayout()
        self.toggle = QCheckBox("Waterfall")
        self.toggle.setObjectName("waterfallToggle")
        self.toggle.setToolTip("Show the Kiwi's waterfall (a second stream next to the audio)")
        row.addWidget(self.toggle)
        self.controls = QWidget()
        row.addWidget(self.controls, 1)
        outer.addLayout(row)
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.span_label = QLabel("")
        self.span_label.setObjectName("subtleText")
        self.span_label.setMinimumWidth(90)
        row.addWidget(self.span_label)
        row.addStretch(1)
        self.zoom_out = self._small_button("−", "Zoom out (−)", lambda: controller.zoom(-1))
        self.zoom_in = self._small_button("+", "Zoom in (+)", lambda: controller.zoom(1))
        self.band_btn = self._small_button("Band", "Show the whole band around the tuned frequency (Home)",
                                           controller.reset_view)
        for b in (self.zoom_out, self.zoom_in, self.band_btn):
            row.addWidget(b)
        row.addSpacing(6)
        self.speed = QComboBox()
        self.speed.setAccessibleName("Waterfall speed")
        self.speed.setToolTip("Waterfall speed (lines per second)")
        for value, name in SPEEDS.items():
            self.speed.addItem(name, value)
        self.speed.currentIndexChanged.connect(lambda *_: controller.set_speed(self.speed.currentData()))
        row.addWidget(self.speed)
        row.addWidget(self._build_levels())

        self.canvas = WaterfallCanvas(controller, tune_state, step_khz)
        self.tune_requested = self.canvas.tune_requested
        outer.addWidget(self.canvas, 1)
        self.toggle.toggled.connect(self._shown_changed)
        self._ui_timer = QTimer(self, interval=250, timeout=self._refresh_controls)
        self._ui_timer.start()

    def _build_levels(self):
        """A "Levels" drop-down: automatic colour range, or a floor and ceiling."""
        self.levels_btn = QToolButton()
        self.levels_btn.setObjectName("levelsButton")
        self.levels_btn.setText("Levels")
        self.levels_btn.setToolTip("Colour range")
        self.levels_btn.setPopupMode(QToolButton.InstantPopup)
        self.levels_btn.setFocusPolicy(Qt.TabFocus)
        box = QWidget()
        form = QFormLayout(box)
        form.setContentsMargins(10, 8, 10, 8)
        self.auto_levels = QCheckBox("Automatic (from the noise floor)")
        self.floor = self._level_spin(-160, -20, "Floor: signals below are black")
        self.ceiling = self._level_spin(-140, 0, "Ceiling: signals above are white")
        form.addRow(self.auto_levels)
        form.addRow("Floor", self.floor)
        form.addRow("Ceiling", self.ceiling)
        self.auto_levels.toggled.connect(self._levels_changed)
        menu = QMenu(self.levels_btn)
        action = QWidgetAction(menu)
        action.setDefaultWidget(box)
        menu.addAction(action)
        self.levels_btn.setMenu(menu)
        return self.levels_btn

    def _small_button(self, text, tip, slot):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setAccessibleName(tip.split(" (")[0])
        b.clicked.connect(slot)
        b.setFocusPolicy(Qt.TabFocus)
        return b

    def _level_spin(self, lo, hi, tip):
        s = QSpinBox(minimum=lo, maximum=hi, singleStep=5, suffix=" dBm")
        s.setToolTip(tip)
        s.setAccessibleName(tip.split(":")[0])
        s.setKeyboardTracking(False)
        s.valueChanged.connect(self._levels_changed)
        return s

    def load(self, enabled, speed, auto, floor, ceiling):
        for w in (self.speed, self.auto_levels, self.floor, self.ceiling):
            w.blockSignals(True)
        self.speed.setCurrentIndex(max(0, self.speed.findData(speed)))
        self.auto_levels.setChecked(auto)
        self.floor.setValue(int(floor))
        self.ceiling.setValue(int(ceiling))
        for w in (self.speed, self.auto_levels, self.floor, self.ceiling):
            w.blockSignals(False)
        self.controller.set_speed(self.speed.currentData())
        self._levels_changed()
        self.toggle.setChecked(enabled)
        self._shown_changed(enabled)

    def isChecked(self):
        return self.toggle.isChecked()

    def setChecked(self, on):
        self.toggle.setChecked(on)

    def _levels_changed(self, *_):
        auto = self.auto_levels.isChecked()
        floor, ceiling = self.floor.value(), self.ceiling.value()
        if ceiling - floor < 10:                     # keep a usable range
            ceiling = floor + 10
            self.ceiling.blockSignals(True)
            self.ceiling.setValue(ceiling)
            self.ceiling.blockSignals(False)
        self.floor.setEnabled(not auto)
        self.ceiling.setEnabled(not auto)
        self.levels_btn.setText("Auto levels" if auto else "%d to %d dBm" % (floor, ceiling))
        self.controller.set_levels(auto, floor, ceiling)

    def _shown_changed(self, on):
        self.controls.setVisible(on)
        self.canvas.setVisible(on)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding if on else QSizePolicy.Maximum)
        self.controller.set_enabled(on)
        self.canvas._generation = None

    def _refresh_controls(self):
        c = self.controller
        axis = c.axis
        self.span_label.setText("%s · zoom %d" % (span_text(axis.span_khz), c.viewport.zoom)
                                if axis is not None else "")
        live = c.running
        self.zoom_in.setEnabled(live and c.can_zoom_in)
        self.zoom_out.setEnabled(live and c.can_zoom_out)
        self.band_btn.setEnabled(live)

    def set_theme(self, _theme):
        self.canvas.update()
