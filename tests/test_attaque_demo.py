import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import attaque_demo as A


class FakeClient:
    def __init__(self):
        self.sent = []
    def publish(self, topic, payload, qos=0):
        self.sent.append((topic, payload))


class AttackTests(unittest.TestCase):
    now = 1795626000

    def test_attacker_never_reads_the_hmac_key(self):
        src = (Path(A.__file__)).read_text()
        self.assertNotIn("HMAC_KEY'", src)
        self.assertNotIn('HMAC_KEY"', src)

    def test_forged_messages_fail_real_signature_check(self):
        real_key = b'any-real-key'
        cmd = A.forged_command(self.now)
        msg = f"{cmd['cmd']}|{cmd['dur']}|{cmd['nonce']}|{cmd['ts']}".encode()
        self.assertNotEqual(cmd['hmac'], hmac.new(real_key, msg, hashlib.sha256).hexdigest())
        self.assertEqual(len(cmd['hmac']), 64)               # well-formed, just wrong
        self.assertTrue(8 <= len(cmd['nonce']) <= 32)       # passes field validation
        pred = A.forged_prediction(self.now)
        self.assertEqual(pred['advice'], 'irrigate')
        msg = f"{pred['advice']}|{pred['soil_2h']:.1f}|{pred['ts']}".encode()
        self.assertNotEqual(pred['hmac'], hmac.new(real_key, msg, hashlib.sha256).hexdigest())

    def test_plan_covers_each_firmware_rejection(self):
        client = FakeClient()
        captured = b'{"soil_2h":40.0,"advice":"wait","ts":1795626000,"hmac":"ab"}'
        A.run_attacks(client, 'esp32-01', captured, self.now, pause=lambda s: None, log=lambda *a: None)
        topics = [t for t, _ in client.sent]
        cmd_t, pred_t = 'irrig/esp32-01/cmd', 'irrig/esp32-01/prediction'
        self.assertIn(pred_t, topics)
        self.assertIn(captured, [p for t, p in client.sent if t == pred_t])   # exact replay
        payloads = [p for _, p in client.sent]
        self.assertTrue(any(len(p) > 400 for p in payloads))               # msg_oversize
        bad = [p for p in payloads if not A._is_json(p)]
        self.assertTrue(bad)                                                 # bad_json
        self.assertGreater(topics.count(cmd_t), 10)                          # rate limit = 10/min
        unsigned = [json.loads(p) for t, p in client.sent if t == cmd_t and A._is_json(p)
                    and 'hmac' not in json.loads(p)]
        self.assertTrue(unsigned)                                            # cmd_bad_fields

    def test_replay_skipped_cleanly_without_capture(self):
        client = FakeClient()
        A.run_attacks(client, 'esp32-01', None, self.now, pause=lambda s: None, log=lambda *a: None)
        self.assertTrue(client.sent)


if __name__ == '__main__':
    unittest.main()
