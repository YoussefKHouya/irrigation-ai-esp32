import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class TrainingEntrypointTests(unittest.TestCase):
    def test_train_entrypoint_uses_cropped_simulated_csv_not_legacy_simulator(self):
        from train import DEFAULT_INPUT, main
        self.assertEqual(DEFAULT_INPUT, Path(__file__).resolve().parents[1] / 'simulation-data/simulated_soil_2h.csv')
        with patch('train.train_file', return_value={'source': 'SIMULATED'}) as training:
            main(['--input', str(DEFAULT_INPUT)])
        self.assertEqual(training.call_args.args[0], DEFAULT_INPUT)


if __name__ == '__main__':
    unittest.main()
