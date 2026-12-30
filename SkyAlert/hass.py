# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Michael J. Kidd

'''
Home Assistant MQTT discovery for skyalert-http2mqtt

Publishes a retained discovery config for each reading the SkyAlert delivered.
See https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery
'''
import re
from typing import Callable, Dict, Optional

from SkyAlert import __version__

REPO = "https://github.com/AstronomyAcres/skyalert-http2mqtt-py"


def _sensor(name, device_class, unit, icon, precision, **extra) -> dict:
    """Discovery fields of a numeric sensor"""
    cfg = { 'name': name, 'device_class': device_class, 'unit_of_measurement': unit,
            'icon': icon, 'suggested_display_precision': precision,
            'state_class': 'measurement', **extra }
    return { k: v for k, v in cfg.items() if v is not None }


def _temp(name, icon="mdi:thermometer") -> dict:
    return _sensor(name, "temperature", "°C", icon, 1)


def _enum(name, icon, *options) -> dict:
    return { 'name': name, 'device_class': "enum", 'icon': icon, 'options': list(options) }


# ( component, published key, unique id suffix ) -> discovery fields
ENTITIES = {
    ('sensor', 'ambient', ''):     _temp("Ambient temperature"),
    ('sensor', 'skyir', ''):       _temp("Sky IR temperature", "mdi:weather-night"),
    ('sensor', 'clouds', ''):      _temp("Sky temperature (corrected)", "mdi:weather-cloudy"),
    # temperature_delta needs Home Assistant 2025.11 or later
    ('sensor', 'sky_delta', ''):   _sensor("Ambient minus sky temperature", "temperature_delta",
                                           "°C", "mdi:delta", 1),
    ('sensor', 'cloud_state', ''): _enum("Cloud condition", "mdi:cloud", "clear", "cloudy"),
    ('sensor', 'hum', ''):         _sensor("Humidity", "humidity", "%", "mdi:water-percent", 1),
    ('sensor', 'dewpt', ''):       _temp("Dew point", "mdi:thermometer-water"),
    ('sensor', 'dew_delta', ''):   _sensor("Dew point margin", "temperature_delta", "°C",
                                           "mdi:delta", 1),
    ('sensor', 'abspress', ''):    _sensor("Absolute pressure", "atmospheric_pressure", "hPa",
                                           "mdi:gauge", 1),
    ('sensor', 'relpress', ''):    _sensor("Sea level pressure", "atmospheric_pressure", "hPa",
                                           "mdi:gauge", 1),
    ('sensor', 'dampness', ''):    _sensor("Dampness value", None, None, "mdi:water", 0),
    ('sensor', 'rain_state', ''):  _enum("Rain condition", "mdi:weather-pouring",
                                         "dry", "damp", "wet", "unknown"),
    ('binary_sensor', 'rain_state', '_detected'): {
        'name': "Rain", 'device_class': "moisture",
        'value_template': "{% if value_json.value in ('damp', 'wet') %}ON"
                          "{% elif value_json.value == 'dry' %}OFF{% else %}None{% endif %}" },
    ('sensor', 'light', ''):       _sensor("Brightness value", None, None, "mdi:brightness-6", 0),
    ('sensor', 'light_state', ''): _enum("Light condition", "mdi:theme-light-dark",
                                         "dark", "dim", "day"),
    ('sensor', 'wind', ''):        _sensor("Wind speed", "wind_speed", "km/h",
                                           "mdi:weather-windy", 1),
    ('sensor', 'gust', ''):        _sensor("Wind gust", "wind_speed", "km/h",
                                           "mdi:weather-windy-variant", 1),
    ('binary_sensor', 'power', ''): {
        'name': "Power", 'device_class': "power", 'entity_category': "diagnostic",
        'value_template': "{{ 'ON' if value_json.value else 'OFF' }}" },
}


def node_id(topic: str) -> str:
    """A discovery node id from the MQTT topic prefix, e.g. skyalert_dome"""
    return re.sub(r"[^A-Za-z0-9_-]", "_", topic).strip("_") or "skyalert"


def default_name(topic: str) -> str:
    """Device name: "SkyAlert", or "SkyAlert dome" for skyalert/dome"""
    last = topic.rstrip("/").split("/")[-1]
    return "SkyAlert" if last.lower() in ("", "skyalert") else f"SkyAlert {last}"


class Discovery: # pylint: disable=too-many-instance-attributes,too-few-public-methods
    """Publishes Home Assistant discovery configs for the readings"""

    def __init__(self, publish_topic: Callable, topic: str, *, prefix: str = "homeassistant",
                 name: Optional[str] = None, expire_after: int = 120):
        """
        publish_topic: callable(full_topic, payload_dict, retain)
        topic:         skyalert-http2mqtt topic prefix, e.g. skyalert
        expire_after:  seconds without a reading before an entity is unavailable
        """
        self.publish_topic = publish_topic
        self.topic = topic.rstrip("/")
        self.prefix = prefix.rstrip("/")
        self.node = node_id(self.topic)
        self.name = name or default_name(self.topic)
        self.expire_after = expire_after
        self.sent: Dict[str, dict] = {}

    def update(self, readings, version: Optional[str]):
        """Publish the configs that are new or changed, for the readings of a cycle"""
        device = { 'identifiers': [ self.node ], 'name': self.name,
                   'manufacturer': "Interactive Astronomy", 'model': "SkyAlert" }
        if version:
            device['sw_version'] = version
        for (component, key, suffix), fields in ENTITIES.items():
            if key not in readings:
                continue
            cfg = {
                'unique_id': f"{self.node}_{key}{suffix}",
                'state_topic': f"{self.topic}/{key}",
                'value_template': "{{ value_json.value }}",
                'availability_topic': f"{self.topic}/availability",
                'expire_after': self.expire_after,
                'device': device,
                'origin': { 'name': 'skyalert-http2mqtt', 'sw_version': __version__,
                            'support_url': REPO },
                **fields }
            topic = f"{self.prefix}/{component}/{self.node}/{key}{suffix}/config"
            if self.sent.get(topic) != cfg:
                self.publish_topic(topic, cfg, True)
                self.sent[topic] = cfg
