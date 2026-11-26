"""Weather-backed, bounded irrigation decisions for a two-hour demo horizon.

The soil water-storage parameter is an illustrative calibration assumption,
not an agronomic measurement. Rain/ET0 are millimetres; soil is a percentage.
"""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import secrets
import urllib.parse
import urllib.request


SOIL_LOW = 30.0
TANK_START = 15.0
RAIN_SENSOR_WETNESS = 5.0  # ESP32 rainPct / 10 is an analog wetness index, not rainfall mm.
COOLDOWN_S = 30 * 60
HORIZON_H = 2


@dataclass(frozen=True)
class Forecast:
    rain_mm: float
    rain_probability: float
    et0_mm: float
    fetched_at: float
    temp_c: float | None = None  # Horizon-average forecast, context only (ET0 already used).


@dataclass(frozen=True)
class Decision:
    soil_2h: float
    advice: str
    reason: str
    command: dict | None
    source: str = 'rules'


def _fetch_json(url, timeout):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        if response.status != 200:
            raise ValueError(f'weather HTTP {response.status}')
        return json.load(response)


class WeatherClient:
    def __init__(self, lat, lon, fetch=_fetch_json, interval_s=1800, max_age_s=1800):
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError('invalid weather coordinates')
        self.lat, self.lon = lat, lon
        self.fetch = fetch
        self.interval_s, self.max_age_s = interval_s, max_age_s
        self.cached = None
        self.next_try = 0

    def get(self, now):
        if now >= self.next_try:
            query = urllib.parse.urlencode({
                'latitude': self.lat, 'longitude': self.lon, 'timezone': 'UTC',
                'forecast_days': 2,
                'hourly': 'precipitation,precipitation_probability,et0_fao_evapotranspiration,temperature_2m',
            })
            url = 'https://api.open-meteo.com/v1/forecast?' + query
            try:
                payload = self.fetch(url, 8)
                hourly = payload['hourly']
                times = hourly['time']
                start = int(now // 3600) * 3600
                end = now + HORIZON_H * 3600
                by_hour = {}
                for i, value in enumerate(times):
                    stamp = datetime.fromisoformat(value)
                    stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
                    epoch = int(stamp.timestamp())
                    if epoch in by_hour or epoch % 3600:
                        raise ValueError('duplicate or misaligned weather hour')
                    by_hour[epoch] = i
                rain_mm = et0_mm = temp_weighted = 0.0
                probabilities = []
                bucket = start
                while bucket < end:
                    if bucket not in by_hour:
                        raise ValueError('incomplete weather horizon')
                    i = by_hour[bucket]
                    weight = (min(end, bucket + 3600) - max(now, bucket)) / 3600
                    rain = float(hourly['precipitation'][i])
                    prob = float(hourly['precipitation_probability'][i])
                    et0 = float(hourly['et0_fao_evapotranspiration'][i])
                    temp = float(hourly['temperature_2m'][i])
                    if (not all(math.isfinite(v) for v in (rain, prob, et0, temp))
                            or rain < 0 or et0 < 0 or not 0 <= prob <= 100 or not -50 <= temp <= 60):
                        raise ValueError('invalid weather values')
                    rain_mm += rain * weight
                    et0_mm += et0 * weight
                    temp_weighted += temp * weight
                    probabilities.append(prob)
                    bucket += 3600
                self.cached = Forecast(rain_mm, max(probabilities), et0_mm, now,
                                       temp_weighted / HORIZON_H)
                self.next_try = now + self.interval_s
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                print(f'[WEATHER] unavailable: {exc}', flush=True)
                self.next_try = now + 60
        if self.cached is not None and 0 <= now - self.cached.fetched_at <= self.max_age_s:
            return self.cached
        return None


class DecisionEngine:
    def __init__(self, soil_water_storage_mm=100.0, predictor=None):
        if soil_water_storage_mm <= 0:
            raise ValueError('soil water storage must be positive')
        self.storage_mm = soil_water_storage_mm
        self.predictor = predictor
        self.history = deque()
        self.last_command_at = None

    def command_published(self, now):
        self.last_command_at = now

    def decide(self, telemetry, weather, now):
        values = {}
        for field, lower, upper in (('soil', 0, 100), ('temp', -20, 60),
                                    ('hum', 0, 100), ('light', 0, 100),
                                    ('rain', 0, 10), ('tank', 0, 100)):
            value = telemetry.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lower <= value <= upper:
                raise ValueError(f'invalid telemetry field: {field}')
            values[field] = float(value)
        if telemetry.get('pump') not in (0, 1) or not isinstance(telemetry.get('fault'), bool):
            raise ValueError('invalid pump/fault field')
        soil = values['soil']
        # A drying trend is only meaningful since the last watering or soil rise
        # (pump, rain, manual knob move); older samples would mask current drying.
        if (telemetry['pump'] == 1 or (self.history and soil > self.history[-1][1] + 2.0)
                or (self.history and now - self.history[-1][0] > 60)):  # gap = device restart/offline
            self.history.clear()
        self.history.append((now, soil))
        while self.history and now - self.history[0][0] > 1800:
            self.history.popleft()
        drying_per_hour = 0.0
        # Trend needs either >=60 s of history, or a drop confirmed by 3 consecutive
        # strictly falling readings (a single sensor jump is never extrapolated).
        last3 = [s for _, s in list(self.history)[-3:]]
        confirmed_drop = len(last3) == 3 and last3[0] > last3[1] > last3[2]
        if len(self.history) > 1 and (now - self.history[0][0] >= 60 or confirmed_drop):
            first_time, first_soil = self.history[0]
            drying_per_hour = min(3.0, max(0.0, (first_soil - soil) * 3600 / max(1, now - first_time)))

        if weather is None or not 0 <= now - weather.fetched_at <= 1800:
            return Decision(soil, 'wait', 'weather_unavailable', None)
        if not all(math.isfinite(v) for v in (weather.rain_mm, weather.rain_probability, weather.et0_mm)):
            return Decision(soil, 'wait', 'weather_invalid', None)
        mm_to_pct = 100.0 / self.storage_mm
        # Observed drying already includes evapotranspiration; use the larger
        # estimate instead of subtracting both and counting the loss twice.
        drying_pct = max(drying_per_hour * HORIZON_H, weather.et0_mm * mm_to_pct)
        projected = max(0.0, min(100.0, soil - drying_pct + weather.rain_mm * mm_to_pct))
        if weather.rain_mm >= 0.5 or weather.rain_probability >= 70 or values['rain'] >= RAIN_SENSOR_WETNESS:
            return Decision(projected, 'skip', 'rain_forecast', None)
        source = 'rules'
        if self.predictor is not None:
            try:
                candidate = self.predictor(telemetry, weather, now)
                if (isinstance(candidate, bool) or not isinstance(candidate, (int, float))
                        or not math.isfinite(candidate) or not 0 <= candidate <= 100
                        or not soil - 6 <= candidate <= soil + 0.5):
                    raise ValueError('physically implausible dry-weather projection')
                projected, source = float(candidate), 'rf_simulated'
            except Exception as exc:  # A failed model never takes down the safety/rules loop.
                print(f'[MODEL] unavailable, using bounded weather rules: {exc}', flush=True)
                source = 'rules_fallback'
        if projected >= SOIL_LOW:
            return Decision(projected, 'wait', 'soil_above_threshold', None, source)
        # Below the live low threshold, the ESP32 already owns local watering.
        if soil < SOIL_LOW:
            return Decision(projected, 'irrigate', 'local_low_soil', None, source)
        safe = (telemetry['pump'] == 0 and not telemetry['fault'] and values['tank'] > TANK_START
                # ESP32 clock synchronized (NTP); skew vs the Pi is expected in Wokwi
                and isinstance(telemetry.get('ts'), int) and telemetry['ts'] > 1700000000)
        cooldown = (self.last_command_at is None or COOLDOWN_S <= now - self.last_command_at)
        if not safe or not cooldown:
            return Decision(projected, 'wait', 'safety_or_cooldown', None, source)
        duration = max(10, min(60, int(10 + 2 * (SOIL_LOW - projected))))
        return Decision(projected, 'irrigate', 'predicted_dry', {'cmd': 'pump_on', 'dur': duration}, source)


def sign_prediction(advice, soil_2h, ts, key):
    soil_2h = round(soil_2h, 1)
    msg = f'{advice}|{soil_2h:.1f}|{ts}'.encode()
    return {'soil_2h': soil_2h, 'advice': advice, 'ts': ts,
            'hmac': hmac.new(key, msg, hashlib.sha256).hexdigest()}


def sign_command(cmd, duration, ts, key, nonce=None):
    nonce = nonce or secrets.token_hex(8)
    valid = (cmd == 'pump_on' and 1 <= duration <= 60) or (cmd == 'pump_off' and duration == 0)
    if not valid or not 8 <= len(nonce) <= 32:
        raise ValueError('invalid command')
    msg = f'{cmd}|{duration}|{nonce}|{ts}'.encode()
    return {'cmd': cmd, 'dur': duration, 'nonce': nonce, 'ts': ts,
            'hmac': hmac.new(key, msg, hashlib.sha256).hexdigest()}
