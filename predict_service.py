"""Weather-aware irrigation service. Open-Meteo -> signed MQTT advice/command.

AI_MODE=simulation explicitly enables a SIMULATION-TRAINED Random Forest for
two-hour advice; it is not a calibrated farm model. ESP32 safety gates stay
authoritative. Default coordinates are a Casablanca DEMO location.
"""
import json
import math
import os
import time

from weather_decision import DecisionEngine, Forecast, WeatherClient, sign_command, sign_prediction

# DEMO : prévision de pluie simulée (scénario 2). Tant que ce fichier existe, la vraie
# prévision Open-Meteo est remplacée par 5 mm / 90 %. Volontairement LOCAL au service
# (pas un topic MQTT) : personne sur le broker ne peut déclencher une "fausse pluie".
DEMO_RAIN_MM, DEMO_RAIN_PROB = 5.0, 90.0
MANUAL_PUMP_S = 30          # durée d'une commande "pompe ON" envoyée depuis Grafana
TELEMETRY_MAX_AGE_S = 60    # au-delà, l'ESP32 est considéré hors ligne
SIM_FEATURES = ['soil', 'temp', 'hum', 'rain_mm', 'et0_mm', 'hour_sin', 'hour_cos']


def simulated_predictor_from_bundle(bundle):
    """Map only decision-time observations into the explicitly simulated RF."""
    if (not isinstance(bundle, dict) or bundle.get('simulation_only') is not True
            or bundle.get('approved_for_field_control') is not False
            or bundle.get('features') != SIM_FEATURES
            or not hasattr(bundle.get('model'), 'predict')):
        raise ValueError('expected an unapproved simulation-only RF with exact live feature contract')
    import pandas as pd
    model = bundle['model']

    def predict(telemetry, weather, now):
        hour = time.gmtime(now)
        fraction = hour.tm_hour + hour.tm_min / 60 + hour.tm_sec / 3600
        values = {'soil': telemetry['soil'], 'temp': telemetry['temp'], 'hum': telemetry['hum'],
                  'rain_mm': weather.rain_mm, 'et0_mm': weather.et0_mm,
                  'hour_sin': math.sin(2 * math.pi * fraction / 24),
                  'hour_cos': math.cos(2 * math.pi * fraction / 24)}
        frame = pd.DataFrame([[values[f] for f in SIM_FEATURES]], columns=SIM_FEATURES)
        return float(model.predict(frame)[0])
    return predict


class IrrigationService:
    def __init__(self, client, weather, device, key, model=None, rain_flag=None, pause_flag=None, predictor=None):
        if not key:
            raise ValueError('HMAC_KEY is required')
        self.client, self.weather, self.device, self.key = client, weather, device, key
        self.engine = DecisionEngine(predictor=predictor)
        self.model = model  # (estimator, ordered feature names), comparison only
        self.last_sign_ts = 0
        self.rain_flag = rain_flag
        self._demo_rain_on = False
        self.clock = lambda: time.time()   # résolu à l'appel (les tests remplacent time.time)
        self.last_device_ts = None   # horloge de l'ESP32 (dernière télémétrie)
        self.last_rx = 0
        # Pause (bouton Grafana) : laisse la place à un service lancé en local avec la même clé.
        # Persistée dans un fichier pour survivre à un redémarrage du conteneur.
        self.pause_flag = pause_flag

    @property
    def paused(self):
        return bool(self.pause_flag) and os.path.exists(self.pause_flag)

    def set_paused(self, on):
        if not self.pause_flag:
            raise ValueError('pause disabled')
        if on:
            open(self.pause_flag, 'a').close()
        elif os.path.exists(self.pause_flag):
            os.remove(self.pause_flag)
        self.publish_state()
        print('[SERVICE] EN PAUSE : plus aucun conseil ni commande automatique (mode local possible)'
              if on else '[SERVICE] ACTIF : reprise des conseils IA', flush=True)

    def publish_state(self):
        self.client.publish(f'irrig/{self.device}/service',
                            json.dumps({'paused': int(self.paused)}, separators=(',', ':')), qos=1)

    # ---- Commandes opérateur (tableau de bord Grafana, compte admin) ----
    def set_demo_rain(self, on):
        if not self.rain_flag:
            raise ValueError('demo rain disabled')
        if on:
            open(self.rain_flag, 'a').close()
        elif os.path.exists(self.rain_flag):
            os.remove(self.rain_flag)

    def manual_command(self, cmd):
        """Commande signée pompe_on / pump_off. Le firmware garde le dernier mot :
        pump_on n'est accepté que si ses propres protections l'autorisent."""
        if self.last_device_ts is None or self.clock() - self.last_rx > TELEMETRY_MAX_AGE_S:
            return False, 'esp32_hors_ligne'
        dur = MANUAL_PUMP_S if cmd == 'pump_on' else 0
        # Horloge de l'ESP32 (Wokwi est plus lent que le temps réel) ; le nonce aléatoire
        # rend chaque commande unique pour l'anti-rejeu du firmware.
        command = sign_command(cmd, dur, self.last_device_ts, self.key)
        published = self.client.publish(f'irrig/{self.device}/cmd',
                                        json.dumps(command, separators=(',', ':')), qos=1)
        if published.rc != 0:
            return False, 'publication_echouee'
        print(f'[CTRL] commande signee {cmd} dur={dur}s envoyee', flush=True)
        return True, 'envoyee'

    def audit(self, action, user, result, detail):
        self.client.publish(f'irrig/{self.device}/control', json.dumps(
            {'action': action, 'user': user, 'result': result, 'detail': detail},
            separators=(',', ':')), qos=1)

    def _apply_demo_rain(self, forecast, now):
        active = bool(self.rain_flag) and os.path.exists(self.rain_flag)
        if active != self._demo_rain_on:
            self._demo_rain_on = active
            print(f'[WEATHER] DEMO pluie simulee ACTIVEE ({DEMO_RAIN_MM} mm, {DEMO_RAIN_PROB:.0f} %)'
                  if active else '[WEATHER] DEMO pluie simulee desactivee : retour a Open-Meteo',
                  flush=True)
        if not active:
            return forecast
        return Forecast(DEMO_RAIN_MM, DEMO_RAIN_PROB, forecast.et0_mm if forecast else 0.0,
                        now, forecast.temp_c if forecast else None)

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            topic = f'irrig/{self.device}/telemetry'
            client.subscribe(topic, qos=1)
            print(f'[MQTT] subscribed to {topic}', flush=True)
            if self.pause_flag:
                self.publish_state()
                if self.paused:
                    print('[SERVICE] demarre EN PAUSE (bouton Grafana "Reprendre" pour reactiver)', flush=True)
        else:
            print(f'[MQTT] connection refused: {reason_code}', flush=True)

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        print(f'[MQTT] disconnected: {reason_code}', flush=True)

    def _compare_model(self, t, baseline, now):
        if not self.model:
            return None
        model, features = self.model
        hour = time.gmtime(now).tm_hour
        h = self.engine.history
        delta = t['soil'] - h[0][1] if h and now - h[0][0] >= 300 else 0.0
        values = {'soil': t['soil'], 'temp': t['temp'], 'hum': t['hum'],
                  'light': t['light'], 'rain': t['rain'], 'pump': t['pump'],
                  'hour_sin': math.sin(2 * math.pi * hour / 24),
                  'hour_cos': math.cos(2 * math.pi * hour / 24), 'soil_delta': delta}
        try:
            import pandas as pd
            frame = pd.DataFrame([[values[f] for f in features]], columns=features)
            candidate = float(model.predict(frame)[0])
            print(f'[MODEL] RF comparison={candidate:.1f}% rules={baseline:.1f}% (RF not used for control)', flush=True)
            return candidate
        except Exception as exc:  # comparison-only model must not stop control loop
            print(f'[MODEL] comparison unavailable: {exc}', flush=True)
            return None

    def on_message(self, client, userdata, msg):
        if msg.topic != f'irrig/{self.device}/telemetry' or len(msg.payload) > 2048:
            return
        try:
            t = json.loads(msg.payload)
            if not isinstance(t, dict):
                raise ValueError('telemetry must be object')
            now = int(self.clock())
            if self.paused:
                # Rien n'est publié ; on garde seulement l'horloge de l'ESP32 pour les boutons pompe.
                device_ts = t.get('ts')
                if isinstance(device_ts, int) and device_ts >= 1700000000:
                    self.last_device_ts, self.last_rx = device_ts, now
                return
            forecast = self._apply_demo_rain(self.weather.get(now), now)
            result = self.engine.decide(t, forecast, now)
        except (ValueError, TypeError, KeyError) as exc:
            print(f'[TELEMETRY] rejected: {exc}', flush=True)
            return
        rf_2h = (result.soil_2h if result.source == 'rf_simulated'
                 else self._compare_model(t, result.soil_2h, now))
        # Sign in the ESP32's clock domain: Wokwi often runs slower than real time,
        # so its NTP clock lags the Pi and Pi timestamps would be rejected as stale.
        # Strictly increasing so the firmware's anti-replay (ts > last) still holds.
        device_ts = t.get('ts')
        if not isinstance(device_ts, int) or device_ts < 1700000000:
            device_ts = now
        self.last_device_ts, self.last_rx = device_ts, now
        sign_ts = max(device_ts, self.last_sign_ts + 1)
        self.last_sign_ts = sign_ts
        prediction = sign_prediction(result.advice, result.soil_2h, sign_ts, self.key)
        result_info = self.client.publish(f'irrig/{self.device}/prediction',
                                         json.dumps(prediction, separators=(',', ':')), qos=1)
        if result_info.rc != 0:
            print(f'[MQTT] prediction publish failed rc={result_info.rc}', flush=True)
            return
        print(f'[DECISION]{" [DEMO PLUIE]" if self._demo_rain_on else ""} '
              f'soil={t["soil"]:.1f}% forecast_2h={result.soil_2h:.1f}% '
              f'rain={forecast.rain_mm if forecast else "unavailable"}mm '
              f'temp_2h={forecast.temp_c if forecast and forecast.temp_c is not None else "unavailable"}C '
              f'advice={result.advice} reason={result.reason} source={result.source}', flush=True)
        # Détail de la décision pour le tableau de bord (Grafana). Purement informatif :
        # l'ESP32 n'est pas abonné à ce topic, il ne peut donc rien piloter.
        info = {'soil': t['soil'], 'soil_2h': round(result.soil_2h, 1), 'advice': result.advice,
                'source': result.source,
                'reason': result.reason, 'demo_rain': int(self._demo_rain_on),  # 0/1 (Telegraf ignore les booléens)
                'rain_mm': round(forecast.rain_mm, 2) if forecast else None,
                'rain_prob': forecast.rain_probability if forecast else None,
                'et0_mm': round(forecast.et0_mm, 3) if forecast else None,
                'temp_c': round(forecast.temp_c, 1) if forecast and forecast.temp_c is not None else None,
                'rf_2h': round(rf_2h, 1) if rf_2h is not None else None}
        self.client.publish(f'irrig/{self.device}/decision', json.dumps(info, separators=(',', ':')), qos=0)
        if result.command:
            if t.get('ai') != 'irrigate':
                print('[CMD] waiting for ESP32 to acknowledge signed irrigate advice', flush=True)
                return
            command = sign_command(result.command['cmd'], result.command['dur'], sign_ts, self.key)
            published = self.client.publish(f'irrig/{self.device}/cmd',
                                            json.dumps(command, separators=(',', ':')), qos=1)
            if published.rc == 0:
                self.engine.command_published(now)
                print(f'[CMD] signed pump_on duration={command["dur"]}s reason={result.reason}', flush=True)
            else:
                print(f'[CMD] publish failed rc={published.rc}', flush=True)


def main():
    import joblib
    import paho.mqtt.client as mqtt

    host = os.getenv('MQTT_HOST', 'CHANGE_ME')
    port = int(os.getenv('MQTT_PORT', '8883'))
    user, password = os.getenv('MQTT_USER', ''), os.getenv('MQTT_PASS', '')
    device = os.getenv('DEVICE_ID', 'esp32-01')
    key = os.getenv('HMAC_KEY', '').encode()
    if not user or not password or not key:
        raise SystemExit('MQTT_USER, MQTT_PASS and HMAC_KEY must be configured')
    lat = float(os.getenv('WEATHER_LAT', '33.59'))
    lon = float(os.getenv('WEATHER_LON', '-7.62'))
    weather = WeatherClient(lat, lon)
    mode = os.getenv('AI_MODE', 'rules')
    if mode not in ('rules', 'simulation'):
        raise SystemExit('AI_MODE must be rules or simulation')
    model, predictor = None, None
    if mode == 'simulation':
        # joblib is pickle-based: only load our verified, trusted bundled model.
        path = os.getenv('SIM_MODEL_PATH', 'simulation-data/model_simulated.joblib')
        predictor = simulated_predictor_from_bundle(joblib.load(path))
    else:
        model_path = os.getenv('MODEL_PATH', 'model.joblib')
        if os.path.isfile(model_path):
            bundle = joblib.load(model_path)
            model = (bundle['model'], bundle['features'])
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    rain_flag = os.getenv('DEMO_RAIN_FILE', 'force_rain')
    service = IrrigationService(client, weather, device, key, model, rain_flag,
                                os.getenv('PAUSE_FILE'), predictor=predictor)
    client.on_connect, client.on_disconnect = service.on_connect, service.on_disconnect
    client.on_message = service.on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.username_pw_set(user, password)
    client.tls_set()
    print(f'[START] broker={host}:{port} device={device} weather=({lat},{lon}) '
          f'AI_MODE={mode} RF_comparison={model is not None} demo_rain_file={rain_flag}', flush=True)
    origin = os.getenv('CONTROL_ORIGIN')
    if origin:
        import sys
        from control_api import ControlAPI, LogBuffer, grafana_user_lookup, serve
        logs = LogBuffer()
        sys.stdout = logs.tee(sys.stdout)          # tout print() alimente aussi /ctl/logs
        serve(ControlAPI(service, grafana_user_lookup(os.getenv('GRAFANA_URL', 'http://grafana:3000')),
                         origin, logs=logs))
    while True:
        try:
            client.connect(host, port, keepalive=30)
            break
        except (OSError, TimeoutError) as exc:
            print(f'[MQTT] connect failed: {exc}; retrying in 5s', flush=True)
            time.sleep(5)
    client.loop_forever()


if __name__ == '__main__':
    main()
