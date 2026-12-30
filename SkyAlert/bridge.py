# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Michael J. Kidd

'''
Interactive Astronomy SkyAlert ( Ethernet version ) Python -to- MQTT Bridge
by Michael J. Kidd
https://github.com/linuxkidd/

- Provides decoded data to MQTT in JSON format.
- Home Assistant MQTT discovery ( --ha-discovery ).

For command line option help, please run with --help.
'''
import argparse
import json
import math
import signal
import statistics
import sys
import threading
import time
from dataclasses import astuple, dataclass
from typing import Optional
import SkyAlert as sa
from SkyAlert import hass

# Readings kept for the moving values, as in cloudwatcher-serial2mqtt-py
CLOUD_LIST = 21
WIND_LIST = 25
# Seconds between the samples of a cycle
SAMPLE_GAP = 1
# Cycles without any reply before the availability turns "offline"
MAX_FAILURES = 3

# Published key -> its converted copies: ( key suffix, unit, factor, offset )
_TEMP = ( ('_f', 'degF', 1.8, 32), )
_TEMP_DIFFERENCE = ( ('_f', 'degF', 1.8, 0), )
_SPEED = ( ('_mph', 'mph', 1 / sa.MPH_TO_KMH, 0), ('_ms', 'm/s', 1 / 3.6, 0) )
CONVERSIONS = {
    'ambient': _TEMP, 'skyir': _TEMP, 'clouds': _TEMP, 'dewpt': _TEMP,
    'sky_delta': _TEMP_DIFFERENCE, 'dew_delta': _TEMP_DIFFERENCE,
    'wind': _SPEED, 'gust': _SPEED,
}

def signal_handler(signum, frame): # pylint: disable=unused-argument
    """Exit cleanly on SIGINT / SIGTERM"""
    print(f'{signal.Signals(signum).name} received.  Terminating.', flush=True)
    sys.exit(0)


@dataclass
class Settings: # pylint: disable=too-many-instance-attributes
    """What the bridge computes from the readings"""
    interval: float = 15
    samples: int = 3
    elevation: Optional[float] = None
    sky_model: sa.SkyTemperatureModel = sa.SkyTemperatureModel()
    cloud_delta: float = 17
    rain_dry: float = 990
    rain_wet: float = 970
    light_dark: float = 250
    light_day: float = 500


class Bridge: # pylint: disable=too-many-instance-attributes
    """Polls a SkyAlert and publishes the readings"""

    def __init__(self, device, publish, settings: Settings, *,
                 wind: Optional[sa.WindSensor] = None,
                 discovery: Optional[hass.Discovery] = None):
        self.device = device
        self.publish = publish
        self.settings = settings
        self.wind = wind or sa.WindSensor()
        self.discovery = discovery
        self.version = None
        self.failures = 0
        self.cloud_list = []
        self.wind_list = []

    def poll(self) -> dict:
        """Take the samples of a cycle; returns the values of each field"""
        lists = {}
        for i in range(self.settings.samples):
            if i:
                time.sleep(SAMPLE_GAP)
            try:
                sample = self.device.read()
            except sa.SkyAlertException as exc:
                print(f"Could not read the SkyAlert: {exc}", flush=True)
                break
            for name, text in sample.rejected.items():
                print(f"Ignoring '{name}': {text}", flush=True)
            for name, value in sample.values.items():
                lists.setdefault(name, []).append(value)
            if sample.version != self.version:
                self.version = sample.version
                self.publish('version', { 'name': 'FW Version', 'value': self.version }, True)
        return lists

    def cycle(self) -> dict:
        """One full read / average / publish cycle; returns the status dict"""
        lists = self.poll()
        if not lists:
            self.failures += 1
            if self.failures == MAX_FAILURES:
                self.publish.set_available(False)
            return {}
        self.failures = 0
        self.publish.set_available(True)
        out = self.decode(lists)
        epoch = math.floor(time.time())
        for entry in out.values():
            entry['epoch'] = epoch
        if self.discovery:
            self.discovery.update(list(out), self.version)
        for key, entry in out.items():
            self.publish(key, entry)
        self.publish('status', out)
        return out

    def decode(self, lists: dict) -> dict:
        """The published readings, from the samples of a cycle"""
        out = {}

        def add(key, name, value, unit=None, digits=1, **extra):
            entry = { 'name': name,
                      'value': round(value, digits) if isinstance(value, float) else value }
            if unit:
                entry['unit'] = unit
            entry.update(extra)
            out[key] = entry
            for suffix, to_unit, factor, offset in CONVERSIONS.get(key, ()):
                # from the value before rounding
                out[key + suffix] = { 'name': name, 'unit': to_unit,
                                      'value': round(value * factor + offset, digits) }

        mean = { k: statistics.fmean(v) for k, v in lists.items() }
        # one of the samples: an average could show a state that never was
        middle = { k: statistics.median_low(v) for k, v in lists.items() }

        ambient = mean.get('ambient')
        if ambient is not None:
            add('ambient', 'Ambient Temperature', ambient, 'degC', 2, list=lists['ambient'])
        if 'skyir' in mean:
            add('skyir', 'Sky IR Temp', mean['skyir'], 'degC', 2, list=lists['skyir'])
        self.add_clouds(add, ambient, mean.get('skyir'))
        if 'hum' in mean:
            add('hum', 'Humidity', mean['hum'], '%', 1, list=lists['hum'])
            dewpt = None if ambient is None else sa.dew_point(ambient, mean['hum'])
            if dewpt is not None:
                add('dewpt', 'Dew Point', dewpt, 'degC')
                add('dew_delta', 'Dew Delta', ambient - dewpt, 'degC')
        if 'pressure' in mean:
            hpa = mean['pressure'] / 100
            add('abspress', 'Absolute Pressure', hpa, 'hPa')
            if self.settings.elevation is not None and ambient is not None:
                add('relpress', 'Relative Pressure',
                    sa.sea_level_pressure(hpa, self.settings.elevation, ambient), 'hPa')
        self.add_states(add, middle)
        self.add_wind(add, lists.get('wind'), middle.get('wind'), ambient)
        return out

    def add_clouds(self, add, ambient, skyir):
        """Sky temperature against ambient ( vendor ), and corrected by Lunatico's model"""
        if ambient is None or skyir is None:
            return
        delta = ambient - skyir
        add('sky_delta', 'Ambient minus Sky Temp', delta, 'degC')
        limit = self.settings.cloud_delta
        add('cloud_state', 'Cloud Condition', 'clear' if delta >= limit else 'cloudy',
            delta=round(delta, 1), limit=limit)
        self.cloud_list.append(self.settings.sky_model.adjusted_sky(skyir, ambient))
        del self.cloud_list[:-CLOUD_LIST]
        add('clouds', 'Clouds', statistics.fmean(self.cloud_list), 'degC',
            cloud_list=[ round(c, 2) for c in self.cloud_list ])

    def add_states(self, add, middle: dict):
        """Dampness, brightness and power, with the vendor's thresholds"""
        cfg = self.settings
        # Always publish the condition: without a valid reading it is unknown, not the last one
        damp = middle.get('dampness')
        if damp is not None:
            add('dampness', 'Dampness', damp)
        add('rain_state', 'Rain Condition',
            'unknown' if damp is None else
            'dry' if damp >= cfg.rain_dry else 'damp' if damp >= cfg.rain_wet else 'wet',
            dampness=damp)
        light = middle.get('light')
        if light is not None:
            add('light', 'Brightness', light)
            add('light_state', 'Light Condition',
                'dark' if light <= cfg.light_dark else
                'dim' if light < cfg.light_day else 'day', light=light)
        if 'power' in middle:
            add('power', 'Power OK', int(middle['power']))

    def add_wind(self, add, raws, middle, ambient):
        """Average and highest wind speed of the last WIND_LIST samples"""
        if not raws:
            return
        self.wind.learn(middle, ambient, self.version)
        speeds = [ self.wind.mph(raw, ambient, self.version) for raw in raws ]
        if None in speeds:
            return
        self.wind_list += [ s * sa.MPH_TO_KMH for s in speeds ]
        del self.wind_list[:-WIND_LIST]
        add('wind', 'Wind Speed', statistics.fmean(self.wind_list), 'km/h',
            raw=middle, sensor=self.wind.kind_for(self.version),
            zero_adjust=round(self.wind.zero_adjust, 1),
            list=[ round(s, 1) for s in self.wind_list ])
        add('gust', 'Wind Gust', float(max(self.wind_list)), 'km/h')

    def run(self):
        """Poll forever"""
        while True:
            started = time.monotonic()
            self.cycle()
            time.sleep(max(self.settings.interval - ( time.monotonic() - started ), 0))


class MqttPublisher: # pylint: disable=too-many-instance-attributes
    """
    Publishes to an MQTT broker, connecting in the background ( paho reconnects
    by itself ). Retained messages are sent again on every (re)connect.
    <topic>/availability is "online" while the SkyAlert replies, else "offline",
    also after close() or, through the last will, a lost connection.
    """

    def __init__(self, broker: str, topic: str, retain: bool, port: int = 1883):
        import paho.mqtt.client as mqtt # pylint: disable=import-outside-toplevel
        self.mqtt = mqtt
        self.broker = broker
        self.topic = topic.rstrip("/")
        self.retain = retain
        self.availability = f"{self.topic}/availability"
        self.retained = { self.availability: "offline" }
        self.lock = threading.Lock()
        self.connected = threading.Event()

        # An empty client id lets the broker tell several instances apart
        if hasattr(mqtt, "CallbackAPIVersion"):
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        else:   # paho-mqtt 1.x
            self.client = mqtt.Client()
        self.client.on_connect = self.on_connect
        self.client.on_disconnect = self.on_disconnect
        self.client.will_set(self.availability, "offline", retain=True)
        self.client.reconnect_delay_set(min_delay=1, max_delay=60)
        self.client.connect_async(broker, port=port)
        self.client.loop_start()

    def on_connect(self, client, userdata, flags, reason_code, *args): # pylint: disable=unused-argument
        """Connected: send the retained messages again, the availability included"""
        print(f"MQTT connected to {self.broker}: {reason_code}", flush=True)
        if getattr(reason_code, "is_failure", reason_code != 0):
            return
        with self.lock:
            self.connected.set()
            for topic, text in self.retained.items():
                client.publish(topic, text, retain=True)

    def on_disconnect(self, client, userdata, *args): # pylint: disable=unused-argument
        """Disconnected: paho reconnects by itself"""
        self.connected.clear()
        print(f"MQTT disconnected from {self.broker}: {args}", flush=True)

    def wait_connected(self, timeout: float) -> bool:
        """Wait up to timeout seconds for the first connection"""
        return self.connected.wait(timeout)

    def set_available(self, available: bool):
        """Publish whether the SkyAlert replies, when that changed"""
        text = "online" if available else "offline"
        if self.retained[self.availability] != text:
            print(f"SkyAlert {text}", flush=True)
            self.publish_topic(self.availability, text, True)

    def __call__(self, key, payload, retain_override=None):
        """Publish a reading to <topic>/<key>"""
        keep = self.retain if retain_override is None else retain_override
        self.publish_topic(f"{self.topic}/{key}", payload, keep)

    def publish_topic(self, topic: str, payload, retain: bool):
        """Publish to any topic; a dict payload is sent as JSON"""
        text = payload if isinstance(payload, str) else json.dumps(payload)
        with self.lock:
            if retain:
                self.retained[topic] = text
            if not self.connected.is_set():
                return      # retained messages go out on connect
            info = self.client.publish(topic, text, retain=retain)
        if info.rc != self.mqtt.MQTT_ERR_SUCCESS:
            print(f"MQTT publish to '{topic}' failed: {self.mqtt.error_string(info.rc)}",
                  flush=True)

    def close(self):
        """Announce offline and disconnect"""
        if self.connected.is_set():
            info = self.client.publish(self.availability, "offline", retain=True)
            try:
                info.wait_for_publish(timeout=2)
            except (RuntimeError, ValueError):
                pass
        self.client.disconnect()
        self.client.loop_stop()


class StdoutPublisher:
    """Print what would be published, when no broker is given"""

    def __init__(self, topic: str):
        self.topic = topic.rstrip("/")
        self.available = False

    def set_available(self, available: bool):
        """Print a change of the availability"""
        if available != self.available:
            self.available = available
            self.publish_topic(f"{self.topic}/availability",
                               "online" if available else "offline", True)

    def __call__(self, key, payload, retain_override=None): # pylint: disable=unused-argument
        """Print a reading"""
        self.publish_topic(f"{self.topic}/{key}", payload, False)

    def publish_topic(self, topic: str, payload, retain: bool): # pylint: disable=unused-argument
        """Print a message"""
        text = payload if isinstance(payload, str) else json.dumps(payload)
        print(f"{topic} {text}", flush=True)

    def close(self):
        """Nothing to close"""


def build_parser() -> argparse.ArgumentParser:
    """The command line options"""
    cfg = Settings()
    default_k = astuple(cfg.sky_model)
    parser = argparse.ArgumentParser()
    parser.add_argument("-u", "--url", required=True,
                        help="Address of the SkyAlert, e.g. http://192.168.1.50:81")
    parser.add_argument("-b", "--broker", default="",
                        help="MQTT Broker to publish to ( none: print to stdout )")
    parser.add_argument("-e", "--elevation", type=float,
                        help="Elevation above Sea Level in Meters; publishes the relative "
                             "atmospheric pressure ( default: not published )")
    parser.add_argument("-i", "--interval", default=cfg.interval, type=float,
                        help="MQTT update interval ( default %(default)s second )")
    parser.add_argument("-n", "--samples", default=cfg.samples, type=int,
                        help="Readings per update, 1 second apart ( default: %(default)s )")
    parser.add_argument("-r", "--retain", action='store_true', help="MQTT Retain?")
    parser.add_argument("-t", "--topic", default="skyalert",
                        help="MQTT topic prefix ( default: %(default)s )")
    parser.add_argument("-k", "--sky-model", nargs=7, type=float, default=default_k,
                        metavar=("K1", "K2", "K3", "K4", "K5", "K6", "K7"),
                        help="Sky temperature correction coefficients, as for the CloudWatcher "
                             "( default: " + " ".join(map(str, default_k)) + " )")
    limits = parser.add_argument_group("conditions", "Limits of the published conditions. "
                                       "The defaults are Interactive Astronomy's.")
    limits.add_argument("--cloud-delta", type=float, metavar="DEGC", default=cfg.cloud_delta,
                        help="Clear when the sky is at least this much colder than ambient "
                             "( default: %(default)s )")
    limits.add_argument("--rain-dry", type=float, metavar="VALUE", default=cfg.rain_dry,
                        help="Dry at or above this dampness value ( default: %(default)s )")
    limits.add_argument("--rain-wet", type=float, metavar="VALUE", default=cfg.rain_wet,
                        help="Wet below this, damp in between ( default: %(default)s )")
    limits.add_argument("--light-dark", type=float, metavar="VALUE", default=cfg.light_dark,
                        help="Dark up to this brightness value ( default: %(default)s )")
    limits.add_argument("--light-day", type=float, metavar="VALUE", default=cfg.light_day,
                        help="Day from this, dim in between ( default: %(default)s )")
    wind = parser.add_argument_group("wind sensor")
    wind.add_argument("-a", "--anemometer", default="auto",
                      choices=["auto", sa.SOLID_STATE, sa.ANALOG, sa.PULSE],
                      help="Sensor type ( default: auto, from the firmware version )")
    wind.add_argument("--wind-cal", type=float, metavar="PERCENT", default=0,
                      help="Add this to the wind speed, may be negative ( default: 0 )")
    wind.add_argument("--no-wind-auto-zero", action="store_true",
                      help="Do not lower the solid state sensor's zero point by itself")
    ha_group = parser.add_argument_group(
        "Home Assistant", "MQTT discovery. Off unless --ha-discovery is given.")
    ha_group.add_argument("--ha-discovery", action="store_true",
                          help="Publish Home Assistant discovery configs")
    ha_group.add_argument("--ha-prefix", default="homeassistant",
                          help="Discovery prefix ( default: %(default)s )")
    ha_group.add_argument("--ha-name",
                          help="Device name in Home Assistant ( default: SkyAlert, plus the "
                               "last part of the topic, e.g. 'SkyAlert dome' )")
    return parser


def settings_from(args, parser) -> Settings:
    """Checked settings of the command line"""
    if args.samples < 1:
        parser.error("--samples must be at least 1")
    if args.interval <= 0 or args.interval < args.samples * SAMPLE_GAP:
        parser.error("--interval is too short for --samples")
    if args.rain_wet >= args.rain_dry:
        parser.error("--rain-wet must be below --rain-dry")
    if args.light_dark >= args.light_day:
        parser.error("--light-dark must be below --light-day")
    return Settings(interval=args.interval, samples=args.samples, elevation=args.elevation,
                    sky_model=sa.SkyTemperatureModel(*args.sky_model), cloud_delta=args.cloud_delta,
                    rain_dry=args.rain_dry, rain_wet=args.rain_wet,
                    light_dark=args.light_dark, light_day=args.light_day)


def main(argv=None):
    """Command line entry point"""
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = settings_from(args, parser)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    if args.broker:
        publish = MqttPublisher(args.broker, args.topic, args.retain)
    else:
        publish = StdoutPublisher(args.topic)
    try:
        if args.broker and not publish.wait_connected(10):
            print(f"MQTT broker {args.broker} not reachable yet: retrying in the background",
                  flush=True)
        discovery = None
        if args.ha_discovery:
            discovery = hass.Discovery(publish.publish_topic, args.topic, prefix=args.ha_prefix,
                                       name=args.ha_name,
                                       expire_after=int(max(5 * args.interval, 120)))
        wind = sa.WindSensor(None if args.anemometer == "auto" else args.anemometer,
                             args.wind_cal, not args.no_wind_auto_zero)
        print(f"Reading {args.url}: {settings}", flush=True)
        Bridge(sa.SkyAlert(args.url), publish, settings, wind=wind, discovery=discovery).run()
    finally:
        publish.close()
