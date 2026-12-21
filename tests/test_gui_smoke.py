# SPDX-License-Identifier: GPL-3.0-or-later
"""Real Qt integration, skipped by the minimal headless CI environment."""
import importlib.util
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'PySide6 not installed')
class TestGui(unittest.TestCase):
    def test_tuning_recording_and_layout(self):
        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from kiwiremote import gui
        from fake_kiwi import FakeKiwi
        app = QApplication.instance() or QApplication([])
        dark = QPalette()
        dark.setColor(QPalette.Window, QColor("#101010"))
        app.setPalette(dark)
        with tempfile.TemporaryDirectory() as directory:
            settings = QSettings(os.path.join(directory, 'test.ini'), QSettings.IniFormat)
            settings.setValue('rig_enable', False)
            settings.setValue('rec_dir', directory)
            with (patch.object(gui, 'QSettings', return_value=settings),
                  patch.object(gui.QStandardPaths, 'writableLocation', return_value=directory),
                  patch.object(gui, 'list_output_devices', return_value=[])):
                window = gui.MainWindow()
            kiwi = FakeKiwi(password="test password%23")
            try:
                window.show()
                app.processEvents()
                self.assertEqual(window.state_badge.text(), 'IDLE')
                self.assertIn('#475569', window.state_badge.styleSheet())
                self.assertEqual([window.tabs.tabText(i) for i in range(window.tabs.count())],
                                 ["Listen", "Audio", "DSP", "Automation", "Data", "FLAMP", "Log"])
                with (patch.object(gui, "list_output_devices", return_value=[
                        ("speakers", "Speakers"), ("virtual", "BlackHole 2ch")]),
                      patch("kiwiremote.radio.SoundCardSink") as make_output):
                    window._refresh_devices(select="speakers", select2="virtual")
                    window.audio_enable.setChecked(True)
                    window.audio_enable2.setChecked(True)
                    app.processEvents()
                    self.assertEqual(make_output.call_args_list[0].args, ("speakers", 1.0))
                    self.assertEqual(make_output.call_args_list[1].args, ("virtual", 1.0))
                    self.assertTrue(window.audio_enable.isChecked())
                    self.assertTrue(window.audio_enable2.isChecked())
                    window.volume2.setValue(75)
                    window._volume_changed(output=2)
                    window._save_settings()
                    self.assertEqual(settings.value("audio_device2"), "virtual")
                    self.assertEqual(settings.value("volume2", type=int), 75)
                    window.audio_enable.setChecked(False)
                    app.processEvents()
                    self.assertTrue(window.audio_enable2.isChecked())
                    self.assertNotIn("card", window.radio._sinks)
                    self.assertIn("card2", window.radio._sinks)
                    window.audio_enable2.setChecked(False)
                    app.processEvents()
                self.assertEqual(window.data_mode.currentText(), "MFSK32")
                self.assertEqual(window.data_sweetspot.value(), 1500)
                self.assertTrue(window.data_squelch.isChecked())
                self.assertEqual(window.data_threshold.value(), 20)
                window.data_mode.setCurrentText("Auto (RSID)")
                self.assertFalse(window.data_sweetspot.isEnabled())
                window.data_mode.setCurrentText("MFSK32")
                window.data_source.setCurrentIndex(1)
                self.assertTrue(window.data_choose_file.isEnabled())
                window.data_source.setCurrentIndex(0)
                window._on_event("data_state", {"session": 1, "active": True, "message": "Decoding MFSK32"})
                window._on_event("data_text", {"session": 1, "text": "HELLO X\bKIWI"})
                self.assertEqual(window.data_text.toPlainText(), "HELLO KIWI")
                window._on_event("data_quality", {"session": 1, "value": 80})
                self.assertEqual(window.data_quality.value(), 80)
                self.assertEqual(window.data_gate.text(), "Open")
                window._on_event("data_text", {"session": 0, "text": "stale"})
                self.assertEqual(window.data_text.toPlainText(), "HELLO KIWI")
                window._on_event("data_state", {"session": 1, "active": False, "message": "Stopped"})
                from kiwiremote.flamp import Transfer
                transfer = Transfer("ABCD", filename="received.txt", size=(32, 2, 16),
                                    blocks={1: b"x" * 16}, received_bytes=16)
                window._on_event("flamp_transfers", [transfer.info()])
                self.assertEqual(window.flamp_table.item(0, 1).text(), "1 / 2")
                self.assertEqual(window.flamp_table.item(0, 2).text(), "2")
                self.assertFalse(window.flamp_save.isEnabled())
                transfer.blocks[2] = b"y" * 16
                transfer.payload = b"x" * 16 + b"y" * 16
                window._on_event("flamp_transfers", [transfer.info()])
                self.assertTrue(window.flamp_save.isEnabled())
                self.assertLessEqual(window.width(), 680)
                self.assertLessEqual(window.height(), 680)
                self.assertGreater(app.palette().color(QPalette.Window).lightness(), 230)
                window.tabs.setCurrentIndex(1)
                app.processEvents()
                viewport = window.tabs.widget(1).viewport()
                self.assertTrue(viewport.isAncestorOf(window.rec_btn))
                self.assertLess(window.rec_btn.mapTo(viewport, window.rec_btn.rect().bottomRight()).y(), viewport.height())
                window.tabs.setCurrentIndex(0)
                self.assertTrue(window.quick_tune_box.isHidden())
                presets = Path(directory) / "quicktune.txt"
                presets.write_text("# Presets\nInvalid, inf\nA long preset name, 7101.125\n"
                                   + "Other, 7074\n" * 21, encoding="utf-8")
                window._tick()
                self.assertEqual(sum(not b.isHidden() for b in window.quick_tune_buttons), 20)
                self.assertEqual(window.quick_tune_buttons[0].text(), "A long pre")
                window.mode_buttons["AMN"].click()
                window.quick_tune_buttons[0].click()
                app.processEvents()
                self.assertEqual(window.radio.tune.freq_hz, 7_101_125)
                self.assertEqual(window.radio.tune.mode, "AMN")
                window.tune_up_btn.click()
                self.assertEqual(window.radio.tune.freq_hz, 7_102_125)
                window.tune_down_btn.click()
                self.assertEqual(window.radio.tune.freq_hz, 7_101_125)
                exported_presets = Path(directory) / "exported_presets.txt"
                with patch.object(gui.QFileDialog, "getSaveFileName", return_value=(str(exported_presets), "")):
                    window.export_presets_action.trigger()
                self.assertIn("7101.125", exported_presets.read_text(encoding="utf-8"))
                presets.write_text("New, 7200, LSB\n", encoding="utf-8")
                window._tick()
                self.assertEqual(window.quick_tune_buttons[0].text(), "New")
                self.assertTrue(window.quick_tune_buttons[1].isHidden())
                window.quick_tune_buttons[0].click()
                app.processEvents()
                self.assertEqual(window.radio.tune.freq_hz, 7_200_000)
                self.assertEqual(window.radio.tune.mode, "LSB")
                with patch.object(gui.QFileDialog, "getOpenFileName", return_value=(str(exported_presets), "")):
                    window.import_presets_action.trigger()
                self.assertEqual(window.quick_tune_buttons[0].text(), "A long pre")
                presets.unlink()
                window._tick()
                self.assertTrue(window.quick_tune_box.isHidden())

                window.nb_gate.setValue(300)
                window.nb_threshold.setValue(40)
                window.nb_enabled.setChecked(True)
                self.assertEqual(window.radio.noise_blanker, (True, 300, 40))
                window.nb_enabled.setChecked(False)
                if gui.HAVE_SCIPY:
                    window.bandpass_center.setValue(1200)
                    window.bandpass_width.setValue(800)
                    window.bandpass_enabled.setChecked(True)
                    self.assertEqual(window.radio.audio_filters[0], (True, 1200, 800))
                    window.bandpass_enabled.setChecked(False)
                    window.notch_frequency.setValue(750)
                    window.notch_enabled.setChecked(True)
                    self.assertEqual(window.radio.audio_filters[1], (True, 750, 50))
                    window.notch_enabled.setChecked(False)
                window.auto_notch.setChecked(True)
                self.assertEqual(window.radio.noise_filters, (False, True))
                window.noise_reduction.setChecked(True)
                self.assertEqual(window.radio.noise_filters, (True, True))
                logging.getLogger("kiwiremote.test").warning("Test log export")
                exported = Path(directory) / "export.log"
                with patch.object(gui.QFileDialog, "getSaveFileName", return_value=(str(exported), "")):
                    window._export_log()
                self.assertIn("Test log export", exported.read_text(encoding="utf-8"))
                window.server_combo.setCurrentText('127.0.0.1:%d' % kiwi.port)
                window.password.setText("test password%23")
                window.connect_btn.click()
                deadline = time.monotonic() + 5
                while not window.radio.connected and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.01)
                self.assertTrue(window.radio.connected)
                self.assertIn("SET auth t=kiwi p=test%20password%2523 ipl=test%20password%2523", kiwi.commands)
                window.service.tune(freq_hz=7100000, mode='LSB')
                app.processEvents()
                self.assertEqual(window.freq.value(), 7100)
                self.assertTrue(window.mode_buttons['LSB'].isChecked())
                self.assertEqual(window.state_badge.text(), 'CONNECTED')
                self.assertIn('#1d4ed8', window.state_badge.styleSheet())
                window.service.start_recording(name='gui')
                app.processEvents()
                self.assertTrue(window.rec_btn.isChecked())
                self.assertFalse(window.rec_format.isEnabled())
                window.service.stop_recording()
                app.processEvents()
                self.assertFalse(window.rec_btn.isChecked())
                self.assertTrue(window.rec_format.isEnabled())
                window._focus_control(window.freq)
                self.assertEqual(window.tabs.currentIndex(), 0)
                if os.environ.get('KIWIREMOTE_GUI_PREVIEW'):
                    self.assertTrue(window.grab().save(os.environ['KIWIREMOTE_GUI_PREVIEW']))
            finally:
                window.close()
                kiwi.stop()
                app.processEvents()

    def test_theme_exit_and_waterfall(self):
        import time
        from PySide6.QtCore import QPoint, QSettings, Qt
        from PySide6.QtGui import QPalette
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        from kiwiremote import gui
        from fake_kiwi import FakeKiwi
        app = QApplication.instance() or QApplication([])

        def spin(until, timeout=8.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end and not until():
                app.processEvents()
                time.sleep(0.02)
            app.processEvents()
            return until()

        with tempfile.TemporaryDirectory() as directory:
            settings = QSettings(os.path.join(directory, 'test.ini'), QSettings.IniFormat)
            settings.setValue('rig_enable', False)
            settings.setValue('rec_dir', directory)
            settings.setValue('freq_hz', 7_074_000)
            with (patch.object(gui, 'QSettings', return_value=settings),
                  patch.object(gui.QStandardPaths, 'writableLocation', return_value=directory),
                  patch.object(gui, 'list_output_devices', return_value=[])):
                window = gui.MainWindow()
            kiwi = FakeKiwi()
            try:
                window.show()
                app.processEvents()
                # System by default; a named theme applies and is remembered.
                self.assertTrue(window.theme_actions["system"].isChecked())
                self.assertEqual(window.size().toTuple(), gui.DEFAULT_WINDOW_SIZE)
                listen = window.tabs.widget(0)
                self.assertFalse(listen.verticalScrollBar().isVisible())    # fits, waterfall included
                self.assertGreaterEqual(window.waterfall_view.canvas.height(), 120)
                window.theme_actions["nord"].trigger()
                self.assertEqual(settings.value("theme"), "nord")
                self.assertLess(app.palette().color(QPalette.Window).lightness(), 128)
                self.assertIn("#88c0d0", window.styleSheet())
                window.theme_actions["light"].trigger()
                self.assertGreater(app.palette().color(QPalette.Window).lightness(), 230)

                # The waterfall follows the audio connection and tunes on click.
                view = window.waterfall_view
                self.assertTrue(view.isChecked())
                self.assertFalse(window.waterfall.running)
                window.service.connect('127.0.0.1:%d' % kiwi.port, wait=5)
                self.assertTrue(spin(lambda: window.waterfall.frames >= 2), window.waterfall.status_text)
                self.assertEqual(kiwi.wf_paths, ["/%d/W/F" % window.radio.ws_timestamp])
                canvas = view.canvas
                self.assertTrue(spin(lambda: canvas._image is not None))
                axis = window.waterfall.axis
                x = canvas.width() // 4
                QTest.mouseClick(canvas, Qt.LeftButton, Qt.NoModifier, QPoint(x, 20))
                app.processEvents()
                self.assertEqual(window.radio.tune.freq_hz,
                                 round(axis.tune_target(x / canvas.width(), 1.0) * 1000))
                # Shift+click puts the signal on the Data sweetspot (USB: dial + sweetspot).
                window.data_sweetspot.setValue(1500)
                dial = window.radio.tune.freq_hz
                x2 = canvas.width() // 2
                signal = window.waterfall.axis.khz_at(x2 / canvas.width())
                QTest.mouseClick(canvas, Qt.LeftButton, Qt.ShiftModifier, QPoint(x2, 20))
                app.processEvents()
                self.assertEqual(window.radio.tune.mode, "USB")
                self.assertAlmostEqual(window.radio.tune.freq_hz + 1500, signal * 1000, delta=1)
                self.assertNotEqual(window.radio.tune.freq_hz, dial)
                zoom = window.waterfall.viewport.zoom
                view.zoom_in.click()
                self.assertEqual(window.waterfall.viewport.zoom, zoom + 1)
                view.auto_levels.setChecked(False)
                view.floor.setValue(-130)
                self.assertEqual(window.waterfall.levels(), (-130.0, -60.0))
                view.setChecked(False)
                self.assertTrue(spin(lambda: window.waterfall.paused))
                self.assertFalse(canvas.isVisible())
                view.setChecked(True)
                self.assertTrue(spin(lambda: not window.waterfall.paused))
                # Off screen: paused after the grace period, back when shown.
                from kiwiremote import waterfall_view
                window.tabs.setCurrentIndex(1)
                app.processEvents()
                self.assertFalse(window.waterfall.paused)   # still in the grace period
                view._hidden_timer.setInterval(50)
                view._hidden_timer.start()
                self.assertTrue(spin(lambda: window.waterfall.paused))
                window.tabs.setCurrentIndex(0)
                self.assertTrue(spin(lambda: not window.waterfall.paused))
                self.assertEqual(len(kiwi.wf_paths), 1)            # paused, never reopened
                # Shrinking keeps each group's strongest bin.
                lines = np.zeros((2, 1024), np.uint8)
                lines[:, 513] = 200
                reduced = waterfall_view.peak_columns(lines, 300)
                self.assertEqual(reduced.shape, (2, 300))
                self.assertEqual(int(reduced[0, 513 * 300 // 1024]), 200)
                self.assertEqual(int(reduced.max(axis=1).sum()), 400)
                self.assertIs(waterfall_view.peak_columns(lines, 2000), lines)
                window.service.disconnect()
                self.assertTrue(spin(lambda: not window.waterfall.running))
                self.assertIsNone(window.waterfall.axis)

                # Exit closes the window (saving settings on the way).
                window.exit_action.trigger()
                app.processEvents()
                self.assertFalse(window.isVisible())
                self.assertFalse(settings.value("waterfall_auto_levels", type=bool))
                self.assertEqual(settings.value("waterfall_floor_dbm", type=int), -130)
            finally:
                window.close()
                kiwi.stop()
                app.processEvents()
