# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Michael J. Kidd

"""Tests for the decoding, on a simulated SkyAlert"""
# pylint: disable=missing-function-docstring
import http.server
import threading
import unittest

import SkyAlert as sa

LIVE = "Data-2.8mEp 12.73 0.51 1011 139 25.93 451.00 1 87085.55\r\n "


class ParseTest(unittest.TestCase):
    """The reply line"""

    def test_live_reply(self):
        sample = sa.parse(LIVE)
        self.assertEqual(sample.version, "2.8mEp")
        self.assertEqual(sample.values, { 'ambient': 12.73, 'skyir': 0.51, 'dampness': 1011,
                                          'light': 139, 'hum': 25.93, 'wind': 451, 'power': 1,
                                          'pressure': 87085.55 })
        self.assertEqual(sample.rejected, {})

    def test_document_sample(self):
        sample = sa.parse("Data-2.4mE 13.67 -3.91 1010 147 38.30 485.00 1 101353.94")
        self.assertEqual(sample.values['skyir'], -3.91)

    def test_bad_fields_do_not_drop_the_others(self):
        sample = sa.parse("Data-2.8mEp nan -999 0 139 xx inf 1 87085.55")
        self.assertEqual(set(sample.rejected), { 'ambient', 'skyir', 'dampness', 'hum', 'wind' })
        self.assertEqual(sample.values, { 'light': 139, 'power': 1, 'pressure': 87085.55 })

    def test_not_a_reply(self):
        for text in ("", "<html>busy</html>", "Data-2.8mEp 12.73 0.51 1011"):
            with self.assertRaises(sa.SkyAlertException):
                sa.parse(text)


class ReadTest(unittest.TestCase):
    """Reading over HTTP"""

    def serve(self, replies):
        class Handler(http.server.BaseHTTPRequestHandler):
            """Replies like the unit: no Content-Length"""
            def do_GET(self): # pylint: disable=invalid-name
                """One reply"""
                body = replies.pop(0)
                if body is None:
                    return      # closes without an answer
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args): # pylint: disable=arguments-differ
                """Quiet"""
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={ 'poll_interval': 0.01 },
                         daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return sa.SkyAlert(f"127.0.0.1:{server.server_port}", timeout=2, retry_delay=0)

    def test_read(self):
        self.assertEqual(self.serve([LIVE]).read().version, "2.8mEp")

    def test_retries(self):
        self.assertEqual(self.serve([None, "Data-2.8", LIVE]).read().version, "2.8mEp")

    def test_gives_up(self):
        with self.assertRaises(sa.SkyAlertException):
            self.serve(["x"] * 3).read()

    def test_refused(self):
        with self.assertRaises(sa.SkyAlertException):
            sa.SkyAlert("127.0.0.1:1", retry_delay=0).read()


class WindTest(unittest.TestCase):
    """The vendor's wind formulas"""

    def test_solid_state(self):
        """By hand: zero 430.4 counts; 0.4131 V above it"""
        speed = sa.WindSensor().mph(515, 13, "2.8mEp")
        volts = (515 - (0.0568 * 169 - 5.4311 * 13 + 491.5)) * 0.0048828125
        base = (volts / 0.23) ** 2.7265
        self.assertAlmostEqual(speed, (-0.0063 * base ** 2 + 0.9515 * base) * 1.4)
        self.assertAlmostEqual(speed, 6.2, delta=0.3)

    def test_never_less_for_more_wind(self):
        """The vendor's parabola falls again for high readings"""
        speeds = [ sa.WindSensor().mph(raw, 13, "2.8mEp") for raw in range(300, 1024) ]
        self.assertEqual(speeds, sorted(speeds))
        self.assertEqual(speeds[-1], sa.WIND_MAX_MPH)
        self.assertEqual(speeds[0], 0)

    def test_auto_zero(self):
        wind = sa.WindSensor()
        before = wind.mph(480, 13, "2.8mEp")
        wind.learn(400, 13, "2.8mEp")
        self.assertAlmostEqual(wind.zero_adjust, sa.zero_wind_counts(13) - 400)
        self.assertEqual(wind.mph(400, 13, "2.8mEp"), 0)
        self.assertGreater(wind.mph(480, 13, "2.8mEp"), before)
        adjust = wind.zero_adjust
        wind.learn(450, 13, "2.8mEp")       # only ever lowers it
        wind.learn(20, 13, "2.8mEp")        # a fault, not a zero point
        self.assertEqual(wind.zero_adjust, adjust)
        fixed = sa.WindSensor(auto_zero=False)
        fixed.learn(400, 13, "2.8mEp")
        self.assertEqual(fixed.zero_adjust, 0)

    def test_calibration(self):
        self.assertAlmostEqual(sa.WindSensor(calibration=-50).mph(500, 13, "x"),
                               sa.WindSensor().mph(500, 13, "x") / 2)

    def test_mechanical(self):
        wind = sa.WindSensor()
        self.assertEqual(wind.kind_for("2.8gE"), sa.ANALOG)
        wind.learn(80, None, "2.8gE")       # 0.39 V, below the 0.4 V start
        self.assertEqual(wind.mph(80, None, "2.8gE"), 0)
        self.assertGreater(wind.mph(120, None, "2.8gE"), 0)
        wind.learn(10, None, "2.8gE")
        self.assertEqual(wind.kind_for("2.8gE"), sa.PULSE)
        self.assertEqual(wind.mph(10, None, "2.8gE"), 0)
        self.assertAlmostEqual(wind.mph(102.4, None, "2.8gE"), 0.5 * 32.4 / 5 * 2.2369)


class DerivedTest(unittest.TestCase):
    """Dew point, pressure and sky model"""

    def test_dew_point(self):
        self.assertAlmostEqual(sa.dew_point(20, 50), 9.3, delta=0.1)
        self.assertAlmostEqual(sa.dew_point(20, 100), 20)
        self.assertIsNone(sa.dew_point(20, 0))

    def test_sea_level_pressure(self):
        self.assertAlmostEqual(sa.sea_level_pressure(870.9, 0, 12), 870.9)
        self.assertAlmostEqual(sa.sea_level_pressure(870.9, 1222, 12.7), 1007, delta=2)

    def test_adjusted_sky(self):
        model = sa.SkyTemperatureModel
        self.assertAlmostEqual(model(100, 0, 0, 0, 0, 0, 0).adjusted_sky(-10, 20), -30)
        self.assertAlmostEqual(model(33, 0, 0, 0, 0, 0, 0).adjusted_sky(-10, 20), -16.6)
        # K6 / K7, near to and away from K2
        self.assertAlmostEqual(model(0, 50, 0, 0, 0, 10, 0).adjusted_sky(0, 5.5), -0.5)
        self.assertAlmostEqual(model(0, 50, 0, 0, 0, 10, 100).adjusted_sky(0, 15), -2)


if __name__ == "__main__":
    unittest.main()
