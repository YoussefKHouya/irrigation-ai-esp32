import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from predict_service import IrrigationService, simulated_predictor_from_bundle
from simulate_training_data import FEATURES
from weather_decision import Forecast


class FakeMQTT:
    def __init__(self, rc=0):
        self.calls = []
        self.info = []          # irrig/<id>/decision : informational, kept apart from control msgs
        self.rc = rc
    def publish(self, topic, payload, qos=0):
        if topic.endswith('/decision'):
            self.info.append((topic, json.loads(payload), qos))
            return SimpleNamespace(rc=self.rc)
        self.calls.append((topic, json.loads(payload), qos))
        return SimpleNamespace(rc=self.rc)


class ServiceTests(unittest.TestCase):
    now = 1795626000
    def telemetry(self, **changes):
        return {**{'soil': 30.6, 'temp': 24, 'hum': 40, 'light': 24, 'rain': 0,
                   'tank': 65, 'pump': 0, 'fault': False, 'ts': self.now}, **changes}
    def setup_service(self, weather=None, rc=0):
        client = FakeMQTT(rc)
        forecast = weather if weather is not None else Forecast(0, 10, 1.0, self.now)
        source = SimpleNamespace(get=lambda now: forecast)
        service = IrrigationService(client, source, 'esp32-01', b'test-key')
        return client, service
    def deliver(self, service, body):
        msg = SimpleNamespace(topic='irrig/esp32-01/telemetry', payload=json.dumps(body).encode())
        with patch('predict_service.time.time', return_value=self.now):
            service.on_message(None, None, msg)

    def test_publishes_signed_prediction_and_single_bounded_command(self):
        client, service = self.setup_service()
        self.deliver(service, self.telemetry(ai='wait'))
        self.assertEqual([v[0] for v in client.calls], ['irrig/esp32-01/prediction'])
        self.deliver(service, self.telemetry(ai='irrigate'))
        self.assertEqual([v[0] for v in client.calls],
                         ['irrig/esp32-01/prediction', 'irrig/esp32-01/prediction', 'irrig/esp32-01/cmd'])
        pred = client.calls[1][1]
        self.assertEqual(pred['hmac'], hmac.new(b'test-key',
            f"{pred['advice']}|{pred['soil_2h']:.1f}|{pred['ts']}".encode(), hashlib.sha256).hexdigest())
        self.assertLess(pred['soil_2h'], 30)
        self.deliver(service, self.telemetry())
        self.assertEqual([v[0] for v in client.calls].count('irrig/esp32-01/cmd'), 1)

    def test_signatures_follow_device_clock_when_simulation_lags(self):
        client, service = self.setup_service()
        lagging = self.now - 300          # Wokwi at ~40% speed: ESP32 clock 5 min behind
        self.deliver(service, self.telemetry(ts=lagging, ai='irrigate'))
        pred = client.calls[0][1]
        self.assertEqual(pred['ts'], lagging)
        self.assertEqual(pred['advice'], 'irrigate')   # lag must not block the decision
        self.deliver(service, self.telemetry(ts=lagging, ai='irrigate'))
        self.assertGreater(client.calls[-1][1]['ts'] if client.calls[-1][0].endswith('prediction')
                           else client.calls[-2][1]['ts'], lagging)  # strictly increasing

    def test_demo_rain_flag_forces_skip_and_is_reversible(self):
        import os, tempfile
        flag = os.path.join(tempfile.mkdtemp(), 'force_rain')
        client, service = self.setup_service()
        service.rain_flag = flag
        self.deliver(service, self.telemetry(soil=50))
        self.assertEqual(client.calls[-1][1]['advice'], 'wait')       # real (dry) forecast
        open(flag, 'w').close()
        self.deliver(service, self.telemetry(soil=50, ts=self.now + 1))
        self.assertEqual(client.calls[-1][1]['advice'], 'skip')       # simulated rain
        self.deliver(service, self.telemetry(soil=20, ts=self.now + 2))
        self.assertEqual(client.calls[-1][1]['advice'], 'skip')       # even when very dry
        os.remove(flag)
        self.deliver(service, self.telemetry(soil=50, ts=self.now + 3))
        self.assertEqual(client.calls[-1][1]['advice'], 'wait')       # back to real weather

    def test_demo_rain_flag_works_without_real_weather(self):
        import os, tempfile
        flag = os.path.join(tempfile.mkdtemp(), 'force_rain')
        open(flag, 'w').close()
        client, service = self.setup_service()
        service.weather.get = lambda now: None
        service.rain_flag = flag
        self.deliver(service, self.telemetry(soil=50))
        self.assertEqual(client.calls[-1][1]['advice'], 'skip')

    def test_publishes_decision_details_for_dashboard(self):
        client, service = self.setup_service()
        self.deliver(service, self.telemetry(soil=50))
        info = [p for t, p, q in client.info if t == 'irrig/esp32-01/decision']
        self.assertEqual(len(info), 1)
        d = info[0]
        for field in ('soil', 'soil_2h', 'advice', 'reason', 'rain_mm', 'rain_prob',
                      'et0_mm', 'demo_rain'):
            self.assertIn(field, d)
        self.assertEqual(d['advice'], 'wait')
        self.assertEqual(d['reason'], 'soil_above_threshold')
        self.assertNotIn('hmac', d)                       # informational only, not a control message
        self.assertIs(type(d['demo_rain']), int)          # 0/1 : Telegraf's JSON parser drops booleans

    def test_decision_details_survive_missing_weather(self):
        client, service = self.setup_service()
        service.weather.get = lambda now: None
        self.deliver(service, self.telemetry(soil=50))
        d = [p for t, p, q in client.info if t == 'irrig/esp32-01/decision'][0]
        self.assertEqual(d['reason'], 'weather_unavailable')
        self.assertIsNone(d['rain_mm'])

    def test_rain_publishes_skip_without_command(self):
        client, service = self.setup_service(Forecast(1.0, 80, 1.0, self.now))
        self.deliver(service, self.telemetry())
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][1]['advice'], 'skip')

    def test_unavailable_weather_publishes_wait_without_command(self):
        client, service = self.setup_service()
        service.weather.get = lambda now: None
        self.deliver(service, self.telemetry())
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][1]['advice'], 'wait')

    def test_bad_telemetry_or_other_topic_ignored(self):
        client, service = self.setup_service()
        with patch('predict_service.time.time', return_value=self.now):
            service.on_message(None, None, SimpleNamespace(topic='irrig/other/telemetry', payload=b'{}'))
        self.deliver(service, self.telemetry(soil=float('nan')))
        self.assertEqual(client.calls, [])

    def test_failed_publish_does_not_mark_command_sent(self):
        client, service = self.setup_service(rc=4)
        self.deliver(service, self.telemetry())
        self.assertEqual(len(client.calls), 1)  # no command after failed prediction
        self.assertIsNone(service.engine.last_command_at)

    def test_random_forest_comparator_cannot_change_decision(self):
        client, service = self.setup_service()
        class BadModel:
            def predict(self, frame): return [99.0]
        service.model = (BadModel(), ['soil'])
        self.deliver(service, self.telemetry(ai='irrigate'))
        self.assertEqual(client.calls[0][1]['advice'], 'irrigate')
        self.assertEqual(len(client.calls), 2)

    def test_simulated_model_is_signed_and_identified_as_active_source(self):
        client, service = self.setup_service(Forecast(0, 10, .05, self.now))
        service.engine.predictor = lambda telemetry, weather, now: 29.1
        self.deliver(service, self.telemetry(ai='irrigate'))
        pred = client.calls[0][1]
        self.assertEqual((pred['soil_2h'], pred['advice']), (29.1, 'irrigate'))
        self.assertEqual([v[0] for v in client.calls][-1], 'irrig/esp32-01/cmd')
        info = client.info[-1][1]
        self.assertEqual(info['source'], 'rf_simulated')
        self.assertEqual(info['rf_2h'], 29.1)
        self.assertEqual(pred['hmac'], hmac.new(b'test-key',
            f"{pred['advice']}|{pred['soil_2h']:.1f}|{pred['ts']}".encode(), hashlib.sha256).hexdigest())

    def test_simulated_bundle_contract_and_actual_trained_model(self):
        class FakeModel:
            def predict(self, frame):
                self_cols = list(frame.columns)
                assert self_cols == FEATURES
                return [29.4]
        bundle = {'model': FakeModel(), 'features': FEATURES,
                  'simulation_only': True, 'approved_for_field_control': False}
        predictor = simulated_predictor_from_bundle(bundle)
        value = predictor(self.telemetry(), Forecast(0, 10, .8, self.now), self.now)
        self.assertEqual(value, 29.4)
        for change in ({'simulation_only': False}, {'features': ['soil']},
                       {'approved_for_field_control': True}):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    simulated_predictor_from_bundle({**bundle, **change})
        import joblib
        real_bundle = joblib.load(Path(__file__).resolve().parents[1] / 'simulation-data/model_simulated.joblib')
        actual = simulated_predictor_from_bundle(real_bundle)(self.telemetry(), Forecast(0, 10, 1, self.now), self.now)
        self.assertTrue(0 <= actual <= 100)

    def test_model_failure_cannot_block_weather_decision(self):
        client, service = self.setup_service()
        class BrokenModel:
            def predict(self, frame): raise RuntimeError('model failed')
        service.model = (BrokenModel(), ['soil'])
        self.deliver(service, self.telemetry(ai='irrigate'))
        self.assertEqual([v[0] for v in client.calls],
                         ['irrig/esp32-01/prediction', 'irrig/esp32-01/cmd'])


if __name__ == '__main__':
    unittest.main()
