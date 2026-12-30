# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Michael J. Kidd

'''
Reading and decoding of the Interactive Astronomy SkyAlert ( Ethernet version )
See: https://github.com/AstronomyAcres/skyalert-http2mqtt-py

The unit answers any HTTP request with one line ( "SkyAlert Data.pdf" ):

    Data-2.8mEp 12.73 0.51 1011 139 25.93 451.00 1 87085.55

firmware, ambient degC, sky degC, dampness, brightness, humidity %,
wind sensor ( raw ), power ok, pressure ( Pa )
'''

__version__ = "1.1.0"
__author__ = "Michael J. Kidd"

from dataclasses import dataclass
from typing import Dict, Optional
import http.client
import math
import time
import urllib.error
import urllib.request

# Field name, lowest and highest plausible value, in the order of the reply.
# The 10 bit ADC readings are at most 1023.
FIELDS = (
    ('ambient',  -60,   80),
    ('skyir',    -120,  120),
    ('dampness', 1,     1023),      # 0: sensor or cable fault
    ('light',    0,     1023),
    ('hum',      0,     100),
    ('wind',     0,     1023),
    ('power',    0,     1),
    ('pressure', 30000, 110000),
)

ADC_VOLTS = 5 / 1024
MPH_TO_KMH = 1.609344
MS_TO_MPH = 2.2369

SOLID_STATE = "solid"       # Modern Device hot wire sensor
ANALOG = "analog"           # mechanical, 0.4 .. 2 V
PULSE = "pulse"             # mechanical, 0 .. 5 V
WIND_MAX_MPH = 45           # above this the vendor's software assumes a wet sensor


class SkyAlertException(Exception):
    """The device could not be read, or its reply is not SkyAlert data"""


@dataclass
class Sample:
    """One reply: the firmware version, and the fields with a plausible value"""
    version: str
    values: Dict[str, float]
    rejected: Dict[str, str]


def parse(text: str) -> Sample:
    """
    Decode a reply. A field that is not a number, or out of range, is reported
    in 'rejected' instead of failing the other ones.
    """
    parts = text.split()
    if not parts or not parts[0].startswith("Data"):
        raise SkyAlertException(f"not SkyAlert data: {text[:80]!r}")
    if len(parts) < len(FIELDS) + 1:
        # do not guess which one is missing
        raise SkyAlertException(f"incomplete reply: {text[:80]!r}")
    sample = Sample(parts[0][len("Data"):].lstrip("-"), {}, {})
    for (name, low, high), part in zip(FIELDS, parts[1:]):
        try:
            value = float(part)
        except ValueError:
            value = math.nan
        if low <= value <= high:        # False for NaN
            sample.values[name] = value
        else:
            sample.rejected[name] = part
    return sample


class SkyAlert: # pylint: disable=too-few-public-methods
    """Reads a SkyAlert over HTTP"""

    def __init__(self, url: str, *, timeout: float = 5, attempts: int = 3,
                 retry_delay: float = 1):
        """
        The unit serves one connection at a time and refuses others, so a
        failed read is tried again after retry_delay seconds.
        """
        self.url = url if "://" in url else f"http://{url}"
        self.timeout = timeout
        self.attempts = attempts
        self.retry_delay = retry_delay
        # a device on the LAN: never through a proxy from the environment
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read(self) -> Sample:
        """One decoded reply; raises SkyAlertException"""
        for attempt in range(1, self.attempts + 1):
            try:
                with self.opener.open(self.url, timeout=self.timeout) as reply:
                    return parse(reply.read(1024).decode("ascii", "replace"))
            except (OSError, http.client.HTTPException, SkyAlertException) as exc:
                if attempt == self.attempts:
                    raise SkyAlertException(f"{self.url}: {exc}") from exc
            time.sleep(self.retry_delay)
        raise SkyAlertException("no attempts")


def zero_wind_counts(ambient: float) -> float:
    """Expected solid state wind sensor reading without wind, which depends on temperature"""
    return 0.0568 * ambient ** 2 - 5.4311 * ambient + 491.5


class WindSensor:
    """
    Wind speed from the raw reading, with the vendor's formulas. The type is
    found as the vendor does: a "g" in the firmware version is a mechanical
    anemometer, and that is the pulse type once it reads below 70.
    """

    def __init__(self, kind: Optional[str] = None, calibration: float = 0,
                 auto_zero: bool = True):
        """
        kind:        SOLID_STATE, ANALOG or PULSE; None to detect it
        calibration: percent added to the wind speed
        auto_zero:   lower the solid state sensor's zero point when it reads below it
        """
        self.kind = kind
        self.calibration = calibration
        self.auto_zero = auto_zero
        self.zero_adjust = 0.0      # counts, solid state
        self.zero_volts = 0.4       # analog
        self.pulse_seen = False

    def kind_for(self, version: str) -> str:
        """The sensor type in use"""
        if self.kind:
            return self.kind
        if "g" not in version:
            return SOLID_STATE
        return PULSE if self.pulse_seen else ANALOG

    def learn(self, raw: float, ambient: Optional[float], version: str):
        """
        Follow the sensor's zero point. Give it the median of a few readings:
        the zero point only moves down, so a single bad one would stay.
        """
        if "g" in version and raw < 70:
            self.pulse_seen = True
        kind = self.kind_for(version)
        if kind == SOLID_STATE and self.auto_zero and ambient is not None and 300 < raw < 600:
            self.zero_adjust = max(self.zero_adjust, zero_wind_counts(ambient) - raw)
        elif kind == ANALOG and 0.3 < raw * ADC_VOLTS < self.zero_volts:
            self.zero_volts = raw * ADC_VOLTS

    def mph(self, raw: float, ambient: Optional[float], version: str) -> Optional[float]:
        """Wind speed in mph; None when it needs an ambient temperature"""
        kind = self.kind_for(version)
        volts = raw * ADC_VOLTS
        if kind == SOLID_STATE:
            if ambient is None:
                return None
            zero = (zero_wind_counts(ambient) - self.zero_adjust) * ADC_VOLTS
            speed = (max(volts - zero, 0) / 0.23) ** 2.7265
            # The correction's parabola peaks here; beyond, more wind would read as less
            speed = min(speed, 0.9515 / (2 * 0.0063))
            speed = (0.9515 * speed - 0.0063 * speed ** 2) * 1.4
        elif kind == ANALOG:
            speed = (volts - self.zero_volts) * 32 / (2.0 - self.zero_volts) * MS_TO_MPH * 1.25
        else:
            speed = 0 if volts < 0.09 else volts * 32.4 / 5.0 * MS_TO_MPH
        speed *= 1 + self.calibration / 100
        return min(max(speed, 0), WIND_MAX_MPH)


def sgn(value: float) -> int:
    """-1, 0 or 1"""
    return (value > 0) - (value < 0)


@dataclass(frozen=True)
class SkyTemperatureModel:
    """
    Coefficients K1..K7 of Lunatico's sky temperature correction, as in
    cloudwatcher-serial2mqtt-py. The default is Lunatico's, for the CloudWatcher.
    """
    k_1: float = 33
    k_2: float = 0
    k_3: float = 0
    k_4: float = 0
    k_5: float = 0
    k_6: float = 0
    k_7: float = 0

    def adjusted_sky(self, t_s: float, t_a: float) -> float:
        """Sky temperature t_s corrected for the ambient temperature t_a"""
        diff = t_a - self.k_2 / 10
        if abs(diff) < 1:
            t_67 = sgn(self.k_6) * sgn(diff) * abs(diff)
        else:
            t_67 = self.k_6 / 10 * sgn(diff) * (math.log10(abs(diff)) + self.k_7 / 100)
        t_d = (self.k_1 / 100 * diff
               + self.k_3 / 100 * math.exp(t_a * self.k_4 / 1000) ** (self.k_5 / 100)
               + t_67)
        return t_s - t_d


def dew_point(temp: float, hum: float) -> Optional[float]:
    """Dew point in degC, or None without a usable humidity"""
    if hum <= 0:
        return None
    part = math.log(hum / 100) + 17.625 * temp / (243.04 + temp)
    return 243.04 * part / (17.625 - part)


def sea_level_pressure(hpa: float, elevation: float, ambient: float) -> float:
    """Pressure reduced to sea level, as in cloudwatcher-serial2mqtt-py"""
    drop = 0.0065 * elevation
    return hpa * (1 - drop / (ambient + drop + 273.15)) ** -5.275
