# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Michael J. Kidd

"""Tests for the MQTT bridge and Home Assistant discovery"""
# pylint: disable=missing-function-docstring
import contextlib
import io
import json
import unittest
from unittest import mock

import SkyAlert as sa
from SkyAlert import bridge as sa_bridge, hass

LINE = "Data-2.8mEp {ambient} {sky} {damp} {light} 25.93 {wind} {power} 87085.55"


def reply(**kwargs):
    fields = { 'ambient': 12.73, 'sky': 0.51, 'damp': 1011, 'light': 139, 'wind': 451,
               'power': 1, **kwargs }
    return sa.parse(LINE.format(**fields))


class Recorder:
    """Collects what the bridge publishes"""
    def __init__(self):
        self.last = {}
        self.retain = {}
        self.available = []

    def __call__(self, key, payload, retain=None):
        self.last[key] = json.loads(json.dumps(payload, allow_nan=False))
        self.retain[key] = retain

    def set_available(self, available):
        """Record the availability"""
        self.available.append(available)


class BridgeTest(unittest.TestCase):
    """Bridge on a fake device"""

    def setUp(self):
        for patch in (mock.patch.object(sa_bridge.time, "sleep"),
                      contextlib.redirect_stdout(io.StringIO())):
            patch.__enter__() # pylint: disable=unnecessary-dunder-call
            self.addCleanup(patch.__exit__, None, None, None)

    def cycle(self, *replies, **settings):
        rec = Recorder()
        device = mock.Mock()
        device.read.side_effect = replies
        bridge = sa_bridge.Bridge(device, rec, sa_bridge.Settings(samples=len(replies), **settings))
        bridge.cycle()
        return rec, bridge

    def test_readings(self):
        rec, _ = self.cycle(reply(sky=0.4), reply(sky=0.5), reply(sky=0.6), elevation=1222)
        last = rec.last
        self.assertEqual(last['skyir']['value'], 0.5)
        self.assertEqual(last['skyir']['list'], [0.4, 0.5, 0.6])
        self.assertEqual(last['sky_delta']['value'], 12.2)
        self.assertEqual(last['cloud_state']['value'], "cloudy")
        self.assertEqual(last['clouds']['value'], -3.7)
        self.assertEqual(last['abspress']['value'], 870.9)
        self.assertGreater(last['relpress']['value'], 1000)
        self.assertEqual(last['wind']['sensor'], sa.SOLID_STATE)
        self.assertEqual(last['power']['value'], 1)
        self.assertEqual(last['light_state']['value'], "dark")
        self.assertEqual(rec.available, [True])
        self.assertTrue(rec.retain['version'])
        self.assertEqual(set(last['status']), set(last) - { 'status', 'version' })
        self.assertTrue(all('epoch' in entry for entry in last['status'].values()))

    def test_conversions(self):
        last = self.cycle(reply(ambient=10, sky=-15, wind=520))[0].last
        self.assertEqual((last['ambient_f']['value'], last['ambient_f']['unit']), (50, "degF"))
        self.assertEqual(last['skyir_f']['value'], 5)
        self.assertEqual(last['sky_delta']['value'], 25)
        self.assertEqual(last['sky_delta_f']['value'], 45)      # a difference: no + 32
        self.assertAlmostEqual(last['clouds_f']['value'], last['clouds']['value'] * 1.8 + 32,
                               delta=0.15)
        for key in ('wind', 'gust'):
            speed = last[key]['value']
            self.assertGreater(speed, 0)
            self.assertAlmostEqual(last[key + '_mph']['value'], speed / 1.609344, delta=0.1)
            self.assertAlmostEqual(last[key + '_ms']['value'], speed / 3.6, delta=0.1)
        self.assertIn('wind_mph', last['status'])
        self.assertIn('epoch', last['wind_mph'])

    def test_sky_model_option(self):
        model = sa.SkyTemperatureModel(100, 0, 0, 0, 0, 0, 0)
        rec, _ = self.cycle(reply(ambient=10, sky=-15), sky_model=model)
        self.assertEqual(rec.last['clouds']['value'], -25)

    def test_no_elevation(self):
        self.assertNotIn('relpress', self.cycle(reply())[0].last)

    def test_conditions(self):
        for damp, state in ((990, "dry"), (989, "damp"), (970, "damp"), (969, "wet"),
                            (0, "unknown")):
            self.assertEqual(self.cycle(reply(damp=damp))[0].last['rain_state']['value'], state)
        for light, state in ((250, "dark"), (251, "dim"), (499, "dim"), (500, "day")):
            self.assertEqual(self.cycle(reply(light=light))[0].last['light_state']['value'], state)
        for sky, state in ((-7, "clear"), (-6.9, "cloudy")):
            rec, _ = self.cycle(reply(ambient=10, sky=sky))
            self.assertEqual(rec.last['cloud_state']['value'], state)

    def test_single_glitch_does_not_flip_the_rain_condition(self):
        rec, _ = self.cycle(reply(), reply(damp=500), reply())
        self.assertEqual(rec.last['rain_state']['value'], "dry")

    def test_gust_is_kept_and_zero_uses_the_median(self):
        rec, bridge = self.cycle(reply(wind=440), reply(wind=520), reply(wind=310))
        self.assertGreater(rec.last['gust']['value'], rec.last['wind']['value'])
        self.assertEqual(bridge.wind.zero_adjust, 0)

    def test_no_ambient(self):
        rec, _ = self.cycle(reply(ambient="nan"))
        for key in ('ambient', 'clouds', 'sky_delta', 'cloud_state', 'dewpt', 'wind'):
            self.assertNotIn(key, rec.last)
        self.assertEqual(rec.last['rain_state']['value'], "dry")

    def test_failures(self):
        rec = Recorder()
        device = mock.Mock()
        device.read.side_effect = [sa.SkyAlertException("x")] * 4 + [reply()]
        bridge = sa_bridge.Bridge(device, rec, sa_bridge.Settings(samples=1))
        for _ in range(4):
            bridge.cycle()
        self.assertEqual(rec.last, {})
        self.assertEqual(rec.available, [False])
        bridge.cycle()
        self.assertEqual(rec.available, [False, True])


class DiscoveryTest(unittest.TestCase):
    """Home Assistant discovery configs"""

    def test_configs(self):
        sent = {}
        publish = mock.Mock(side_effect=lambda topic, cfg, retain: sent.update({ topic: cfg }))
        disc = hass.Discovery(publish, "skyalert")
        disc.update([ key for _, key, _ in hass.ENTITIES ], "2.8mEp")
        self.assertEqual(len(sent), len(hass.ENTITIES))
        self.assertEqual(len({ c['unique_id'] for c in sent.values() }), len(sent))
        self.assertEqual(len({ c['name'] for c in sent.values() }), len(sent))
        cfg = sent["homeassistant/sensor/skyalert/skyir/config"]
        self.assertEqual(cfg['state_topic'], "skyalert/skyir")
        self.assertEqual(cfg['device']['name'], "SkyAlert")
        self.assertIn("homeassistant/binary_sensor/skyalert/rain_state_detected/config", sent)
        disc.update(["skyir"], "2.8mEp")       # unchanged: not sent again
        self.assertEqual(publish.call_count, len(sent))

    def test_only_delivered(self):
        publish = mock.Mock()
        hass.Discovery(publish, "skyalert/dome").update(["hum"], None)
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(publish.call_args[0][1]['device']['name'], "SkyAlert dome")


class OptionsTest(unittest.TestCase):
    """Command line"""

    def settings(self, *argv):
        parser = sa_bridge.build_parser()
        with contextlib.redirect_stderr(io.StringIO()):
            return sa_bridge.settings_from(parser.parse_args(["-u", "x", *argv]), parser)

    def test_defaults(self):
        self.assertEqual(self.settings(), sa_bridge.Settings())
        self.assertEqual(self.settings("-k", *"80 50 20 30 80 0 0".split()).sky_model,
                         sa.SkyTemperatureModel(80, 50, 20, 30, 80, 0, 0))
        self.assertEqual(sa_bridge.build_parser().parse_args(["-u", "x"]).topic, "skyalert")

    def test_invalid(self):
        for argv in (["-n", "0"], ["-i", "1"], ["--rain-dry", "960"], ["--light-day", "100"]):
            with self.assertRaises(SystemExit):
                self.settings(*argv)


if __name__ == "__main__":
    unittest.main()
