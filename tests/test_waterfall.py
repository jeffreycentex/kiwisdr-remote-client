# SPDX-License-Identifier: GPL-3.0-or-later
"""Waterfall (W/F): frame decoding, view maths and the stream against fake_kiwi.
Needs only numpy."""
import struct
import time
import unittest
from unittest.mock import patch

import numpy as np

from fake_kiwi import AdpcmEncoder, FakeKiwi
from kiwiremote import waterfall as W
from kiwiremote.state import ServerSpec


def wait_for(predicate, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class TestFrames(unittest.TestCase):
    def test_raw_frame(self):
        values = bytes(range(256)) * 4
        body = b" " + struct.pack("<III", 5_584_213, 10, 77) + values
        frame = W.parse_frame(body)
        self.assertEqual((frame.sequence, frame.zoom, frame.compressed), (77, 10, False))
        self.assertEqual(frame.values.tolist(), list(values))
        self.assertAlmostEqual(frame.start_khz(30_000), 5_584_213 * 30_000 / 2 ** 24)
        self.assertAlmostEqual(frame.span_khz(30_000), 29.296875)

    def test_compressed_frame_decodes_by_its_own_flag_and_drops_leading_padding(self):
        values = np.full(1024, 120)
        values[500:510] = 200
        padded = np.concatenate([np.full(10, 120), values]).tolist()
        payload = AdpcmEncoder().encode(padded)
        frame = W.parse_frame(b" " + struct.pack("<III", 0, 5 | W.COMPRESSED_FLAG, 1) + payload)
        self.assertTrue(frame.compressed)
        self.assertEqual(frame.zoom, 5)
        self.assertEqual(len(frame.values), 1024)
        self.assertLess(np.abs(frame.values[100:490].astype(int) - 120).max(), 4)
        self.assertGreater(frame.values[500:510].max(), 180)

    def test_short_frame_rejected(self):
        with self.assertRaises(ValueError):
            W.parse_frame(b" 123")


class TestViewMaths(unittest.TestCase):
    def test_commands_follow_server_version(self):
        self.assertEqual(W.view_command(10, 10_000, 30_000, False), "SET zoom=10 start=5584213.000000")
        # The server rounds the counter down: 3 708 463.79 -> 3 708 463.
        self.assertEqual(W.view_command(5, 7100, 30_000, False), "SET zoom=5 start=3708463.000000")
        self.assertEqual(W.view_command(5, 7100, 30_000, True), "SET zoom=5 cf=7100.000000")
        # The span stays inside 0..full span; zoom is clamped to 0..14.
        self.assertEqual(W.view_command(3, 300, 30_000, True), "SET zoom=3 cf=1875.000000")
        self.assertEqual(W.view_command(3, 300, 30_000, False), "SET zoom=3 start=0.000000")
        self.assertTrue(W.view_command(20, 7100, 30_000, True).startswith("SET zoom=14 "))
        self.assertTrue(W.supports_center_form(1, 329))
        self.assertFalse(W.supports_center_form(1, 328))
        self.assertFalse(W.supports_center_form(None, 900))

    def test_default_view_shows_the_band(self):
        view = W.default_view(7074)                 # 40 m: 300 kHz wide
        span = view.span(30_000)
        self.assertEqual(view.center_khz, 7150)
        self.assertGreaterEqual(span, 330)
        self.assertLess(span / 2, 330)
        view = W.default_view(10_000)               # WWV 10 is too narrow; 230 kHz view
        self.assertEqual(view.center_khz, 10_000)
        self.assertGreaterEqual(view.span(30_000), 230)
        self.assertEqual(W.default_view(50).center_khz, W.span_khz(view.zoom, 30_000) / 2)

    def test_zoom_keeps_anchor_and_pan_clamps(self):
        view = W.Viewport(6, 7150)
        zoomed = view.zoomed(1, 0.25, 30_000, 0, 14)
        old_low = 7150 - view.span(30_000) / 2
        new_low = zoomed.center_khz - zoomed.span(30_000) / 2
        self.assertAlmostEqual(old_low + 0.25 * view.span(30_000), new_low + 0.25 * zoomed.span(30_000))
        self.assertEqual(zoomed.zoom, 7)
        self.assertEqual(W.Viewport(11, 7150).zoomed(3, 0.5, 30_000, 0, 11).zoom, 11)
        far = view.panned(-1000, 30_000, 0, 14)
        self.assertAlmostEqual(far.center_khz, view.span(30_000) / 2)
        offset = W.Viewport(0, 0).clamped(30_000, 100_000, 14)
        self.assertEqual(offset.center_khz, 115_000)

    def test_axis_and_colours(self):
        axis = W.Axis(7000, 100)
        self.assertAlmostEqual(axis.tune_target(0.7412, 1.0), 7074)
        self.assertAlmostEqual(axis.tune_target(2.0, 0.5), 7100)
        table = W.color_table(-120, -60, -13)
        self.assertEqual(len(table), 256)
        self.assertEqual(table[0], W.PALETTE[0])           # far below the floor: black
        self.assertEqual(table[255], W.PALETTE[255])       # above the ceiling: white
        self.assertEqual(W.PALETTE[0], 0xFF000000)
        self.assertEqual(W.PALETTE[255], 0xFFFFFFFF)


class TestStream(unittest.TestCase):
    def setUp(self):
        self.kiwi = FakeKiwi()
        self.wf = W.WaterfallController()

    def tearDown(self):
        self.wf.shutdown()
        self.kiwi.stop()

    def test_setup_frames_view_changes_and_stop(self):
        server = ServerSpec("127.0.0.1", self.kiwi.port)
        self.wf.attach(server, timestamp=4242, tuned_khz=7074)
        self.assertTrue(wait_for(lambda: self.wf.frames >= 3), self.wf.status_text)
        self.assertEqual(self.kiwi.wf_paths, ["/4242/W/F"])
        self.assertEqual(self.kiwi.wf_commands[:7], [
            "SET auth t=kiwi p=", "SET zoom=6 cf=7150.000000", "SET maxdb=-10 mindb=-110",
            "SET wf_speed=%d" % W.DEFAULT_SPEED, "SET interp=13", "SET wf_comp=1", "SET keepalive"])
        for cmd in self.kiwi.wf_commands:
            self.assertFalse(cmd.startswith(("SET mod=", "SET AR OK", "SET compression", "SET agc")), cmd)
        info = self.wf.info
        self.assertEqual((info.max_zoom, info.cal_db, info.version), (11, -13, (1, 826)))
        self.assertEqual(self.wf.status, "streaming")
        lines, axis, table = self.wf.snapshot()
        peak = axis.khz_at((int(np.argmax(lines[0])) + 0.5) / lines.shape[1])
        self.assertAlmostEqual(peak, 7074, delta=1)

        self.wf.zoom(2)                       # around the tuned frequency
        self.assertTrue(wait_for(lambda: self.wf.axis is not None and self.wf.axis.span_khz < 120))
        # The tuned frequency keeps its place on screen: 7074 stays at the same fraction.
        self.assertIn("SET zoom=8 cf=7093.000000", self.kiwi.wf_commands)
        lines, axis, _ = self.wf.snapshot()       # compressed at zoom 8, decoded by the frame flag
        self.assertAlmostEqual(axis.khz_at((int(np.argmax(lines[0])) + 0.5) / lines.shape[1]), 7074, delta=0.5)
        self.assertLess(abs(int(np.median(lines[0])) - (255 - 13 - 110)), 4)

        self.wf.zoom(10)                          # clamped to the server's zoom_cap
        self.assertEqual(self.wf.viewport.zoom, 11)
        self.wf.set_speed(1)
        self.assertTrue(wait_for(lambda: "SET wf_speed=1" in self.kiwi.wf_commands))

        self.wf.detach(keep_view=False)
        self.assertTrue(wait_for(lambda: not self.wf.running))
        self.assertEqual(self.wf.status, "off")
        self.assertIsNone(self.wf.axis)

    def test_same_receiver_keeps_view_and_new_one_resets(self):
        server = ServerSpec("127.0.0.1", self.kiwi.port)
        self.wf.attach(server, tuned_khz=7074)
        self.assertTrue(wait_for(lambda: self.wf.frames >= 1))
        self.wf.zoom(1)
        moved = self.wf.viewport
        self.wf.detach(keep_view=True)                     # periodic reset
        self.wf.attach(server, tuned_khz=7074)
        self.assertEqual(self.wf.viewport, moved)
        self.wf.follow_tuning(14_074)                      # out of view: recentre at the user's zoom
        self.assertEqual(self.wf.viewport.center_khz, 14_074)
        self.assertEqual(self.wf.viewport.zoom, moved.zoom)
        self.wf.reset_view()
        self.assertEqual(self.wf.viewport.center_khz, W.default_view(14_074).center_khz)
        self.wf.detach(keep_view=True)
        self.wf.attach(ServerSpec("127.0.0.2", self.kiwi.port), tuned_khz=7074)
        self.assertEqual(self.wf.viewport, W.default_view(7074))

    def test_disabled_does_not_connect(self):
        self.wf.set_enabled(False)
        self.wf.attach(ServerSpec("127.0.0.1", self.kiwi.port), tuned_khz=7074)
        time.sleep(0.3)
        self.assertFalse(self.wf.running)
        self.assertEqual(self.kiwi.wf_paths, [])
        self.wf.set_enabled(True)
        self.assertTrue(wait_for(lambda: self.wf.frames >= 1))

    def test_hidden_or_off_pauses_without_closing(self):
        # Closing W/F would make a real Kiwi drop the audio sharing its timestamp.
        self.wf.attach(ServerSpec("127.0.0.1", self.kiwi.port), tuned_khz=7074)
        self.assertTrue(wait_for(lambda: self.wf.frames >= 1))
        for pause, resume in ((lambda: self.wf.set_visible(False), lambda: self.wf.set_visible(True)),
                              (lambda: self.wf.set_enabled(False), lambda: self.wf.set_enabled(True))):
            pause()
            self.assertTrue(wait_for(lambda: "SET wf_speed=0" in self.kiwi.wf_commands))
            self.assertTrue(self.wf.paused)
            time.sleep(0.3)
            frames = self.wf.frames
            time.sleep(0.3)
            self.assertEqual(self.wf.frames, frames)
            self.wf.set_speed(4)                     # remembered, not sent while paused
            speeds = lambda: [c for c in self.kiwi.wf_commands if c.startswith("SET wf_speed")]
            time.sleep(0.2)
            self.assertEqual(speeds()[-1], "SET wf_speed=0")
            resume()
            self.assertTrue(wait_for(lambda: speeds()[-1] == "SET wf_speed=4"))
            self.assertTrue(wait_for(lambda: self.wf.frames > frames))
            self.kiwi.wf_commands.clear()
        self.assertEqual(len(self.kiwi.wf_paths), 1)

    def test_retries_after_the_link_drops(self):
        with patch.object(W, "RETRY_DELAY_S", 0.2):
            self.wf.attach(ServerSpec("127.0.0.1", self.kiwi.port), tuned_khz=7074)
            self.assertTrue(wait_for(lambda: self.wf.frames >= 1))
            self.kiwi.drop_clients()
            self.assertTrue(wait_for(lambda: len(self.kiwi.wf_paths) >= 2))
            frames = self.wf.frames
            self.assertTrue(wait_for(lambda: self.wf.frames > frames))


class TestStreamServerVariants(unittest.TestCase):
    def test_old_server_gets_start_form(self):
        kiwi = FakeKiwi(version_min=300)
        wf = W.WaterfallController()
        try:
            wf.attach(ServerSpec("127.0.0.1", kiwi.port), tuned_khz=7074)
            self.assertTrue(wait_for(lambda: wf.frames >= 1))
            self.assertTrue(kiwi.wf_commands[1].startswith("SET zoom=6 start="), kiwi.wf_commands)
        finally:
            wf.shutdown()
            kiwi.stop()

    def test_bad_password_stops_without_retry(self):
        kiwi = FakeKiwi(password="secret")
        wf = W.WaterfallController()
        try:
            with patch.object(W, "RETRY_DELAY_S", 0.2):
                wf.attach(ServerSpec("127.0.0.1", kiwi.port, password="wrong"), tuned_khz=7074)
                self.assertTrue(wait_for(lambda: wf.status == "failed" and not wf.running))
                time.sleep(0.5)
            self.assertEqual(len(kiwi.wf_paths), 1)
            self.assertIn("password", wf.status_text.lower())
            self.assertFalse(any("secret" in c or "wrong" in c for c in [wf.status_text]))
        finally:
            wf.shutdown()
            kiwi.stop()

    def test_password_is_sent_on_the_waterfall_socket(self):
        kiwi = FakeKiwi(password="secret")
        wf = W.WaterfallController()
        try:
            wf.attach(ServerSpec("127.0.0.1", kiwi.port, password="secret"), tuned_khz=7074)
            self.assertTrue(wait_for(lambda: wf.frames >= 1), wf.status_text)
        finally:
            wf.shutdown()
            kiwi.stop()


if __name__ == "__main__":
    unittest.main()
