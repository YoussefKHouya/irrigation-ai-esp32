"""Boutons de commande du tableau de bord Grafana -> service IA.

Exposé uniquement via le même domaine HTTPS que Grafana (Tailscale Funnel, chemin /ctl).
Autorisation : la session Grafana du navigateur est vérifiée auprès de Grafana
(GET /api/user avec le cookie) ; seul un administrateur Grafana est accepté.
Anti-CSRF : POST uniquement + en-tête Origin obligatoire et égal au domaine du tableau de bord.
Les actions sont en liste blanche, limitées en fréquence et journalisées (topic /control).
"""
import collections
import html
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

DASHBOARD = '/d/irrigation-esp32'
ACTIONS = ('rain_on', 'rain_off', 'pump_on', 'pump_off', 'attack', 'service_pause', 'service_resume')
MIN_INTERVAL_S = 3
ATTACKER_VARS = ('MQTT_HOST', 'MQTT_PORT', 'MQTT_USER', 'MQTT_PASS', 'DEVICE_ID', 'PATH', 'PYTHONUNBUFFERED')


def attacker_env(env):
    """Environnement de l'attaquant : identifiants du broker SEULEMENT (liste blanche).
    La clé HMAC n'est jamais transmise : l'attaque se fait réellement sans elle."""
    return {k: env[k] for k in ATTACKER_VARS if k in env}


def run_attacker():
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'attaque_demo.py')
    proc = subprocess.Popen([sys.executable, '-u', script], env=attacker_env(os.environ),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)

    def pump():   # sortie de l'attaquant -> journal du service (/ctl/logs + docker logs)
        for line in proc.stdout:
            print(line.rstrip('\n'), flush=True)
    threading.Thread(target=pump, daemon=True).start()
    return proc


class LogBuffer:
    """Dernières lignes du journal du service, horodatées, pour /ctl/logs."""
    def __init__(self, maxlen=400):
        self._lines = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def add(self, line):
        with self._lock:
            self._lines.append(f'{time.strftime("%H:%M:%S")} {line}')

    def lines(self):
        with self._lock:
            return list(self._lines)

    def tee(self, stream):
        buf = self
        write_lock = threading.Lock()   # print() depuis plusieurs threads (MQTT, HTTP, attaquant)

        class Tee:
            def __init__(self):
                self.partial = ''
            def write(self, s):
                with write_lock:
                    stream.write(s)
                    self.partial += s
                    *done, self.partial = self.partial.split('\n')
                for line in done:
                    if line.strip():
                        buf.add(line)
                return len(s)
            def flush(self):
                stream.flush()
            def __getattr__(self, name):
                return getattr(stream, name)
        return Tee()


LOG_COLORS = (('[ATTAQUANT]', '#ff9830'), ('>>>', '#ff9830'), ('<<<', '#f2495c'), ('[ALERTE', '#f2495c'),
              ('[CTRL]', '#5794f2'), ('[CMD]', '#5794f2'), ('DEMO', '#b877d9'), ('[DECISION]', '#73bf69'),
              ('BILAN', '#fade2a'))


def render_logs(lines):
    rows = []
    for line in lines:
        color = next((c for k, c in LOG_COLORS if k in line), '#ccccdc')
        rows.append(f'<div style="color:{color}">{html.escape(line)}</div>')
    return ('<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="3">'
            '<title>Journal du service IA</title></head>'
            '<body style="margin:0;padding:8px;background:#111217;font:12px/1.45 monospace;white-space:pre-wrap"'
            ' onload="window.scrollTo(0, document.body.scrollHeight)">'
            + (''.join(rows) or '<div style="color:#888">(aucune ligne pour le moment)</div>')
            + '</body></html>')


def grafana_user_lookup(grafana_url):
    def lookup(cookie):
        req = urllib.request.Request(f'{grafana_url}/api/user', headers={'Cookie': cookie})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)
        except urllib.error.HTTPError:
            return None
    return lookup


class ControlAPI:
    def __init__(self, service, user_lookup, origin, clock=time.time, attack_runner=run_attacker, logs=None):
        self.service, self.user_lookup, self.origin, self.clock = service, user_lookup, origin, clock
        self.last_action = 0.0
        self.attack_runner, self.attack_proc = attack_runner, None
        self.logs = logs

    def _admin(self, headers):
        cookie = headers.get('Cookie') or ''
        if not cookie:
            return None
        try:
            user = self.user_lookup(cookie)
        except Exception as exc:   # Grafana injoignable : on refuse
            print(f'[CTRL] verification de session impossible: {exc}', flush=True)
            return None
        if user and user.get('isGrafanaAdmin') is True and user.get('login'):
            return user['login']
        return None

    @staticmethod
    def _page(status, text):
        body = (f'<!doctype html><meta charset="utf-8"><title>Commande</title>'
                f'<p style="font-family:sans-serif">{text}</p>'
                f'<p><a href="/login">Se connecter</a> · <a href="{DASHBOARD}">Retour au tableau de bord</a></p>')
        return status, {'Content-Type': 'text/html; charset=utf-8'}, body.encode()

    @staticmethod
    def _back(action, result):
        return 303, {'Location': f'{DASHBOARD}?ctl={quote(action)}-{quote(result)}'}, b''

    def handle(self, method, path, headers):
        action = path.split('?')[0].rstrip('/').rsplit('/', 1)[-1]
        if method == 'GET' and action == 'logs' and self.logs is not None:
            # Lecture seule : session admin exigée (le journal n'est pas public).
            if not self._admin(headers):
                return self._page(403, 'Journal réservé à l\'administrateur : connectez-vous dans Grafana.')
            return 200, {'Content-Type': 'text/html; charset=utf-8'}, render_logs(self.logs.lines()).encode()
        if method != 'POST':
            return self._page(405, 'Méthode non autorisée.')
        if action not in ACTIONS:
            return self._page(404, 'Action inconnue.')
        if headers.get('Origin') != self.origin:
            return self._page(403, 'Requête refusée (origine).')
        user = self._admin(headers)
        if not user:
            return self._page(403, 'Commande réservée à l\'administrateur : connectez-vous dans Grafana.')
        now = self.clock()
        if now - self.last_action < MIN_INTERVAL_S:
            return self._back(action, 'trop_rapide')
        self.last_action = now
        if action in ('rain_on', 'rain_off'):
            self.service.set_demo_rain(action == 'rain_on')
            ok, detail = True, 'pluie_simulee_' + ('activee' if action == 'rain_on' else 'desactivee')
        elif action == 'attack':
            if self.attack_proc is not None and self.attack_proc.poll() is None:
                ok, detail = False, 'attaque_en_cours'
            else:
                self.attack_proc = self.attack_runner()
                ok, detail = True, 'attaque_lancee'
        elif action in ('service_pause', 'service_resume'):
            self.service.set_paused(action == 'service_pause')
            ok, detail = True, 'service_en_pause' if action == 'service_pause' else 'service_actif'
        else:
            ok, detail = self.service.manual_command(action)
        result = 'ok' if ok else 'refuse'
        self.service.audit(action, user, result, detail)
        print(f'[CTRL] {user} -> {action} : {result} ({detail})', flush=True)
        return self._back(action, detail)


def serve(api, port=8090):
    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            status, headers, body = api.handle(self.command, self.path, self.headers)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = do_PUT = do_DELETE = _go
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f'[CTRL] boutons Grafana actifs sur :{port} (origine autorisee: {api.origin})', flush=True)
    return server
