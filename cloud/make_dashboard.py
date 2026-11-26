"""Génère grafana/dashboards/irrigation.json (tableau de bord Grafana, requêtes Flux/InfluxDB)."""
import json
from pathlib import Path

DS = {"type": "influxdb", "uid": "influx-irrigation"}
BASELINE_S = 600  # référence : minuterie fixe 2 x 5 min/jour


def q(flux, ref="A"):
    return {"refId": ref, "datasource": DS, "query": flux}


def series(measurement, field, label, agg="last"):
    return (f'from(bucket: "irrigation")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n'
            f'  |> filter(fn: (r) => r.device == "esp32-01" and r._measurement == "{measurement}" and r._field == "{field}")\n'
            f'  |> aggregateWindow(every: v.windowPeriod, fn: {agg}, createEmpty: false)\n'
            f'  |> keep(columns: ["_time", "_value", "_field"])\n'
            f'  |> set(key: "_field", value: "{label}")')


def last(measurement, field, start="-1h"):
    return (f'from(bucket: "irrigation")\n  |> range(start: {start})\n'
            f'  |> filter(fn: (r) => r.device == "esp32-01" and r._measurement == "{measurement}" and r._field == "{field}")\n'
            f'  |> last()\n  |> keep(columns: ["_value"])')   # sans _time : pas de case date parasite


def table(measurement, columns, n=50):
    cols = json.dumps(["_time"] + columns)
    return (f'from(bucket: "irrigation")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n'
            f'  |> filter(fn: (r) => r.device == "esp32-01" and r._measurement == "{measurement}")\n'
            f'  |> drop(columns: ["_start", "_stop", "_measurement", "device"])\n'
            f'  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
            f'  |> group()\n  |> keep(columns: {cols})\n'
            f'  |> sort(columns: ["_time"], desc: true)\n  |> limit(n: {n})')


def thresholds(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}


panels = []
_id = 0
Y0 = 0


def add(kind, title, targets, x, y, w, h, **extra):
    global _id
    _id += 1
    p = {"id": _id, "type": kind, "title": title, "datasource": DS, "targets": targets,
         "gridPos": {"x": x, "y": y + Y0, "w": w, "h": h}}
    p.update(extra)
    panels.append(p)


def stat_opts(text_mode="value", fields=""):
    return {"reduceOptions": {"calcs": ["lastNotNull"], "fields": fields, "values": False},
            "colorMode": "background", "graphMode": "none", "textMode": text_mode,
            "justifyMode": "center", "orientation": "auto"}


ON_OFF = [{"type": "value", "options": {"0": {"text": "OFF", "color": "text"},
                                        "1": {"text": "ON", "color": "blue"}}}]
ADVICE = [{"type": "value", "options": {"irrigate": {"text": "ARROSER", "color": "blue"},
                                        "wait": {"text": "ATTENDRE", "color": "green"},
                                        "skip": {"text": "ANNULER (pluie)", "color": "purple"}}}]

# --- Ligne 0 : commandes opérateur (admin connecté) ----------------------------------------
BTN = ('style="padding:10px 16px;margin:4px;border:0;border-radius:6px;font-size:15px;'
       'font-weight:600;cursor:pointer;color:#fff;background:{c}"')
def button(action, label, color):
    return (f'<form method="post" action="/ctl/{action}" style="display:inline">'
            f'<button type="submit" {BTN.format(c=color)}>{label}</button></form>')
CONTROLS = ('<div style="padding:4px">'
            + button("pump_on", "💧 Pompe ON (30 s)", "#1f78c1")
            + button("pump_off", "⛔ ARRÊT pompe", "#c4162a")
            + button("rain_on", "🌧️ Pluie simulée ON", "#8f3bb8")
            + button("rain_off", "☀️ Pluie simulée OFF", "#5a6270")
            + button("attack", "🕵️ Lancer l'attaque (sans clé HMAC)", "#e0752d")
            + '<br>'
            + button("service_pause", "⏸️ Pause IA cloud (mode local)", "#5a6270")
            + button("service_resume", "▶️ Reprendre IA cloud", "#37872d")
            + '<p style="margin:8px 4px 0;opacity:.75;font-size:12px">Réservé à l\'administrateur connecté. '
              'Les commandes pompe sont signées (HMAC) ; l\'ESP32 applique toujours ses sécurités '
              '(pluie, réservoir, repos, quota, conseil IA) et peut refuser. L\'attaque (≈ 1 min) utilise seulement '
              'les identifiants du broker : résultats dans « Alertes de sécurité » ; ensuite l\'ESP32 '
              'bloque toute commande ~1 min (limitation de débit). Pause IA cloud : le service Oracle '
              'n\'envoie plus de conseils, pour tester predict_service.py en local (un seul service à la fois).</p></div>')
add("text", "Commandes", [], 0, 0, 14, 8, options={"mode": "html", "content": CONTROLS})
add("table", "Actions opérateur (journal)", [q(table("control", ["action", "user", "result", "detail"], n=20))],
    14, 0, 7, 8, options={"showHeader": True, "cellHeight": "sm"},
    fieldConfig={"defaults": {}, "overrides": [
        {"matcher": {"id": "byName", "options": "_time"}, "properties": [{"id": "displayName", "value": "Heure"}]},
        {"matcher": {"id": "byName", "options": "result"}, "properties": [
            {"id": "mappings", "value": [{"type": "value", "options": {"ok": {"color": "green"}, "refuse": {"color": "red"}}}]},
            {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}]})
add("stat", "Service IA cloud", [q(last("service", "paused", start="-30d"))], 21, 0, 3, 8,
    options=stat_opts(), fieldConfig={"defaults": {"mappings": [{"type": "value", "options": {
        "0": {"text": "ACTIF", "color": "green"}, "1": {"text": "EN PAUSE", "color": "orange"}}}],
        "thresholds": thresholds(("text", None))}, "overrides": []},
    description="EN PAUSE : le service Oracle ne publie plus de conseils ; un service local peut prendre le relais.")
Y0 = 8

# --- Ligne 1 : état actuel ---------------------------------------------------------------
add("stat", "Humidité du sol", [q(last("telemetry", "soil"))], 0, 0, 4, 5,
    options=stat_opts(), fieldConfig={"defaults": {"unit": "percent", "decimals": 0,
        "thresholds": thresholds(("red", None), ("orange", 30), ("green", 40))}, "overrides": []})
add("stat", "Pompe", [q(last("telemetry", "pump"))], 4, 0, 3, 5,
    options=stat_opts(), fieldConfig={"defaults": {"mappings": ON_OFF,
        "thresholds": thresholds(("text", None))}, "overrides": []})
add("stat", "Raison (pompe)", [q(last("telemetry", "why"))], 7, 0, 4, 5,
    options=stat_opts(fields="/.*/"), fieldConfig={"defaults": {"color": {"mode": "fixed", "fixedColor": "text"}}, "overrides": []})
add("stat", "Conseil IA", [q(last("prediction", "advice"))], 11, 0, 4, 5,
    options=stat_opts(fields="/.*/"), fieldConfig={"defaults": {"mappings": ADVICE}, "overrides": []})
add("gauge", "Réservoir", [q(last("telemetry", "tank"))], 15, 0, 3, 5,
    options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    fieldConfig={"defaults": {"unit": "percent", "min": 0, "max": 100,
        "thresholds": thresholds(("red", None), ("orange", 15), ("green", 30))}, "overrides": []})
add("stat", "Pluie prévue (2 h)", [q(last("decision", "rain_mm"))], 18, 0, 3, 5,
    options=stat_opts(), fieldConfig={"defaults": {"unit": "lengthmm", "decimals": 1,
        "thresholds": thresholds(("text", None), ("purple", 0.5))}, "overrides": []})
add("stat", "Économie d'eau aujourd'hui", [q(
    'from(bucket: "irrigation")\n  |> range(start: today())\n'
    '  |> filter(fn: (r) => r.device == "esp32-01" and r._measurement == "telemetry" and r._field == "used_s")\n  |> last()\n'
    f'  |> map(fn: (r) => ({{r with _value: 100.0 * ({BASELINE_S}.0 - float(v: r._value)) / {BASELINE_S}.0}}))\n'
    '  |> keep(columns: ["_time", "_value"])')], 21, 0, 3, 5,
    description=f"Temps de pompe utilisé aujourd'hui comparé à une minuterie fixe de "
                f"{BASELINE_S // 60} min/jour (2 x 5 min). Estimation en simulation, pas une mesure terrain.",
    options=stat_opts(), fieldConfig={"defaults": {"unit": "percent", "decimals": 0,
        "thresholds": thresholds(("orange", None), ("green", 50))}, "overrides": []})

# --- Ligne 2 : courbe de prévision ----------------------------------------------------------
add("timeseries", "Humidité du sol : mesure vs prévision à 2 h",
    [q(series("telemetry", "soil", "Sol mesuré"), "A"),
     q(series("prediction", "soil_2h", "Prévision 2 h (RF ou règles, voir source)"), "B")], 0, 5, 16, 9,
    fieldConfig={"defaults": {"unit": "percent", "min": 0, "max": 100,
        "custom": {"lineWidth": 2, "spanNulls": True, "thresholdsStyle": {"mode": "line+area"}},
        "thresholds": thresholds(("transparent", None), ("red", 30))}, "overrides": []},
    description="Ligne rouge = seuil local de 30 %. L'arrosage anticipé démarre quand la prévision passe dessous "
                "alors que le sol mesuré est encore au-dessus.")
add("timeseries", "Météo prévue (Open-Meteo, 2 h glissantes)",
    [q(series("decision", "rain_mm", "Pluie (mm)"), "A"), q(series("decision", "et0_mm", "ET0 (mm)"), "B"),
     q(series("decision", "rain_prob", "Probabilité de pluie (%)"), "C")], 16, 5, 8, 9,
    fieldConfig={"defaults": {"custom": {"lineWidth": 2, "spanNulls": True}}, "overrides": [
        {"matcher": {"id": "byName", "options": "Probabilité de pluie (%)"},
         "properties": [{"id": "custom.axisPlacement", "value": "right"}, {"id": "unit", "value": "percent"}]}]})

# --- Ligne 3 : pompe et sécurité -------------------------------------------------------------
add("state-timeline", "Pompe (ON/OFF)", [q(series("telemetry", "pump", "Pompe"))], 0, 14, 12, 4,
    options={"showValue": "never", "mergeValues": True, "rowHeight": 0.8},
    fieldConfig={"defaults": {"mappings": ON_OFF, "thresholds": thresholds(("text", None))}, "overrides": []})
add("gauge", "Capteur pluie (Wokwi)", [q(last("telemetry", "rain"))], 12, 14, 4, 4,
    description="Indice de mouillage local 0–10 (0=sec, 10=mouillé), PAS des mm de pluie. "
                "Le service IA recommande skip à partir de 5/10 ; l'ESP32 considère la pluie au-dessus de 5/10.",
    options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    fieldConfig={"defaults": {"min": 0, "max": 10, "decimals": 1,
        "thresholds": thresholds(("green", None), ("red", 5))}, "overrides": []})
add("stat", "Événements de sécurité (ESP32)", [q(last("telemetry", "sec_ev"))], 16, 14, 4, 4,
    options=stat_opts(), fieldConfig={"defaults": {"thresholds": thresholds(("green", None), ("red", 1))}, "overrides": []},
    description="Compteur des messages rejetés par l'ESP32 (signature HMAC, rejeu, JSON invalide, inondation...).")
add("stat", "Connexion ESP32", [q(last("status", "value", start="-30d"))], 20, 14, 4, 4,
    options=stat_opts(fields="/.*/"), fieldConfig={"defaults": {"mappings": [{"type": "value", "options": {
        "online": {"text": "EN LIGNE", "color": "green"}, "offline": {"text": "HORS LIGNE", "color": "red"}}}]},
        "overrides": []})

# --- Ligne 4 : historiques ---------------------------------------------------------------
add("table", "Historique des décisions IA",
    [q(table("decision", ["soil", "soil_2h", "source", "advice", "reason", "rain_mm", "rain_prob", "et0_mm", "demo_rain"]))],
    0, 18, 14, 10, options={"showHeader": True, "cellHeight": "sm"},
    fieldConfig={"defaults": {}, "overrides": [
        {"matcher": {"id": "byName", "options": "advice"}, "properties": [
            {"id": "mappings", "value": ADVICE}, {"id": "custom.cellOptions", "value": {"type": "color-background"}}]},
        {"matcher": {"id": "byName", "options": "_time"}, "properties": [{"id": "displayName", "value": "Heure"}]},
        {"matcher": {"id": "byName", "options": "demo_rain"}, "properties": [{"id": "displayName", "value": "pluie simulée"}, {"id": "mappings", "value": [{"type": "value", "options": {"0": {"text": "non"}, "1": {"text": "OUI (démo)", "color": "purple"}}}]}]}]})
add("table", "Alertes de sécurité (rejets ESP32)", [q(table("alert", ["type", "detail"]))], 14, 18, 10, 10,
    options={"showHeader": True, "cellHeight": "sm"},
    fieldConfig={"defaults": {}, "overrides": [
        {"matcher": {"id": "byName", "options": "type"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]},
        {"matcher": {"id": "byName", "options": "_time"}, "properties": [{"id": "displayName", "value": "Heure"}]}]})

# --- Ligne 5 : journal en direct du service IA (admin) ----------------------------------------
LOG_PANEL = ('<div style="font-size:12px;margin:0 0 4px">Décisions IA, météo, commandes et sortie de l\'attaque '
             '(actualisé toutes les 3 s, admin uniquement) · '
             '<a href="/ctl/logs" target="_blank" style="text-decoration:underline">ouvrir en plein écran</a></div>'
             '<iframe src="/ctl/logs" style="width:100%;height:calc(100% - 22px);border:0;border-radius:4px"></iframe>')
add("text", "Journal du service IA (en direct)", [], 0, 28, 24, 13, options={"mode": "html", "content": LOG_PANEL})

# --- Ligne 6 : progression du jeu de données Wokwi, sans faux apprentissage --------------
add("stat", "Paires Wokwi étiquetées (2 h)", [q(last("training_status", "mature_labeled_pairs", "-30d"))],
    0, 41, 8, 5, options=stat_opts(),
    fieldConfig={"defaults": {"decimals": 0, "thresholds": thresholds(("orange", None), ("green", 500))}, "overrides": []},
    description="Vraie paire observée sol(t) → sol(t+2h), pompe OFF et sans changement brusque du potentiomètre. "
                "0 signifie qu'aucun réentraînement supervisé n'a eu lieu. PAS une validation terrain.")
add("stat", "RF Wokwi réentraîné ?", [q(last("training_status", "retrained", "-30d"))],
    8, 41, 6, 5, options=stat_opts(), fieldConfig={"defaults": {"mappings": ON_OFF,
        "thresholds": thresholds(("orange", None), ("green", 1))}, "overrides": []},
    description="Réentraînement candidat seulement si 500 paires, trois sessions indépendantes et "
                "évaluation sur une session future. Jamais déployé automatiquement.")
add("table", "Suivi de l'entraînement (InfluxDB)",
    [q(table("training_status", ["telemetry_points", "decision_points", "aligned_observations",
                                  "mature_labeled_pairs", "retrained"], n=15))],
    14, 41, 10, 5, options={"showHeader": True, "cellHeight": "sm"},
    description="Comptages des mesures reçues, alignées avec la météo et étiquetées à +2h. "
                "Modèle actif par défaut : RF entraîné sur données simulées, jamais données terrain.")

dashboard = {
    "uid": "irrigation-esp32", "title": "Irrigation intelligente - ESP32 + IA météo",
    "tags": ["iot", "irrigation"], "timezone": "browser", "editable": False,
    "refresh": "5s", "time": {"from": "now-30m", "to": "now"}, "schemaVersion": 39, "version": 1,
    "panels": panels,
}
out = Path(__file__).resolve().parent / "grafana" / "dashboards" / "irrigation.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(dashboard, ensure_ascii=False, indent=2) + "\n")
print(f"{out} : {len(panels)} panneaux")
