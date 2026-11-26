"""Dashboard must expose local rain wetness separately from forecast rain."""
import json
from pathlib import Path
import unittest


DASHBOARD = Path(__file__).resolve().parents[1] / 'cloud/grafana/dashboards/irrigation.json'


class RainSensorPanelTests(unittest.TestCase):
    def test_local_rain_sensor_panel_uses_telemetry_rain(self):
        dashboard = json.loads(DASHBOARD.read_text())
        panels = [p for p in dashboard['panels'] if p['title'] == 'Capteur pluie (Wokwi)']
        self.assertEqual(len(panels), 1)
        panel = panels[0]
        self.assertEqual(panel['type'], 'gauge')
        self.assertEqual(len(panel['targets']), 1)
        query = panel['targets'][0]['query']
        self.assertIn('r.device == "esp32-01"', query)
        self.assertIn('r._measurement == "telemetry"', query)
        self.assertIn('r._field == "rain"', query)
        self.assertEqual(panel['fieldConfig']['defaults']['min'], 0)
        self.assertEqual(panel['fieldConfig']['defaults']['max'], 10)
        self.assertTrue(any(p['title'] == 'Pluie prévue (2 h)' for p in dashboard['panels']))

    def test_rain_panel_does_not_overlap_others(self):
        panels = json.loads(DASHBOARD.read_text())['panels']
        rain = next(p for p in panels if p['title'] == 'Capteur pluie (Wokwi)')
        a = rain['gridPos']
        for panel in panels:
            if panel is rain:
                continue
            b = panel['gridPos']
            overlaps = (a['x'] < b['x'] + b['w'] and b['x'] < a['x'] + a['w']
                        and a['y'] < b['y'] + b['h'] and b['y'] < a['y'] + a['h'])
            self.assertFalse(overlaps, panel['title'])


if __name__ == '__main__':
    unittest.main()
