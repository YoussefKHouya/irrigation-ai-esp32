/*
 * Irrigation intelligente anti-sécheresse - ESP32 (Wokwi)
 *
 * - Lecture capteurs (sol, pluie, DHT22, LDR, niveau réservoir HC-SR04)
 * - Pompe ON/OFF AUTOMATIQUE (hystérésis, quota, repos, durée max, conseil IA)
 * - Bouton MANUEL (GPIO4) : démarre / arrête la pompe (sécurités toujours actives)
 * - MQTT : télémétrie, alertes, commandes signées HMAC, prédiction IA signée HMAC
 * - Sécurité : HMAC-SHA256, anti-replay (nonce + timestamp NTP), rate limiting,
 *   validation des entrées, fail-safe local si le réseau ou l'IA tombe
 *
 * Bibliothèques (libraries.txt) : DHT sensor library, Adafruit Unified Sensor,
 * Adafruit GFX Library, Adafruit SSD1306, PubSubClient, ArduinoJson (v7)
 *
 * - Les identifiants du courtier et la clé HMAC sont CHANGE_ME dans le dépôt public.
 *   Remplacez-les seulement dans votre copie Wokwi privée.
 * - Diagnostic DNS + messages d'erreur MQTT lisibles
 *  - Timeout socket court (5 s) pour ne pas bloquer la boucle
 *  - Serial affiche tank / dhtFails / distFails pour comprendre la LED rouge
 *  - Résumé de la raison de la LED rouge dans le moniteur série
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <DHT.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <time.h>
#include <math.h>
#include "mbedtls/md.h"

// ===================== BROCHES =====================
#define PIN_SOIL     34   // ADC1
#define PIN_DHT      15
#define PIN_LDR      35
#define PIN_RAIN     32
#define PIN_TRIG      5
#define PIN_ECHO     18
#define PIN_RELAY    26
#define PIN_LED_OK   27
#define PIN_LED_ERR  25
#define PIN_BUZZER   33
#define PIN_BTN       4   // INPUT_PULLUP, appui = LOW
// OLED I2C : SDA 21, SCL 22

#define RELAY_ACTIVE HIGH           // inverser en LOW si votre module est actif bas
#define LDR_INVERT   0              // 1 si la valeur baisse quand la lumière augmente

// ===================== RÉSEAU / SECRETS =====================
// Dans GitHub : CHANGE_ME ; remplir dans sa copie Wokwi privée avant la simulation.
const char* WIFI_SSID  = "Wokwi-GUEST";
const char* WIFI_PASS  = "";
const char* MQTT_HOST  = "CHANGE_ME";
#define USE_TLS 1                   // 1 = MQTT sur TLS (port 8883)
const uint16_t MQTT_PORT = USE_TLS ? 8883 : 1883;
const char* MQTT_USER  = "CHANGE_ME";
const char* MQTT_PASS  = "CHANGE_ME";
const char* DEVICE_ID  = "esp32-01";   // identifiant unique du périphérique
const char* HMAC_KEY   = "CHANGE_ME";

// ===================== PARAMÈTRES D'IRRIGATION =====================
const float SOIL_LOW   = 30.0f;     // % : démarrer sous ce seuil
const float SOIL_HIGH  = 60.0f;     // % : arrêter à ce seuil (hystérésis)
const float AI_EARLY_MAX = 40.0f;   // % : le conseil IA signe peut anticiper sous ce plafond
const float SOIL_PUB_DELTA = 1.5f;  // points : publier tout de suite si le sol change autant
// Contrôle d'efficacité : après 45 s de pompage, le sol doit avoir monté d'au moins 3 points
// (sinon : tuyau vide, pompe HS ou capteur mal placé -> arrêt + verrouillage jusqu'au bouton)
const unsigned long PUMP_CHECK_MS = 45UL * 1000;
const float PUMP_MIN_RISE = 3.0f;
// MODE DEMO (moniteur série) : "sol=45" force l'humidité du sol, "sol=auto" revient au capteur.
// La valeur évolue de DEMO_STEP points par cycle de 2 s (séchage progressif, comme en réel).
const float DEMO_STEP = 2.0f;
const float TANK_START = 15.0f;     // % mini pour démarrer
const float TANK_STOP  = 10.0f;     // % mini pour continuer
const float RAIN_THRESHOLD = 50.0f; // % : au-dessus = il pleut
const unsigned long MAX_CYCLE_MS   = 2UL * 60 * 1000;    // 2 min max par cycle
const unsigned long COOLDOWN_MS    = 30UL * 60 * 1000;   // 30 min de repos
const unsigned long DAILY_QUOTA_MS = 5UL * 60 * 1000;    // 5 min de pompe / jour
const unsigned long MANUAL_MS      = 60UL * 1000;        // durée d'un arrosage manuel
#define USE_TIME_WINDOW 0           // 1 = n'arroser que 6h-9h et 18h-21h (heure locale)

// Réservoir : distance capteur -> eau
// Dans Wokwi, cliquez sur le HC-SR04 et réglez la distance entre 5 et 25 cm.
const float TANK_EMPTY_CM = 40.0f;  // réservoir vide
const float TANK_FULL_CM  = 5.0f;   // réservoir plein

// ===================== PARAMÈTRES SÉCURITÉ =====================
const time_t MIN_VALID_TIME   = 1700000000;  // heure NTP considérée valide
const long   CMD_WINDOW_S     = 30;          // fenêtre anti-replay commandes
const long   PRED_WINDOW_S    = 120;         // fenêtre anti-replay prédictions
const unsigned long AI_TTL_MS = 2UL * 60 * 1000;   // conseil cloud expire apres 2 min
const int    RATE_MAX_MSG     = 10;          // messages max / minute
const float  ANOMALY_JUMP     = 60.0f;       // saut de sol suspect (points, entre 2 mesures)
const long   TZ_OFFSET_S      = 0;           // décalage UTC pour l'heure locale

// ===================== OBJETS =====================
DHT dht(PIN_DHT, DHT22);
Adafruit_SSD1306 oled(128, 64, &Wire, -1);
#if USE_TLS
WiFiClientSecure netClient;
#else
WiFiClient netClient;
#endif
PubSubClient mqtt(netClient);

char tTelemetry[64], tStatus[64], tAlert[64], tCmd[64], tPred[64];

// ===================== ÉTAT =====================
template <int N>
struct MovAvg {
  int buf[N]; int idx = 0, cnt = 0; long sum = 0;
  float add(int v) {
    if (cnt == N) sum -= buf[idx]; else cnt++;
    buf[idx] = v; sum += v; idx = (idx + 1) % N;
    return (float)sum / cnt;
  }
};
MovAvg<5> soilAvg, rainAvg;

float soilPct = 50, rainPct = 0, tankPct = 100, tempC = 25, humAir = 50, lightPct = 0;
float lastDistCm = -1;
bool  raining = false, sensorFault = false, tankLow = false;
int   dhtFails = 0, distFails = 0;

bool pumpOn = false, overrideRun = false;
float demoSoil = -1;   // -1 = capteur reel ; 0..100 = valeur imposee (MODE DEMO)
bool irrigFault = false, effectChecked = false;
float soilAtStart = 0;
unsigned long pumpStart = 0, lastStop = 0, usedToday = 0, curLimitMs = MAX_CYCLE_MS;
String lastReason = "init";
bool startRequest = false;
unsigned long requestLimitMs = MANUAL_MS;
String requestReason = "manuel";

String aiAdvice = "wait";
float  aiSoil2h = -1;
unsigned long aiUpdatedMs = 0;
uint32_t lastPredTs = 0;

String seenNonces[16];
int nonceIdx = 0;
unsigned long rateWindowStart = 0;
int rateCount = 0;
unsigned long lastAlertMs = 0;
uint32_t secEvents = 0;

unsigned long lastSensor = 0, lastTelemetry = 0, lastDisplay = 0;
float lastPubSoil = -100.0f;
unsigned long lastWifiTry = 0, lastMqttTry = 0, lastResetMs = 0;
int lastYday = -1;

// ===================== UTILITAIRES =====================
String hmacHex(const char* msg) {
  uint8_t out[32];
  const mbedtls_md_info_t* info = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  mbedtls_md_hmac(info, (const uint8_t*)HMAC_KEY, strlen(HMAC_KEY),
                  (const uint8_t*)msg, strlen(msg), out);
  char hex[65];
  for (int i = 0; i < 32; i++) sprintf(hex + 2 * i, "%02x", out[i]);
  return String(hex);
}

bool hmacOk(const char* msg, const char* sigHex) {
  String expected = hmacHex(msg);
  if (strlen(sigHex) != expected.length()) return false;
  uint8_t diff = 0;                       // comparaison en temps constant
  for (size_t i = 0; i < expected.length(); i++) diff |= (uint8_t)(expected[i] ^ sigHex[i]);
  return diff == 0;
}

bool timeSynced() { return time(nullptr) > MIN_VALID_TIME; }

void beep(int ms) { tone(PIN_BUZZER, 1500, ms); }

const char* mqttStateText(int rc) {
  switch (rc) {
    case -4: return "timeout (le broker ne repond pas)";
    case -3: return "connexion perdue";
    case -2: return "connexion TCP impossible (DNS/reseau/broker)";
    case -1: return "deconnecte";
    case 0:  return "connecte";
    case 1:  return "protocole refuse";
    case 2:  return "client id refuse";
    case 3:  return "serveur indisponible";
    case 4:  return "identifiants invalides";
    case 5:  return "non autorise";
    default: return "inconnu";
  }
}

void publishAlert(const char* type, const char* detail) {
  unsigned long now = millis();
  Serial.printf("[ALERTE] %s %s\n", type, detail);
  if (!mqtt.connected() || now - lastAlertMs < 1000) return;   // anti-flood des alertes
  lastAlertMs = now;
  JsonDocument doc;
  doc["type"] = type;
  doc["detail"] = detail;
  doc["ts"] = (uint32_t)time(nullptr);
  char buf[200];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  mqtt.publish(tAlert, (const uint8_t*)buf, n);
}

void securityAlert(const char* type, const char* detail = "") {
  secEvents++;
  beep(150);
  publishAlert(type, detail);
}

// ===================== CAPTEURS =====================
float readDistanceCm() {
  digitalWrite(PIN_TRIG, LOW);  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH); delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  unsigned long d = pulseIn(PIN_ECHO, HIGH, 30000UL);
  if (d == 0) return -1;
  return d * 0.0343f / 2.0f;
}

void readSensors() {
  // --- Sol (0 = sec, 100 = humide) ---
  int rawSoil = analogRead(PIN_SOIL);
  float instant = rawSoil * 100.0f / 4095.0f;
  static float prevInstant = -1;
  if (demoSoil < 0 && prevInstant >= 0 && fabsf(instant - prevInstant) > ANOMALY_JUMP)
    publishAlert("anomaly_soil_jump", "variation trop brutale du capteur de sol");
  prevInstant = instant;
  float knobPct = soilAvg.add(rawSoil) * 100.0f / 4095.0f;
  if (demoSoil >= 0) soilPct += constrain(demoSoil - soilPct, -DEMO_STEP, DEMO_STEP);
  else soilPct = knobPct;

  // --- Pluie ---
  rainPct = rainAvg.add(analogRead(PIN_RAIN)) * 100.0f / 4095.0f;
  raining = rainPct > RAIN_THRESHOLD;

  // --- Luminosité ---
  lightPct = analogRead(PIN_LDR) * 100.0f / 4095.0f;
  if (LDR_INVERT) lightPct = 100.0f - lightPct;

  // --- DHT22 ---
  float t = dht.readTemperature(), h = dht.readHumidity();
  if (isnan(t) || isnan(h)) dhtFails++;
  else { dhtFails = 0; tempC = t; humAir = h; }

  // --- Niveau du réservoir ---
  float d = readDistanceCm();
  lastDistCm = d;
  if (d < 0) distFails++;
  else {
    distFails = 0;
    tankPct = constrain(100.0f * (TANK_EMPTY_CM - d) / (TANK_EMPTY_CM - TANK_FULL_CM), 0.0f, 100.0f);
  }

  // --- Défauts ---
  static bool prevFault = false, prevTankLow = false;
  sensorFault = (dhtFails >= 3 || distFails >= 3);
  if (sensorFault && !prevFault) { publishAlert("sensor_fault", dhtFails >= 3 ? "dht22" : "hc-sr04"); beep(400); }
  prevFault = sensorFault;

  tankLow = tankPct < TANK_STOP;
  if (tankLow && !prevTankLow) {
    publishAlert("tank_low", "reservoir presque vide (regler le HC-SR04 entre 5 et 25 cm)");
    beep(400);
  }
  prevTankLow = tankLow;

  // --- LED d'état ---
  bool problem = sensorFault || tankLow || irrigFault;
  digitalWrite(PIN_LED_OK, problem ? LOW : HIGH);
  digitalWrite(PIN_LED_ERR, problem ? HIGH : LOW);
}

// ===================== POMPE (ON/OFF AUTOMATIQUE) =====================
void startPump(unsigned long now, unsigned long limitMs, const char* reason, bool isOverride) {
  pumpOn = true; pumpStart = now; curLimitMs = limitMs;
  soilAtStart = soilPct; effectChecked = false;
  overrideRun = isOverride; lastReason = reason;
  digitalWrite(PIN_RELAY, RELAY_ACTIVE);
  Serial.printf("[POMPE] ON (%s)\n", reason);
}

void stopPump(unsigned long now, const char* reason) {
  if (pumpOn) usedToday += now - pumpStart;
  pumpOn = false; overrideRun = false; lastStop = now; lastReason = reason;
  digitalWrite(PIN_RELAY, !RELAY_ACTIVE);
  Serial.printf("[POMPE] OFF (%s)\n", reason);
}

bool inWindow() {
  if (!USE_TIME_WINDOW || !timeSynced()) return true;
  time_t t = time(nullptr) + TZ_OFFSET_S;
  struct tm tmv; gmtime_r(&t, &tmv);
  int h = tmv.tm_hour;
  return (h >= 6 && h < 9) || (h >= 18 && h < 21);
}

void dailyReset() {
  if (timeSynced()) {
    time_t t = time(nullptr) + TZ_OFFSET_S;
    struct tm tmv; gmtime_r(&t, &tmv);
    if (tmv.tm_yday != lastYday) { if (lastYday != -1) usedToday = 0; lastYday = tmv.tm_yday; }
  } else if (millis() - lastResetMs > 86400000UL) {
    usedToday = 0; lastResetMs = millis();
  }
}

void updatePump(unsigned long now) {
  bool aiFresh = aiUpdatedMs != 0 && (now - aiUpdatedMs) < AI_TTL_MS;
  String advice = aiFresh ? aiAdvice : "wait";       // fail-safe : sans IA, logique locale seule

  if (!pumpOn) {
    bool safe = !sensorFault && tankPct > TANK_STOP && usedToday < DAILY_QUOTA_MS;
    // Arrosage anticipe : un conseil "irrigate" signe et frais (sechage prevu par
    // la meteo + tendance) demarre la pompe avant 30 %, avec les memes protections.
    bool aiEarly = aiFresh && advice == "irrigate" && soilPct < AI_EARLY_MAX;
    bool autoStart = !irrigFault && (soilPct < SOIL_LOW || aiEarly) && !raining && tankPct > TANK_START
                     && advice != "skip" && !sensorFault
                     && usedToday < DAILY_QUOTA_MS && inWindow()
                     && (lastStop == 0 || now - lastStop > COOLDOWN_MS);
    if (startRequest) {
      bool remote = requestReason == "commande_distante";
      // La commande signee n'ignore pas les protections de l'arrosage automatique.
      bool remoteSafe = !remote || (!irrigFault && !raining && tankPct > TANK_START && inWindow()
                        && (lastStop == 0 || now - lastStop > COOLDOWN_MS)
                        && aiFresh && advice == "irrigate");
      if (safe && remoteSafe) startPump(now, requestLimitMs, requestReason.c_str(), true);
      else Serial.println("[POMPE] demande refusee (defaut, reservoir, pluie, repos ou quota)");
      startRequest = false;
    } else if (autoStart) {
      startPump(now, MAX_CYCLE_MS,
                soilPct < SOIL_LOW ? (advice == "irrigate" ? "auto+IA" : "auto") : "IA_anticipe", false);
    }
  } else {
    unsigned long ran = now - pumpStart;
    const char* why = nullptr;
    // Sécurités : toujours actives, même en mode manuel / commande distante
    if (sensorFault) why = "defaut_capteur";
    else if (tankPct < TANK_STOP) why = "reservoir_bas";
    else if (ran >= curLimitMs) why = "duree_max";
    else if (usedToday + ran >= DAILY_QUOTA_MS) why = "quota_jour";
    // Efficacité : l'arrosage doit faire monter le sol, sinon on ne gaspille pas l'eau
    else if (!effectChecked && ran >= PUMP_CHECK_MS) {
      effectChecked = true;
      if (soilPct - soilAtStart < PUMP_MIN_RISE) {
        why = "pompe_sans_effet"; irrigFault = true;
        publishAlert("pump_no_effect", "le sol ne monte pas pendant l'arrosage (verifier pompe/tuyau/capteur)");
        beep(400);
      }
    }
    // Optimisation eau : seulement en mode automatique
    else if (!overrideRun) {
      if (soilPct >= SOIL_HIGH) why = "sol_humide";
      else if (raining) why = "pluie";
      else if (advice == "skip") why = "IA_skip";
    }
    if (why) stopPump(now, why);
  }
}

// ===================== MQTT : MESSAGES ENTRANTS =====================
bool isAdvice(const char* a) {
  return !strcmp(a, "irrigate") || !strcmp(a, "skip") || !strcmp(a, "wait");
}

bool rateOk() {
  unsigned long now = millis();
  if (now - rateWindowStart > 60000UL) { rateWindowStart = now; rateCount = 0; }
  return ++rateCount <= RATE_MAX_MSG;
}

bool nonceSeen(const char* n) {
  for (int i = 0; i < 16; i++) if (seenNonces[i] == n) return true;
  return false;
}

void handlePrediction(JsonDocument& doc) {
  const char* adv = doc["advice"] | "";
  float s2 = doc["soil_2h"] | -1.0f;
  uint32_t ts = doc["ts"] | 0;
  const char* sig = doc["hmac"] | "";

  if (!isAdvice(adv) || ts == 0) { securityAlert("pred_bad_fields"); return; }
  char msg[64];
  snprintf(msg, sizeof(msg), "%s|%.1f|%lu", adv, s2, (unsigned long)ts);
  if (!hmacOk(msg, sig)) { securityAlert("pred_bad_hmac"); return; }

  if (!timeSynced()) { securityAlert("pred_no_time_sync"); return; }
  long long diff = (long long)time(nullptr) - (long long)ts;
  if (diff < 0) diff = -diff;
  if (diff > PRED_WINDOW_S || ts <= lastPredTs) { securityAlert("pred_replay_or_stale"); return; }

  lastPredTs = ts; aiAdvice = adv; aiSoil2h = s2; aiUpdatedMs = millis();
  Serial.printf("[IA] conseil=%s sol_2h=%.1f\n", adv, s2);
  updatePump(millis());   // agir tout de suite, sans attendre le prochain cycle capteur
}

void handleCommand(JsonDocument& doc) {
  if (!rateOk()) { securityAlert("cmd_rate_limit"); return; }

  const char* cmd = doc["cmd"] | "";
  int dur = doc["dur"] | 0;
  const char* nonce = doc["nonce"] | "";
  uint32_t ts = doc["ts"] | 0;
  const char* sig = doc["hmac"] | "";

  // Validation des entrées (liste blanche + bornes)
  bool isOn = !strcmp(cmd, "pump_on"), isOff = !strcmp(cmd, "pump_off");
  if (!isOn && !isOff) { securityAlert("cmd_unknown", cmd); return; }
  if (dur < 0 || dur > 120 || (isOn && dur < 1)) { securityAlert("cmd_bad_duration"); return; }
  size_t nl = strlen(nonce);
  if (nl < 8 || nl > 32 || ts == 0) { securityAlert("cmd_bad_fields"); return; }

  // Authentification
  char msg[128];
  snprintf(msg, sizeof(msg), "%s|%d|%s|%lu", cmd, dur, nonce, (unsigned long)ts);
  if (!hmacOk(msg, sig)) { securityAlert("cmd_bad_hmac"); return; }

  // Anti-replay : fenêtre de temps + nonce jamais vu
  if (!timeSynced()) { securityAlert("cmd_no_time_sync"); return; }
  long long diff = (long long)time(nullptr) - (long long)ts;
  if (diff < 0) diff = -diff;
  if (diff > CMD_WINDOW_S) { securityAlert("cmd_stale"); return; }
  if (nonceSeen(nonce)) { securityAlert("cmd_replay"); return; }
  seenNonces[nonceIdx] = nonce; nonceIdx = (nonceIdx + 1) % 16;

  unsigned long now = millis();
  if (isOn) {
    unsigned long lim = min((unsigned long)dur * 1000UL, MAX_CYCLE_MS);
    startRequest = true; requestLimitMs = lim; requestReason = "commande_distante";
    updatePump(now);
  } else {
    if (pumpOn) stopPump(now, "commande_distante_off");
  }
  Serial.printf("[CMD] %s authentifie (pompe=%s)\n", cmd, pumpOn ? "ON" : "OFF");
}

void onMessage(char* topic, byte* payload, unsigned int len) {
  if (len > 400) { securityAlert("msg_oversize"); return; }
  JsonDocument doc;
  if (deserializeJson(doc, payload, len)) { securityAlert("bad_json"); return; }
  if (!strcmp(topic, tPred)) handlePrediction(doc);
  else if (!strcmp(topic, tCmd)) handleCommand(doc);
}

// ===================== RÉSEAU =====================
void mqttConnect() {
  // Diagnostic DNS : si la résolution échoue, le problème n'est pas le broker
  IPAddress ip;
  if (!WiFi.hostByName(MQTT_HOST, ip)) {
    Serial.printf("[MQTT] DNS echec pour %s\n", MQTT_HOST);
    return;
  }
  Serial.printf("[MQTT] %s -> %s:%u ... ", MQTT_HOST, ip.toString().c_str(), MQTT_PORT);

  char clientId[40];
  snprintf(clientId, sizeof(clientId), "%s-%04x", DEVICE_ID, (uint16_t)esp_random());
  const char* user = strlen(MQTT_USER) ? MQTT_USER : nullptr;
  const char* pass = strlen(MQTT_USER) ? MQTT_PASS : nullptr;
  if (mqtt.connect(clientId, user, pass, tStatus, 1, true, "offline")) {
    mqtt.subscribe(tCmd, 1);
    mqtt.subscribe(tPred, 1);
    mqtt.publish(tStatus, "online", true);
    Serial.println("connecte");
  } else {
    int rc = mqtt.state();
    Serial.printf("echec rc=%d (%s)\n", rc, mqttStateText(rc));
  }
}

void ensureConnections(unsigned long now) {
  if (WiFi.status() != WL_CONNECTED) {
    if (now - lastWifiTry > 5000) { lastWifiTry = now; WiFi.reconnect(); }
    return;
  }
  // Nouvel essai MQTT toutes les 8 s (laisse le temps au broker / à la passerelle Wokwi)
  if (!mqtt.connected() && now - lastMqttTry > 8000) { lastMqttTry = now; mqttConnect(); }
}

void publishTelemetry() {
  if (!mqtt.connected()) return;
  lastPubSoil = soilPct;
  JsonDocument doc;
  doc["soil"]  = roundf(soilPct * 10) / 10;
  doc["temp"]  = roundf(tempC * 10) / 10;
  doc["hum"]   = roundf(humAir * 10) / 10;
  doc["light"] = roundf(lightPct * 10) / 10;
  doc["rain"]  = roundf(rainPct) / 10;     // indice analogique 0-10, PAS mm de pluie
  doc["tank"]  = roundf(tankPct * 10) / 10;
  doc["pump"]  = pumpOn ? 1 : 0;
  doc["fault"] = sensorFault || irrigFault;
  doc["demo"]  = demoSoil >= 0;
  doc["ai"]    = aiUpdatedMs != 0 && millis() - aiUpdatedMs < AI_TTL_MS ? aiAdvice : "wait";
  doc["why"]   = lastReason;
  doc["used_s"] = usedToday / 1000;
  doc["sec_ev"] = secEvents;
  doc["ts"]    = (uint32_t)time(nullptr);
  char buf[360];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  bool ok = mqtt.publish(tTelemetry, (const uint8_t*)buf, n);
  Serial.printf("[MQTT] telemetrie %s (%u octets)\n", ok ? "publiee" : "ECHEC", (unsigned)n);
}

// ===================== AFFICHAGE =====================
void drawDisplay() {
  oled.clearDisplay();
  oled.setTextSize(1);
  oled.setTextColor(SSD1306_WHITE);
  oled.setCursor(0, 0);  oled.printf("SOL%s%3.0f%% PLUIE %s", demoSoil >= 0 ? "*" : " ", soilPct, raining ? "OUI" : "non");
  oled.setCursor(0, 10); oled.printf("AIR %.1fC %.0f%%", tempC, humAir);
  oled.setCursor(0, 20); oled.printf("LUM %.0f%% EAU %.0f%%", lightPct, tankPct);
  oled.setCursor(0, 30); oled.printf("POMPE %s %s", pumpOn ? "ON " : "OFF", lastReason.substring(0, 10).c_str());
  oled.setCursor(0, 40); oled.printf("IA %s %.0f%%", aiAdvice.c_str(), aiSoil2h);
  oled.setCursor(0, 50); oled.printf("WiFi:%s MQTT:%s", WiFi.status() == WL_CONNECTED ? "ok" : "--", mqtt.connected() ? "ok" : "--");
  oled.display();
}

// ===================== BOUTON MANUEL =====================
void handleButton(unsigned long now) {
  static bool last = HIGH;
  static unsigned long lastChange = 0;
  bool cur = digitalRead(PIN_BTN);
  if (cur != last && now - lastChange > 50) {
    lastChange = now; last = cur;
    if (cur == LOW) {                      // appui
      // Défaut d'efficacité : le premier appui acquitte (intervention humaine) sans arroser
      if (irrigFault) { irrigFault = false; Serial.println("[DEFAUT] pompe_sans_effet acquitte (bouton)"); return; }
      if (pumpOn) stopPump(now, "manuel_stop");
      else { startRequest = true; requestLimitMs = MANUAL_MS; requestReason = "manuel"; updatePump(now); }
    }
  }
}

// ===================== MODE DEMO (moniteur série) =====================
// Tapez dans le moniteur série Wokwi :  sol=45   (impose 45 %)   |   sol=auto   (capteur réel)
void handleSerial() {
  if (!Serial.available()) return;
  String line = Serial.readStringUntil('\n');
  line.trim(); line.toLowerCase();
  if (line.length() == 0) return;
  if (line.length() > 12 || !line.startsWith("sol=")) {
    Serial.println("[DEMO] commandes : sol=0..100 (impose le sol) | sol=auto (capteur reel)");
    return;
  }
  String arg = line.substring(4);
  if (arg == "auto") { demoSoil = -1; Serial.println("[DEMO] mode demo OFF : retour au potentiometre"); return; }
  bool isNumber = arg.length() > 0;
  for (size_t i = 0; i < arg.length(); i++) if (!isDigit(arg[i])) isNumber = false;
  int v = arg.toInt();
  if (v < 0 || v > 100 || !isNumber) { Serial.println("[DEMO] valeur invalide (0..100 ou auto)"); return; }
  demoSoil = v;
  Serial.printf("[DEMO] MODE DEMO : sol -> %d%% (capteur ignore, %.0f pts / 2 s) ; 'sol=auto' pour revenir\n", v, DEMO_STEP);
}

// ===================== SETUP / LOOP =====================
void setup() {
  Serial.begin(115200);
  Serial.setTimeout(50);
  pinMode(PIN_RELAY, OUTPUT);   digitalWrite(PIN_RELAY, !RELAY_ACTIVE);   // pompe coupée au démarrage
  pinMode(PIN_LED_OK, OUTPUT);
  pinMode(PIN_LED_ERR, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_BTN, INPUT_PULLUP);
  analogReadResolution(12);

  Wire.begin(21, 22);
  if (!oled.begin(SSD1306_SWITCHCAPVCC, 0x3C)) Serial.println("OLED introuvable");
  oled.clearDisplay(); oled.setTextSize(1); oled.setTextColor(SSD1306_WHITE);
  oled.setCursor(0, 0); oled.println("Irrigation intelligente"); oled.println("Demarrage..."); oled.display();
  dht.begin();

  snprintf(tTelemetry, sizeof(tTelemetry), "irrig/%s/telemetry", DEVICE_ID);
  snprintf(tStatus,    sizeof(tStatus),    "irrig/%s/status", DEVICE_ID);
  snprintf(tAlert,     sizeof(tAlert),     "irrig/%s/alert", DEVICE_ID);
  snprintf(tCmd,       sizeof(tCmd),       "irrig/%s/cmd", DEVICE_ID);
  snprintf(tPred,      sizeof(tPred),      "irrig/%s/prediction", DEVICE_ID);

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS, 6);
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 10000) { delay(250); Serial.print("."); }
  Serial.println(WiFi.status() == WL_CONNECTED ? "\nWiFi OK" : "\nWiFi indisponible (mode autonome)");

  configTime(0, 0, "pool.ntp.org", "time.google.com");     // heure pour l'anti-replay

#if USE_TLS
  netClient.setInsecure();   // TEST UNIQUEMENT : remplacer par netClient.setCACert(CA_BROKER)
#endif
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(512);
  mqtt.setSocketTimeout(5);     // échec rapide si le broker ne répond pas
  mqtt.setKeepAlive(30);

  lastResetMs = millis();
  readSensors();
}

void loop() {
  unsigned long now = millis();
  ensureConnections(now);
  mqtt.loop();
  handleButton(now);
  handleSerial();

  if (now - lastSensor >= 2000) {            // DHT22 : 2 s minimum
    lastSensor = now;
    readSensors();
    dailyReset();
    updatePump(now);
    Serial.printf("sol=%.0f%%%s pluie=%.0f%% air=%.1fC/%.0f%% lum=%.0f%% eau=%.0f%% (dist=%.0fcm) pompe=%s ia=%s | dhtFails=%d distFails=%d LEDrouge=%s\n",
                  soilPct, demoSoil >= 0 ? "(DEMO)" : "", rainPct, tempC, humAir, lightPct, tankPct, lastDistCm,
                  pumpOn ? "ON" : "OFF", aiAdvice.c_str(), dhtFails, distFails,
                  irrigFault ? "pompe_sans_effet" : (sensorFault || tankLow) ? (tankLow ? "reservoir" : "capteur") : "non");
    // Changement de sol : envoyer la mesure immediatement au service meteo/IA
    if (fabsf(soilPct - lastPubSoil) >= SOIL_PUB_DELTA) { lastTelemetry = now; publishTelemetry(); }
  }
  if (now - lastTelemetry >= 10000) { lastTelemetry = now; publishTelemetry(); }
  if (now - lastDisplay >= 1000)    { lastDisplay = now;   drawDisplay(); }
}