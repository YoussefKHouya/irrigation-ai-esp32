"""Deployment and dashboard must disclose which model supplies advice."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CloudModelWiringTests(unittest.TestCase):
    def test_simulation_mode_and_model_are_deployed_but_trainer_separate(self):
        compose = (ROOT / 'cloud/docker-compose.yml').read_text()
        dockerfile = (ROOT / 'cloud/Dockerfile.service').read_text()
        self.assertIn('AI_MODE: simulation', compose)
        self.assertIn('SIM_MODEL_PATH: /app/simulation-data/model_simulated.joblib', compose)
        self.assertIn('COPY simulation-data/model_simulated.joblib', dockerfile)
        self.assertIn('trainer:', compose)
        self.assertIn('INFLUX_READ_TOKEN: ${INFLUX_READ_TOKEN}', compose)
        self.assertIn('train_influx.py', dockerfile)
        self.assertIn('sleep 300; done', compose)  # refresh teacher-facing counts every ~5 min
        self.assertNotIn('sleep 1800; done', compose)

    def test_dashboard_separates_model_source_and_labeled_retraining(self):
        dashboard = json.loads((ROOT / 'cloud/grafana/dashboards/irrigation.json').read_text())
        panels = dashboard['panels']
        decisions = next(p for p in panels if p['title'] == 'Historique des décisions IA')
        self.assertIn('"source"', decisions['targets'][0]['query'])
        pairs = next(p for p in panels if p['title'] == 'Paires Wokwi étiquetées (2 h)')
        self.assertIn('training_status', pairs['targets'][0]['query'])
        self.assertIn('mature_labeled_pairs', pairs['targets'][0]['query'])
        self.assertIn('PAS une validation terrain', pairs['description'])

    def test_telegraf_persists_source_string(self):
        config = (ROOT / 'cloud/telegraf/telegraf.conf').read_text()
        self.assertIn('"source"', config)


if __name__ == '__main__':
    unittest.main()
