import unittest
from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from train_real import build_examples, chronological_split


class RealDataPreparationTests(unittest.TestCase):
    def sample(self):
        ts = pd.date_range('2025-06-01', periods=18, freq='10min')
        return pd.DataFrame({
            'ts': ts, 'soil_moisture': [35.0] * 12 + [31.0] * 6,
            'weather_temp': [24.0] * 18, 'weather_humidity': [60.0] * 18,
            'weather_rain': [0.0] * 18, 'irrigation_duration_minutes': [0.0] * 18,
        })

    def test_exact_two_hour_target_and_no_future_water(self):
        d = self.sample()
        rows = build_examples(d, sector=1)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows.iloc[0]['soil'], 35)
        self.assertEqual(rows.iloc[0]['target'], 31)
        self.assertEqual(rows.iloc[0]['ts_target'], d.ts.iloc[12])
        d.loc[12, 'irrigation_duration_minutes'] = 1
        self.assertFalse(d.ts.iloc[0] in set(build_examples(d, sector=1).ts))

    def test_future_rain_and_bad_sensor_values_are_excluded(self):
        d = self.sample()
        d.loc[12, 'weather_rain'] = 1.0
        self.assertFalse(d.ts.iloc[0] in set(build_examples(d, sector=1).ts))
        d = self.sample()
        d.loc[0, 'soil_moisture'] = -40
        self.assertFalse(d.ts.iloc[0] in set(build_examples(d, sector=1).ts))
        d = self.sample()
        d.loc[0, 'weather_temp'] = np.nan
        self.assertFalse(d.ts.iloc[0] in set(build_examples(d, sector=1).ts))

    def test_temporal_split_avoids_target_crossing_training_boundary(self):
        d = self.sample()
        rows = build_examples(d, sector=2)
        cutoff = pd.Timestamp('2025-06-01 00:40:00')
        train, test = chronological_split(rows, cutoff)
        self.assertTrue(train.empty)
        self.assertTrue(all(test.ts >= cutoff))
        self.assertTrue(all(test.ts_target > test.ts))


if __name__ == '__main__':
    unittest.main()
