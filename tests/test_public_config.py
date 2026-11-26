"""Public project must require an untracked credential header, never ship live secrets."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PublicConfigTests(unittest.TestCase):
    def test_sketch_has_placeholders_not_real_broker_credentials(self):
        sketch = (ROOT / 'sketch.ino').read_text()
        for name in ('MQTT_HOST', 'MQTT_USER', 'MQTT_PASS', 'HMAC_KEY'):
            self.assertRegex(sketch, rf'const char\*\s+{name}\s*=\s*"CHANGE_ME";')
        for script in ('predict_service.py', 'attaque_demo.py'):
            self.assertIn("os.getenv('MQTT_HOST', 'CHANGE_ME')", (ROOT / script).read_text())

    def test_secret_files_and_runtime_data_are_ignored(self):
        ignore = (ROOT / '.gitignore').read_text()
        for path in ('/secrets.h', '/cloud/.env', '/cloud/secrets.env', '/.venv/',
                     '/training-data/', '/build-output/'):
            self.assertIn(path, ignore)
        self.assertFalse((ROOT / 'cloud/.env').exists())
        self.assertFalse((ROOT / 'cloud/secrets.env').exists())


if __name__ == '__main__':
    unittest.main()
