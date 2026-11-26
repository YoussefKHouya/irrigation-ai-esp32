import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from simulate_training_data import FEATURES, generate_dataset, simulate_two_hours
from train_simulated import split_scenarios, train_and_evaluate


class SimulationDatasetTests(unittest.TestCase):
    def test_same_seed_gives_same_dataset_and_valid_range(self):
        first = generate_dataset(seed=143, scenarios=12, rows_per_scenario=24)
        second = generate_dataset(seed=143, scenarios=12, rows_per_scenario=24)
        pd.testing.assert_frame_equal(first, second)
        self.assertEqual(len(first), 288)
        self.assertTrue(first.soil.between(0, 100).all())
        self.assertTrue(first.target_soil_2h.between(0, 100).all())
        self.assertTrue(first.rain_mm.ge(0).all())
        self.assertTrue(first.et0_mm.ge(0).all())
        self.assertGreater(first.soil.between(30, 40).sum(), 25)
        self.assertNotIn('target_soil_2h', FEATURES)
        self.assertNotIn('scenario_id', FEATURES)

    def test_counterfactual_has_no_pump_and_rain_adds_water(self):
        args = dict(soil=32, temp=25, hum=50, hour=13, et0_mm=0.8,
                    capacity_mm=55, rain_efficiency=0.7, field_capacity=65, drainage=0.07)
        dry = simulate_two_hours(**args, true_rain_mm=0)
        wet = simulate_two_hours(**args, true_rain_mm=2)
        self.assertLess(dry, args['soil'])
        self.assertGreater(wet, dry)
        self.assertGreaterEqual(dry, 0)
        self.assertLessEqual(wet, 100)

    def test_scenario_split_is_disjoint_and_has_real_threshold_crossings(self):
        d = generate_dataset(seed=143, scenarios=40, rows_per_scenario=40)
        tr, te = split_scenarios(d)
        self.assertFalse(set(tr.scenario_id) & set(te.scenario_id))
        self.assertEqual(len(tr) + len(te), len(d))
        near = te.soil.between(30, 40)
        self.assertGreater(int(near.sum()), 50)
        self.assertGreater(int((near & te.target_soil_2h.lt(30)).sum()), 5)

    def test_model_evaluation_uses_only_visible_features(self):
        d = generate_dataset(seed=143, scenarios=40, rows_per_scenario=40)
        model, report = train_and_evaluate(d, trees=24)
        self.assertEqual(report['train_scenarios'] + report['test_scenarios'], 40)
        self.assertGreater(report['threshold_crossings'], 5)
        self.assertGreater(report['persistence_mae'], report['rf_mae'])
        self.assertEqual(list(model.feature_names_in_), FEATURES)


if __name__ == '__main__':
    unittest.main()
