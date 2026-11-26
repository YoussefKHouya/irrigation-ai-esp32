import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from control_api import ControlAPI
from predict_service import IrrigationService
from weather_decision import Forecast
import hmac, hashlib

KEY = b'test-key'
ORIGIN = 'https://demo.example:8443'


class FakeMQTT:
    def __init__(self):
        self.calls = []
    def publish(self, topic, payload, qos=0):
        self.calls.append((topic, json.loads(payload), qos))
        return SimpleNamespace(rc=0)


class FakeWeather:
    def get(self, now):
        return Forecast(0.0, 0.0, 0.1, now, 20.0)


def users(cookie):
    """Simule GET /api/user de Grafana selon le cookie de session."""
    return {'sess=admin': {'login': 'admin', 'isGrafanaAdmin': True},
            'sess=viewer': {'login': 'prof', 'isGrafanaAdmin': False}}.get(cookie)


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.flag = os.path.join(self.tmp, 'force_rain')
        self.client = FakeMQTT()
        self.service = IrrigationService(self.client, FakeWeather(), 'esp32-01', KEY, rain_flag=self.flag)
        self.now = [1_800_000_000]
        self.service.clock = lambda: self.now[0]
        self.api = ControlAPI(self.service, users, ORIGIN, clock=lambda: self.now[0])

    def telemetry_seen(self, ts=1_799_999_990):
        body = {'soil': 50, 'temp': 24, 'hum': 40, 'light': 24, 'rain': 0, 'tank': 65, 'pump': 0,
                'fault': False, 'ai': 'wait', 'ts': ts}
        self.service.on_message(None, None, SimpleNamespace(topic='irrig/esp32-01/telemetry',
                                                            payload=json.dumps(body).encode()))
        self.client.calls.clear()

    def post(self, path, cookie='sess=admin', origin=ORIGIN):
        headers = {'Cookie': cookie} if cookie else {}
        if origin:
            headers['Origin'] = origin
        return self.api.handle('POST', path, headers)

    def cmds(self):
        return [p for t, p, q in self.client.calls if t.endswith('/cmd')]

    def audit(self):
        return [p for t, p, q in self.client.calls if t.endswith('/control')]

    def test_anonymous_and_non_admin_are_refused(self):
        self.telemetry_seen()
        for cookie in (None, 'sess=viewer', 'sess=forged'):
            status, _, _ = self.post('/ctl/pump_off', cookie=cookie)
            self.assertEqual(status, 403)
        self.assertEqual(self.cmds(), [])

    def test_cross_site_or_missing_origin_refused(self):
        self.telemetry_seen()
        self.assertEqual(self.post('/ctl/pump_off', origin='https://evil.example')[0], 403)
        self.assertEqual(self.post('/ctl/pump_off', origin=None)[0], 403)
        self.assertEqual(self.cmds(), [])

    def test_get_and_unknown_actions_refused(self):
        self.assertEqual(self.api.handle('GET', '/ctl/rain_on', {'Cookie': 'sess=admin', 'Origin': ORIGIN})[0], 405)
        self.assertEqual(self.post('/ctl/open_valve')[0], 404)
        self.assertFalse(os.path.exists(self.flag))

    def test_rain_toggle_is_reversible_and_audited(self):
        status, headers, _ = self.post('/ctl/rain_on')
        self.assertEqual(status, 303)
        self.assertTrue(headers['Location'].startswith('/d/irrigation-esp32'))
        self.assertTrue(os.path.exists(self.flag))
        self.now[0] += 10
        self.post('/rain_off')                     # fonctionne aussi si le préfixe /ctl est retiré
        self.assertFalse(os.path.exists(self.flag))
        self.assertEqual([a['action'] for a in self.audit()], ['rain_on', 'rain_off'])
        self.assertEqual(self.audit()[0]['user'], 'admin')

    def test_pump_commands_are_signed_in_device_clock(self):
        self.telemetry_seen(ts=1_799_999_000)      # horloge Wokwi en retard
        self.post('/ctl/pump_on')
        self.now[0] += 10
        self.post('/ctl/pump_off')
        on, off = self.cmds()
        self.assertEqual((on['cmd'], on['dur']), ('pump_on', 30))
        self.assertEqual((off['cmd'], off['dur']), ('pump_off', 0))
        for c in (on, off):
            self.assertEqual(c['ts'], 1_799_999_000)
            msg = f"{c['cmd']}|{c['dur']}|{c['nonce']}|{c['ts']}".encode()
            self.assertEqual(c['hmac'], hmac.new(KEY, msg, hashlib.sha256).hexdigest())
        self.assertNotEqual(on['nonce'], off['nonce'])

    def test_pump_refused_without_recent_telemetry(self):
        status, headers, _ = self.post('/ctl/pump_off')
        self.assertEqual(status, 303)
        self.assertIn('esp32_hors_ligne', headers['Location'])
        self.assertEqual(self.cmds(), [])
        self.assertEqual(self.audit()[-1]['result'], 'refuse')

    def test_actions_are_rate_limited(self):
        self.telemetry_seen()
        self.post('/ctl/pump_off')
        status, headers, _ = self.post('/ctl/pump_off')    # même seconde
        self.assertIn('trop_rapide', headers['Location'])
        self.assertEqual(len(self.cmds()), 1)

    def test_attack_button_runs_attacker_without_hmac_key_once_at_a_time(self):
        from control_api import attacker_env
        started = []
        class Proc:
            def __init__(self): self.done = None
            def poll(self): return self.done
        def runner():
            p = Proc(); started.append(p); return p
        api = ControlAPI(self.service, users, ORIGIN, clock=lambda: self.now[0], attack_runner=runner)
        h = {'Cookie': 'sess=admin', 'Origin': ORIGIN}
        self.assertIn('attaque_lancee', api.handle('POST', '/ctl/attack', h)[1]['Location'])
        self.now[0] += 10
        self.assertIn('attaque_en_cours', api.handle('POST', '/ctl/attack', h)[1]['Location'])
        started[0].done = 0
        self.now[0] += 10
        self.assertIn('attaque_lancee', api.handle('POST', '/ctl/attack', h)[1]['Location'])
        self.assertEqual(len(started), 2)
        self.assertEqual(api.handle('POST', '/ctl/attack', {'Origin': ORIGIN})[0], 403)  # anonyme
        env = attacker_env({'MQTT_HOST': 'h', 'MQTT_USER': 'u', 'MQTT_PASS': 'p', 'DEVICE_ID': 'd',
                            'HMAC_KEY': 'secret', 'PATH': '/usr/bin'})
        self.assertNotIn('HMAC_KEY', env)
        self.assertNotIn('secret', env.values())
        self.assertEqual(env['MQTT_USER'], 'u')

    def test_logs_endpoint_admin_only_and_escaped(self):
        from control_api import LogBuffer
        logs = LogBuffer(maxlen=3)
        for line in ('[DECISION] a', '[CTRL] b', '<script>alert(1)</script>', '[ATTAQUANT] d'):
            logs.add(line)
        api = ControlAPI(self.service, users, ORIGIN, clock=lambda: self.now[0], logs=logs)
        self.assertEqual(api.handle('GET', '/ctl/logs', {})[0], 403)
        self.assertEqual(api.handle('GET', '/ctl/logs', {'Cookie': 'sess=viewer'})[0], 403)
        status, headers, body = api.handle('GET', '/ctl/logs', {'Cookie': 'sess=admin'})
        self.assertEqual(status, 200)
        html = body.decode()
        self.assertNotIn('[DECISION] a', html)                 # tampon circulaire : 3 dernières lignes
        self.assertIn('[ATTAQUANT] d', html)
        self.assertNotIn('<script>alert(1)', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('http-equiv="refresh"', html)
        self.assertEqual(api.handle('POST', '/ctl/logs', {'Cookie': 'sess=admin', 'Origin': ORIGIN})[0], 404)

    def test_log_buffer_tees_stdout_lines(self):
        import io
        from control_api import LogBuffer
        sink = io.StringIO()
        logs = LogBuffer(maxlen=10)
        tee = logs.tee(sink)
        tee.write('ligne 1\nligne ')
        tee.write('2\n')
        self.assertEqual(sink.getvalue(), 'ligne 1\nligne 2\n')
        self.assertEqual([l.split(' ', 1)[1] for l in logs.lines()], ['ligne 1', 'ligne 2'])

    def test_pause_stops_advice_and_persists_until_resume(self):
        pause_file = os.path.join(self.tmp, 'paused')
        svc = IrrigationService(self.client, FakeWeather(), 'esp32-01', KEY, rain_flag=self.flag,
                                pause_flag=pause_file)
        svc.clock = lambda: self.now[0]
        api = ControlAPI(svc, users, ORIGIN, clock=lambda: self.now[0])
        body = {'soil': 25, 'temp': 24, 'hum': 40, 'light': 24, 'rain': 0, 'tank': 65, 'pump': 0,
                'fault': False, 'ai': 'irrigate', 'ts': 1_799_999_990}
        msg = SimpleNamespace(topic='irrig/esp32-01/telemetry', payload=json.dumps(body).encode())
        h = {'Cookie': 'sess=admin', 'Origin': ORIGIN}
        self.assertIn('service_en_pause', api.handle('POST', '/ctl/service_pause', h)[1]['Location'])
        self.assertTrue(os.path.exists(pause_file))
        self.client.calls.clear()
        svc.on_message(None, None, msg)
        topics = [t for t, p, q in self.client.calls]
        for kind in ('/prediction', '/decision', '/cmd'):
            self.assertFalse(any(t.endswith(kind) for t in topics), kind)
        # un service redémarré relit l'état : toujours en pause
        svc2 = IrrigationService(FakeMQTT(), FakeWeather(), 'esp32-01', KEY, pause_flag=pause_file)
        self.assertTrue(svc2.paused)
        self.now[0] += 10
        self.assertIn('service_actif', api.handle('POST', '/ctl/service_resume', h)[1]['Location'])
        self.assertFalse(os.path.exists(pause_file))
        self.client.calls.clear()
        svc.on_message(None, None, msg)
        self.assertTrue(any(t.endswith('/prediction') for t, p, q in self.client.calls))
        states = [p['paused'] for t, p, q in self.client.calls if t.endswith('/service')]
        self.assertEqual(api.handle('POST', '/ctl/service_pause', {'Origin': ORIGIN})[0], 403)

    def test_service_state_is_published(self):
        pause_file = os.path.join(self.tmp, 'paused')
        svc = IrrigationService(self.client, FakeWeather(), 'esp32-01', KEY, pause_flag=pause_file)
        svc.set_paused(True)
        svc.set_paused(False)
        states = [p['paused'] for t, p, q in self.client.calls if t == 'irrig/esp32-01/service']
        self.assertEqual(states, [1, 0])

    def test_grafana_lookup_failure_denies(self):
        def broken(cookie):
            raise OSError('grafana down')
        api = ControlAPI(self.service, broken, ORIGIN)
        self.assertEqual(api.handle('POST', '/ctl/rain_on', {'Cookie': 'sess=admin', 'Origin': ORIGIN})[0], 403)
        self.assertFalse(os.path.exists(self.flag))


if __name__ == '__main__':
    unittest.main()
