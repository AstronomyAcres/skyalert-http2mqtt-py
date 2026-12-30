# skyalert-http2mqtt-py
Python bridge from an Interactive Astronomy SkyAlert ( Ethernet version ) to MQTT, with Home
Assistant discovery. The sibling of
[cloudwatcher-serial2mqtt-py](https://github.com/AstronomyAcres/cloudwatcher-serial2mqtt-py):
same options, topics and payloads where the two devices have the same reading.

## Installation:
```
git clone https://github.com/AstronomyAcres/skyalert-http2mqtt-py.git
cd skyalert-http2mqtt-py
make install
```
Set the address of the SkyAlert ( `-u` ) and the other options in `/etc/default/skyalert`, then:
```
systemctl daemon-reload
systemctl enable --now skyalert
journalctl -u skyalert -f
```
Without `-b` the readings are printed instead of published, to try it out:
`python3 skyalert-http2mqtt.py -u http://192.168.1.50:81`

## Topics:
Each reading is a JSON message on `<topic>/<key>`, and all of them together on `<topic>/status`:
```
skyalert/skyir {"name": "Sky IR Temp", "value": 0.74, "unit": "degC", "list": [0.87, 0.71, 0.63], "epoch": 1798592803}
```

| Key                      | Reading                                                               |
|--------------------------|-----------------------------------------------------------------------|
| `ambient`, `skyir`       | Ambient and sky temperature, degC                                     |
| `sky_delta`              | Ambient minus sky temperature, degC                                   |
| `cloud_state`            | `clear` when `sky_delta` is at least `--cloud-delta`, else `cloudy`   |
| `clouds`                 | Sky temperature corrected with `-k`, average of 21 updates, degC      |
| `hum`, `dewpt`, `dew_delta` | Humidity %, dew point and ambient minus dew point, degC            |
| `abspress`, `relpress`   | Pressure at the station, and at sea level ( with `-e` ), hPa          |
| `dampness`, `rain_state` | Raw value ( high is dry ), and `dry` / `damp` / `wet` / `unknown`     |
| `light`, `light_state`   | Raw value ( high is bright ), and `dark` / `dim` / `day`              |
| `wind`, `gust`           | Average and highest of the last 25 readings, km/h                     |
| `power`                  | 1: power is ok, 0: power has failed                                   |
| `version`                | Firmware version, always retained                                     |
| `availability`           | `online` / `offline`, always retained                                 |

Temperatures and wind speeds are also published converted, under the key with a suffix, and in
`status`:

| Source                                | Converted copies                                         |
|---------------------------------------|----------------------------------------------------------|
| `ambient`, `skyir`, `clouds`, `dewpt` | `_f`: degF, e.g. `skyalert/ambient_f`                    |
| `sky_delta`, `dew_delta`              | `_f`: degF, as a difference ( x 1.8, without the + 32 )  |
| `wind`, `gust`                        | `_mph`: mph, `_ms`: m/s, e.g. `skyalert/wind_mph`        |

Home Assistant gets the source values only, and converts them to your units itself.

- `availability` turns `offline` when the SkyAlert has not replied for 3 updates, when the bridge
  stops, and when its connection to the broker is lost.
- Nothing is published for a reading that is missing or impossible. With `-r` its last message
  stays on the broker, so check `epoch` ( or `availability` ) before trusting a value for safety.
  `rain_state` turns `unknown` instead.
- The conditions use the median of an update's samples, so one odd reading does not flip them.
- The unit serves one connection at a time and refuses others. A failed read is tried 3 times, but
  avoid polling the unit from several programs.

## Sky temperature model:
`clouds` is the sky temperature corrected for the ambient temperature with Lunatico's model, the
same as in cloudwatcher-serial2mqtt-py. Its coefficients are set with `-k K1 K2 K3 K4 K5 K6 K7`.
The default, `33 0 0 0 0 0 0`, is Lunatico's for the CloudWatcher: the SkyAlert has another sky
sensor, so it needs a model of its own. To tune it, see
[Sky temperature model](https://github.com/AstronomyAcres/cloudwatcher-serial2mqtt-py#sky-temperature-model)
there: on a clear day, `clouds` should stay level as the ambient temperature changes.
`cloud_state` does not use the model.

## Wind speed:
The formulas are the vendor's. The sensor type is found from the firmware version, or set with
`-a`: `solid` ( the standard hot wire sensor ), `analog` or `pulse` ( mechanical, a "g" in the
version ). Compare it with another anemometer and correct it with `--wind-cal`: the solid state
sensor is very non-linear.

As in the vendor's software, the solid state sensor's zero point is lowered when it reads below it.
This is not kept over a restart, and `--no-wind-auto-zero` turns it off. Different from the
vendor's sample code:
- it holds the previous speed when the speed rises by more than 20 mph, or above 45 mph. The bridge
  publishes the rise, limited to 45 mph ( 72.4 km/h ): a real storm must not be hidden.
- its correction falls again at high readings. The bridge keeps the highest value instead.

## Home Assistant:
With `--ha-discovery`, the readings the unit delivers are announced as one device, under
`<--ha-prefix>/sensor/<node>/` and `binary_sensor` ( Rain, Power ), where the node is the topic
with `/` replaced by `_`. Entities become unavailable without a reading for 5 updates ( at least
2 minutes ). The `temperature_delta` sensors need Home Assistant 2025.11 or later.

## Syntax Help:
```
usage: skyalert-http2mqtt.py [-h] -u URL [-b BROKER] [-e ELEVATION] [-i INTERVAL] [-n SAMPLES] [-r]
                  [-t TOPIC] [-k K1 K2 K3 K4 K5 K6 K7] [--cloud-delta DEGC] [--rain-dry VALUE]
                  [--rain-wet VALUE] [--light-dark VALUE] [--light-day VALUE]
                  [-a {auto,solid,analog,pulse}] [--wind-cal PERCENT] [--no-wind-auto-zero]
                  [--ha-discovery] [--ha-prefix HA_PREFIX] [--ha-name HA_NAME]

options:
  -h, --help            show this help message and exit
  -u, --url URL         Address of the SkyAlert, e.g. http://192.168.1.50:81
  -b, --broker BROKER   MQTT Broker to publish to ( none: print to stdout )
  -e, --elevation ELEVATION
                        Elevation above Sea Level in Meters; publishes the relative atmospheric
                        pressure ( default: not published )
  -i, --interval INTERVAL
                        MQTT update interval ( default 15 second )
  -n, --samples SAMPLES
                        Readings per update, 1 second apart ( default: 3 )
  -r, --retain          MQTT Retain?
  -t, --topic TOPIC     MQTT topic prefix ( default: skyalert )
  -k, --sky-model K1 K2 K3 K4 K5 K6 K7
                        Sky temperature correction coefficients, as for the CloudWatcher (
                        default: 33 0 0 0 0 0 0 )

conditions:
  Limits of the published conditions. The defaults are Interactive Astronomy's.

  --cloud-delta DEGC    Clear when the sky is at least this much colder than ambient ( default: 17
                        )
  --rain-dry VALUE      Dry at or above this dampness value ( default: 990 )
  --rain-wet VALUE      Wet below this, damp in between ( default: 970 )
  --light-dark VALUE    Dark up to this brightness value ( default: 250 )
  --light-day VALUE     Day from this, dim in between ( default: 500 )

wind sensor:
  -a, --anemometer {auto,solid,analog,pulse}
                        Sensor type ( default: auto, from the firmware version )
  --wind-cal PERCENT    Add this to the wind speed, may be negative ( default: 0 )
  --no-wind-auto-zero   Do not lower the solid state sensor's zero point by itself

Home Assistant:
  MQTT discovery. Off unless --ha-discovery is given.

  --ha-discovery        Publish Home Assistant discovery configs
  --ha-prefix HA_PREFIX
                        Discovery prefix ( default: homeassistant )
  --ha-name HA_NAME     Device name in Home Assistant ( default: SkyAlert, plus the last part of
                        the topic, e.g. 'SkyAlert dome' )
```

## Tests:
The tests use a simulated SkyAlert, so no hardware is needed: `make test`

## License:
Copyright (C) 2026 Michael J. Kidd

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License, version 3, as published by
the Free Software Foundation. It is distributed WITHOUT ANY WARRANTY; see the
[LICENSE](LICENSE) file for details.
