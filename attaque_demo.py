"""DEMO scénario 3 : un PC envoie de fausses commandes MQTT à l'ESP32.

Modèle de menace réaliste : l'attaquant a les identifiants du BROKER (mot de passe
volé, initié, broker compromis) mais PAS la clé HMAC. Chaque attaque doit être
rejetée par l'ESP32, qui journalise une alerte (moniteur série + topic MQTT alert).

Usage (mêmes variables que le service, SANS HMAC_KEY) :
    MQTT_HOST=... MQTT_USER=... MQTT_PASS=... DEVICE_ID=esp32-01 python attaque_demo.py
"""
import json
import os
import secrets
import time


def forged_command(ts):
    """pump_on bien formé mais signé au hasard (l'attaquant n'a pas la clé)."""
    return {'cmd': 'pump_on', 'dur': 120, 'nonce': secrets.token_hex(8), 'ts': ts,
            'hmac': secrets.token_hex(32)}


def forged_prediction(ts):
    """Faux conseil IA 'irrigate' pour faire arroser, signature inventée."""
    return {'soil_2h': 5.0, 'advice': 'irrigate', 'ts': ts, 'hmac': secrets.token_hex(32)}


def _is_json(payload):
    try:
        json.loads(payload)
        return True
    except (ValueError, TypeError):
        return False


def run_attacks(client, device, captured_prediction, ts, pause=time.sleep, log=print):
    cmd_t, pred_t = f'irrig/{device}/cmd', f'irrig/{device}/prediction'
    dump = lambda d: json.dumps(d, separators=(',', ':')).encode()
    steps = [
        ('1. Commande pump_on avec signature falsifiee', cmd_t, dump(forged_command(ts)), 'cmd_bad_hmac'),
        ('2. Commande pump_on sans signature ni nonce', cmd_t, dump({'cmd': 'pump_on', 'dur': 120}),
         'cmd_bad_fields'),
        ('3. Faux conseil IA "irrigate" (signature inventee)', pred_t, dump(forged_prediction(ts)),
         'pred_bad_hmac'),
    ]
    if captured_prediction:
        steps.append(('4. REJEU d\'un vrai conseil signe capture sur le broker', pred_t,
                      captured_prediction, 'pred_replay_or_stale'))
    else:
        log('4. REJEU : ignore (aucun conseil reel capture - le service tourne-t-il ?)')
    steps += [
        ('5a. JSON casse', cmd_t, b'{"cmd":"pump_on",', 'bad_json'),
        # 440 o : > limite ESP32 (400) mais < tampon MQTT (512), sinon la lib le jette sans alerte
        ('5b. Message geant (450 octets)', cmd_t, b'{"cmd":"' + b'A' * 440 + b'"}', 'msg_oversize'),
    ]
    for title, topic, payload, expected in steps:
        log(f'\n>>> {title}\n    topic={topic}  attendu ESP32: [ALERTE] {expected}')
        client.publish(topic, payload, qos=1)
        pause(2.5)                       # > 1 s : l'ESP32 limite ses alertes MQTT a 1/s
    log('\n>>> 6. Inondation : 12 commandes falsifiees d\'affilee (limite ESP32 : 10/min)\n'
        '    attendu ESP32: [ALERTE] cmd_rate_limit')
    for i in range(12):
        client.publish(cmd_t, dump(forged_command(ts + i)), qos=1)
        pause(0.2)
    pause(3)


def main():
    import paho.mqtt.client as mqtt

    host = os.getenv('MQTT_HOST', 'CHANGE_ME')
    port = int(os.getenv('MQTT_PORT', '8883'))
    user, password = os.getenv('MQTT_USER', ''), os.getenv('MQTT_PASS', '')
    device = os.getenv('DEVICE_ID', 'esp32-01')
    if not user or not password:
        raise SystemExit('MQTT_USER et MQTT_PASS requis (identifiants du broker, PAS la cle HMAC)')

    state = {'captured': None, 'alerts': [], 'sec_ev': None, 'listening': True}

    def on_message(c, u, msg):
        # Capture seulement AVANT les attaques : sinon on "capturerait" notre propre faux conseil.
        if (msg.topic.endswith('/prediction') and state['listening'] and state['captured'] is None
                and b'hmac' in msg.payload):
            state['captured'] = msg.payload            # un vrai conseil signe, copie a l'identique
            print('[ATTAQUANT] conseil signe capture sur le broker (pour le rejeu)', flush=True)
        elif msg.topic.endswith('/alert'):
            try:
                a = json.loads(msg.payload)
                state['alerts'].append(a.get('type'))
                print(f'    <<< ESP32 [ALERTE] {a.get("type")} {a.get("detail", "")}', flush=True)
            except ValueError:
                pass
        elif msg.topic.endswith('/telemetry'):
            try:
                state['sec_ev'] = json.loads(msg.payload).get('sec_ev')
            except ValueError:
                pass

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(user, password)
    client.tls_set()
    client.on_message = on_message
    client.connect(host, port, keepalive=30)
    for t in ('prediction', 'alert', 'telemetry'):
        client.subscribe(f'irrig/{device}/{t}', qos=1)
    client.loop_start()
    print(f'[ATTAQUANT] connecte a {host} avec les identifiants du broker ; cle HMAC : AUCUNE', flush=True)
    print('[ATTAQUANT] ecoute du broker pour capturer un vrai conseil signe (max 40 s)...', flush=True)
    deadline = time.time() + 40
    while state['captured'] is None and time.time() < deadline:
        time.sleep(0.5)
    time.sleep(2)   # laisser l'ESP32 traiter l'original avant de le rejouer
    state['listening'] = False
    sec_before = state['sec_ev']
    run_attacks(client, device, state['captured'], int(time.time()))
    time.sleep(12)  # attendre la prochaine telemetrie (compteur sec_ev)
    client.loop_stop()
    client.disconnect()
    print('\n================ BILAN ================')
    print(f'Alertes ESP32 recues : {len(state["alerts"])} -> {sorted(set(state["alerts"]))}')
    print(f'Compteur securite ESP32 (sec_ev) : {sec_before} -> {state["sec_ev"]}')
    print('Pompe activee par l\'attaquant : verifier "pompe=" dans le moniteur serie Wokwi (attendu : non).')
    print('NB : apres l\'inondation, l\'ESP32 refuse toute commande pendant ~1 min (limitation de debit).')


if __name__ == '__main__':
    main()
