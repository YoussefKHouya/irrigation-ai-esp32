"""Source-level compatibility checks only; they do not execute ESP32 firmware."""
from pathlib import Path
import unittest

SKETCH = (Path(__file__).resolve().parents[1] / 'sketch.ino').read_text()

class FirmwareContractTests(unittest.TestCase):
    def test_remote_start_has_independent_safety_gate(self):
        for fragment in (
            'bool remoteSafe =', 'requestReason == "commande_distante"',
            '!raining && tankPct > TANK_START && inWindow()',
            'lastStop == 0 || now - lastStop > COOLDOWN_MS',
            'aiFresh && advice == "irrigate"', 'if (safe && remoteSafe) startPump('):
            self.assertTrue(fragment in SKETCH, f'missing firmware gate: {fragment}')

    def test_signed_advice_expires_quickly_when_service_disappears(self):
        self.assertTrue('AI_TTL_MS = 2UL * 60 * 1000' in SKETCH,
                        'signed cloud advice should expire after two minutes')

    def test_telemetry_never_echoes_expired_ai_as_acknowledgement(self):
        self.assertTrue('doc["ai"]    = aiUpdatedMs != 0 && millis() - aiUpdatedMs < AI_TTL_MS' in SKETCH)

    def test_signed_irrigate_advice_starts_pump_early_with_local_gates(self):
        for fragment in (
            'const float AI_EARLY_MAX = 40.0f;',
            'bool aiEarly = aiFresh && advice == "irrigate" && soilPct < AI_EARLY_MAX;',
            'bool autoStart = !irrigFault && (soilPct < SOIL_LOW || aiEarly) && !raining && tankPct > TANK_START',
            'soilPct < SOIL_LOW ? (advice == "irrigate" ? "auto+IA" : "auto") : "IA_anticipe"'):
            self.assertTrue(fragment in SKETCH, f'missing early-start gate: {fragment}')

    def test_soil_change_publishes_telemetry_immediately(self):
        self.assertTrue('fabsf(soilPct - lastPubSoil) >= SOIL_PUB_DELTA' in SKETCH)
        self.assertTrue('lastPubSoil = soilPct;' in SKETCH)

    def test_pump_without_soil_rise_stops_and_locks_automation(self):
        for fragment in (
            'const unsigned long PUMP_CHECK_MS = 45UL * 1000;',
            'const float PUMP_MIN_RISE = 3.0f;',
            'soilAtStart = soilPct; effectChecked = false;',
            'if (soilPct - soilAtStart < PUMP_MIN_RISE)',
            'why = "pompe_sans_effet"; irrigFault = true;',
            'publishAlert("pump_no_effect"',
            'bool autoStart = !irrigFault && (soilPct < SOIL_LOW || aiEarly)',
            'bool remoteSafe = !remote || (!irrigFault && !raining',
            'bool problem = sensorFault || tankLow || irrigFault;',
            'doc["fault"] = sensorFault || irrigFault;',
            'if (irrigFault) { irrigFault = false;'):
            self.assertTrue(fragment in SKETCH, f'missing no-effect protection: {fragment}')

    def test_demo_serial_command_sets_soil_with_visible_label(self):
        for fragment in (
            'float demoSoil = -1;',                       # -1 = capteur reel
            'void handleSerial()',
            'line.startsWith("sol=")',
            'if (arg == "auto") { demoSoil = -1;',
            'if (v < 0 || v > 100 || !isNumber)',
            'soilPct += constrain(demoSoil - soilPct, -DEMO_STEP, DEMO_STEP);',
            'if (demoSoil < 0 && prevInstant >= 0',          # no anomaly alert in demo
            'doc["demo"]  = demoSoil >= 0;',
            '[DEMO]',
            'handleSerial();'):
            self.assertTrue(fragment in SKETCH, f'missing demo command: {fragment}')

    def test_signed_message_canonical_fields_are_unchanged(self):
        self.assertIn('"%s|%d|%s|%lu", cmd, dur, nonce, (unsigned long)ts', SKETCH)
        self.assertIn('"%s|%.1f|%lu", adv, s2, (unsigned long)ts', SKETCH)

if __name__ == '__main__':unittest.main()
