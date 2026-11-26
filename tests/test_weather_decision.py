import datetime as dt
import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from weather_decision import WeatherClient, DecisionEngine, Forecast, sign_command, sign_prediction


class WeatherTests(unittest.TestCase):
    def sample(self, now):
        hour = dt.datetime.fromtimestamp(now, dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
        return {"hourly": {"time": [(hour + dt.timedelta(hours=i)).strftime('%Y-%m-%dT%H:%M') for i in range(4)],
            "precipitation": [0, 0, 0, 0], "precipitation_probability": [0, 10, 10, 0],
            "et0_fao_evapotranspiration": [0, 0.6, 0.4, 0],
            "temperature_2m": [24, 26, 22, 20]}}

    def test_fetches_next_two_hours_and_caches_for_half_hour(self):
        now = 1795626000
        calls = []
        def fetch(url, timeout):
            calls.append((url, timeout))
            return self.sample(now)
        weather = WeatherClient(33.59, -7.62, fetch=fetch)
        result = weather.get(now)
        self.assertAlmostEqual(result.et0_mm, 0.6)
        self.assertAlmostEqual(result.temp_c, 25.0)
        self.assertAlmostEqual(result.rain_mm, 0)
        self.assertEqual(weather.get(now + 60), result)
        self.assertEqual(len(calls), 1)
        self.assertIn('timezone=UTC', calls[0][0])
        self.assertIn('forecast_days=2', calls[0][0])  # midnight must include next day's hours
        self.assertIn('precipitation_probability', calls[0][0])
        self.assertIn('temperature_2m', calls[0][0])
        self.assertLessEqual(calls[0][1], 10)

    def test_stale_or_missing_weather_never_produces_a_forecast(self):
        now = 1795626000
        attempts = []
        def fetch(url, timeout):
            attempts.append(1)
            if len(attempts) > 1:
                raise TimeoutError('offline')
            return self.sample(now)
        weather = WeatherClient(33.59, -7.62, fetch=fetch)
        self.assertIsNotNone(weather.get(now))
        self.assertIsNone(weather.get(now + 1801))
        self.assertIsNone(weather.get(now + 3601))
        self.assertEqual(len(attempts), 3)

    def test_exact_rolling_two_hour_horizon_with_partial_hour_weights(self):
        now = 1795626000 + 55 * 60
        payload = self.sample(now)
        payload['hourly']['et0_fao_evapotranspiration'][:3] = [1, 0.6, 0.4]
        payload['hourly']['precipitation'][:3] = [0, 1, 2]
        result = WeatherClient(0, 0, fetch=lambda url, timeout: payload).get(now)
        self.assertAlmostEqual(result.et0_mm, 1 * 5/60 + 0.6 + 0.4 * 55/60)
        self.assertAlmostEqual(result.rain_mm, 1 + 2 * 55/60)
        self.assertAlmostEqual(result.temp_c, (24 * 5/60 + 26 + 22 * 55/60) / 2)

    def test_missing_hourly_bucket_fails_closed(self):
        now = 1795626000 + 55 * 60
        payload = self.sample(now)
        del payload['hourly']['time'][1]
        self.assertIsNone(WeatherClient(0, 0, fetch=lambda url, timeout: payload).get(now))

    def test_malformed_or_incomplete_hourly_response_is_rejected(self):
        now = 1795626000
        payload = self.sample(now)
        payload['hourly']['et0_fao_evapotranspiration'][1] = None
        weather = WeatherClient(33.59, -7.62, fetch=lambda url, timeout: payload)
        self.assertIsNone(weather.get(now))


class DecisionTests(unittest.TestCase):
    now = 1795626000
    dry = {"soil": 0, "temp": 24, "hum": 40, "light": 24, "rain": 0,
           "tank": 65, "pump": 0, "fault": False, "ts": now}
    clear = Forecast(rain_mm=0, rain_probability=10, et0_mm=1, fetched_at=now)
    rainy = Forecast(rain_mm=1, rain_probability=85, et0_mm=1, fetched_at=now)

    def test_zero_soil_never_predicts_unexplained_recovery(self):
        result = DecisionEngine().decide(self.dry, self.clear, self.now)
        self.assertLessEqual(result.soil_2h, 0.1)
        self.assertEqual(result.command, None)  # local low-soil controller owns this case

    def test_early_drying_sends_bounded_remote_command_once(self):
        engine = DecisionEngine()
        t = {**self.dry, "soil": 30.6}
        result = engine.decide(t, self.clear, self.now)
        self.assertEqual(result.advice, 'irrigate')
        self.assertIsNotNone(result.command)
        self.assertGreaterEqual(result.command['dur'], 10)
        self.assertLessEqual(result.command['dur'], 60)
        engine.command_published(self.now)
        self.assertIsNone(engine.decide(t, self.clear, self.now + 10).command)
        self.assertIsNone(engine.decide(t, self.clear, self.now + 1799).command)

    def test_one_minute_drying_trend_enables_early_water_even_with_low_et0(self):
        engine = DecisionEngine()
        engine.decide({**self.dry, 'soil': 35}, self.clear, self.now)
        result = engine.decide({**self.dry, 'soil': 32, 'ts': self.now + 60},
                               Forecast(0, 10, 0.06, self.now + 60), self.now + 60)
        self.assertEqual(result.reason, 'predicted_dry')
        self.assertIsNotNone(result.command)
        self.assertLess(result.soil_2h, 30)

    def test_soil_trend_and_et0_are_not_counted_twice(self):
        engine = DecisionEngine()
        engine.decide({**self.dry, 'soil': 35}, self.clear, self.now)
        result = engine.decide({**self.dry, 'soil': 32, 'ts': self.now + 60},
                               Forecast(0, 10, 5.0, self.now + 60), self.now + 60)
        self.assertAlmostEqual(result.soil_2h, 26.0)

    def test_drying_trend_restarts_after_watering_or_soil_rise(self):
        engine = DecisionEngine()
        engine.decide({**self.dry, 'soil': 0, 'pump': 1}, self.clear, self.now)
        engine.decide({**self.dry, 'soil': 39, 'pump': 1}, self.clear, self.now + 60)
        engine.decide({**self.dry, 'soil': 35}, self.clear, self.now + 120)
        for t in range(130, 190, 10):  # real 10 s telemetry cadence
            engine.decide({**self.dry, 'soil': 35}, self.clear, self.now + t)
        result = engine.decide({**self.dry, 'soil': 32, 'ts': self.now + 190},
                               Forecast(0, 10, 0.06, self.now + 190), self.now + 190)
        self.assertEqual(result.reason, 'predicted_dry')

    def test_telemetry_gap_starts_new_trend_session(self):
        engine = DecisionEngine()
        engine.decide({**self.dry, 'soil': 72}, self.clear, self.now)
        result = engine.decide({**self.dry, 'soil': 45, 'ts': self.now + 300},
                               Forecast(0, 10, 0.06, self.now + 300), self.now + 300)
        self.assertGreater(result.soil_2h, 44.5)  # restart is not 27 points of drying

    def test_confirmed_consecutive_drop_counts_without_one_minute_history(self):
        engine = DecisionEngine()
        engine.decide({**self.dry, 'soil': 37.7}, self.clear, self.now)
        engine.decide({**self.dry, 'soil': 34.6}, self.clear, self.now + 10)
        result = engine.decide({**self.dry, 'soil': 31.5, 'ts': self.now + 12},
                               Forecast(0, 10, 0.06, self.now + 12), self.now + 12)
        self.assertEqual(result.reason, 'predicted_dry')

    def test_ten_second_sensor_jump_is_not_extrapolated(self):
        engine = DecisionEngine()
        engine.decide({**self.dry, 'soil': 35}, self.clear, self.now)
        result = engine.decide({**self.dry, 'soil': 32, 'ts': self.now + 10},
                               Forecast(0, 10, 0.06, self.now + 10), self.now + 10)
        self.assertIsNone(result.command)
        self.assertGreater(result.soil_2h, 30)

    def test_rain_forecast_vetoes_early_and_local_auto(self):
        result = DecisionEngine().decide(self.dry, self.rainy, self.now)
        self.assertEqual(result.advice, 'skip')
        self.assertIsNone(result.command)
        self.assertEqual(result.reason, 'rain_forecast')

    def test_no_remote_start_on_pump_fault_low_tank_or_local_rain(self):
        for change in ({'pump': 1}, {'fault': True}, {'tank': 9}, {'rain': 8}):
            with self.subTest(change=change):
                t = {**self.dry, 'soil': 30.6, **change}
                self.assertIsNone(DecisionEngine().decide(t, self.clear, self.now).command)

    def test_missing_weather_fails_closed_for_cloud_command(self):
        result = DecisionEngine().decide({**self.dry, 'soil': 30.6}, None, self.now)
        self.assertIsNone(result.command)
        self.assertEqual(result.advice, 'wait')

    def test_nonfinite_and_invalid_sensor_values_rejected(self):
        for change in ({'soil': float('nan')}, {'soil': -1}, {'pump': 'bad'}, {'tank': 101}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    DecisionEngine().decide({**self.dry, **change}, self.clear, self.now)

    def test_simulated_rf_projection_can_request_early_watering_but_not_bypass_safety(self):
        engine = DecisionEngine(predictor=lambda telemetry, weather, now: 29.1)
        t = {**self.dry, 'soil': 30.6}
        result = engine.decide(t, self.clear, self.now)
        self.assertEqual((result.soil_2h, result.source, result.reason),
                         (29.1, 'rf_simulated', 'predicted_dry'))
        self.assertEqual(result.command['cmd'], 'pump_on')
        for change in ({'tank': 9}, {'fault': True}, {'pump': 1}):
            with self.subTest(change=change):
                self.assertIsNone(DecisionEngine(predictor=lambda *_: 29.1)
                                  .decide({**t, **change}, self.clear, self.now).command)
        rainy = DecisionEngine(predictor=lambda *_: 0).decide(t, self.rainy, self.now)
        self.assertEqual(rainy.advice, 'skip')
        self.assertIsNone(rainy.command)

    def test_invalid_or_unavailable_rf_never_creates_an_early_request(self):
        t = {**self.dry, 'soil': 35}
        safe_forecast = Forecast(0, 10, 0.05, self.now)
        for value in (float('nan'), -1, 1000, 25):  # 25 is implausible 10-point drop
            with self.subTest(value=value):
                result = DecisionEngine(predictor=lambda *_: value).decide(t, safe_forecast, self.now)
                self.assertEqual(result.source, 'rules_fallback')
                self.assertIsNone(result.command)
        result = DecisionEngine(predictor=lambda *_: (_ for _ in ()).throw(RuntimeError('bad model'))).decide(t, safe_forecast, self.now)
        self.assertEqual(result.source, 'rules_fallback')
        self.assertIsNone(result.command)
        zero = DecisionEngine(predictor=lambda *_: 5).decide(self.dry, self.clear, self.now)
        self.assertLessEqual(zero.soil_2h, .1)
        self.assertIsNone(zero.command)

    def test_command_and_prediction_hmac_match_firmware_canonical_format(self):
        key = b'test-key'
        cmd = sign_command('pump_on', 20, self.now, key, nonce='12345678')
        msg = f"pump_on|20|12345678|{self.now}".encode()
        self.assertEqual(cmd['hmac'], hmac.new(key, msg, hashlib.sha256).hexdigest())
        self.assertEqual(len(cmd['nonce']), 8)
        pred = sign_prediction('wait', 29.25, self.now, key)
        self.assertEqual(pred['hmac'], hmac.new(key, f'wait|29.2|{self.now}'.encode(), hashlib.sha256).hexdigest())


if __name__ == '__main__':
    unittest.main()
