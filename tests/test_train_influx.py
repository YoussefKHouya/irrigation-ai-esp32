import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from train_influx import (assemble_observations, build_labeled_pairs, fetch_influx,
                          train_candidate, write_training_status)


class InfluxLabelTests(unittest.TestCase):
    def records(self, n=242):
        epoch = 1795626000
        times = pd.date_range('2026-11-25T12:00:00Z', periods=n, freq='30s')
        telemetry = pd.DataFrame({
            '_time': times.astype(str), 'soil': [32 - i / 1000 for i in range(n)],
            'temp': [24] * n, 'hum': [40] * n, 'pump': [0] * n,
            'rain': [0] * n, 'tank': [70] * n,
            'ts': [epoch + i * 30 for i in range(n)],
        })
        decisions = pd.DataFrame({
            '_time': (times + pd.Timedelta(seconds=3)).astype(str),
            'soil': telemetry.soil, 'rain_mm': [0] * n, 'et0_mm': [.4] * n,
        })
        return telemetry, decisions

    def test_exact_mature_two_hour_pair_and_current_forecast_alignment(self):
        telemetry, decisions = self.records()
        observations = assemble_observations(telemetry, decisions)
        pairs = build_labeled_pairs(observations)
        self.assertEqual(len(pairs), 2)
        self.assertAlmostEqual(pairs.iloc[0].soil, 32)
        self.assertAlmostEqual(pairs.iloc[0].target_soil_2h, telemetry.iloc[240].soil)
        self.assertEqual(pairs.iloc[0].rain_mm, 0)
        self.assertEqual(pairs.iloc[0].et0_mm, .4)
        self.assertEqual(pairs.iloc[0].origin, 'influx_wokwi')

    def test_no_lookahead_before_two_hours_or_across_pump_and_manual_jump(self):
        telemetry, decisions = self.records(n=200)
        self.assertTrue(build_labeled_pairs(assemble_observations(telemetry, decisions)).empty)
        telemetry, decisions = self.records()
        telemetry.loc[120, 'pump'] = 1
        self.assertTrue(build_labeled_pairs(assemble_observations(telemetry, decisions)).empty)
        telemetry, decisions = self.records()
        telemetry.loc[120, 'soil'] = 44   # pot dragged; not a soil-dynamics label
        self.assertTrue(build_labeled_pairs(assemble_observations(telemetry, decisions)).empty)

    def test_stale_forecast_or_clock_restart_drops_pairs(self):
        telemetry, decisions = self.records()
        decisions['_time'] = (pd.to_datetime(decisions['_time']) + pd.Timedelta(minutes=5)).astype(str)
        self.assertTrue(build_labeled_pairs(assemble_observations(telemetry, decisions)).empty)
        telemetry, decisions = self.records()
        telemetry.loc[120, 'ts'] = 31  # pre-NTP boot clock
        self.assertTrue(build_labeled_pairs(assemble_observations(telemetry, decisions)).empty)

    def test_cannot_call_unlabeled_or_tiny_wokwi_stream_training(self):
        with self.assertRaisesRegex(ValueError, 'not enough independently labeled'):
            train_candidate(pd.DataFrame(), Path('/dev/null'))

    def test_status_write_explicitly_reports_no_retraining(self):
        status = {'telemetry_points': 94, 'decision_points': 85,
                  'aligned_observations': 80, 'mature_labeled_pairs': 0, 'retrained': False}
        with patch('train_influx.urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.status = 204
            write_training_status('https://example.org', 'test-secret', 'esp32-01', status)
            req = urlopen.call_args.args[0]
        self.assertIn('/api/v2/write?', req.full_url)
        self.assertEqual(req.headers['Authorization'], 'Token test-secret')
        self.assertIn(b'retrained=0i', req.data)
        self.assertIn(b'mature_labeled_pairs=0i', req.data)
        self.assertNotIn(b'test-secret', req.data)

    def test_influx_query_limits_newest_rows_not_oldest(self):
        with patch('train_influx.urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b''
            fetch_influx('https://example.org', 'test-secret')
        self.assertEqual(urlopen.call_count, 2)
        for call in urlopen.call_args_list:
            flux = call.args[0].data.decode()
            self.assertIn('sort(columns:["_time"],desc:true) |> limit(n:20000)', flux)
            self.assertTrue(flux.endswith('|> sort(columns:["_time"])'))

    def test_trainer_can_reach_exact_private_docker_influx_host_only(self):
        with patch('train_influx.urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b''
            fetch_influx('http://influxdb:8086', 'test-secret')
            with self.assertRaisesRegex(ValueError, 'HTTPS'):
                fetch_influx('http://external.example:8086', 'test-secret')

    def test_candidate_training_stays_unpromoted_and_uses_future_session_holdout(self):
        from tempfile import TemporaryDirectory
        from simulate_training_data import FEATURES
        rows = []
        for session in range(3):
            for i in range(210):
                row = dict(zip(FEATURES, [32 + i / 500, 22, 45, 0, .5, 0, 1]))
                row.update(session_id=session, target_soil_2h=29 + i / 500)
                rows.append(row)
        with TemporaryDirectory() as directory:
            result = train_candidate(pd.DataFrame(rows), Path(directory))
            self.assertFalse(result['promoted'])
            self.assertFalse(result['field_validated'])
            self.assertEqual(result['test_sessions'], 1)
            self.assertTrue((Path(directory) / 'model_influx_candidate.joblib').is_file())


if __name__ == '__main__':
    unittest.main()
