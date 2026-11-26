#!/usr/bin/env bash
# Installation de la pile cloud (à lancer dans le dossier cloud/ sur le VPS).
#   1) secrets.env (fourni) : MQTT_HOST, MQTT_USER, MQTT_PASS, DEVICE_ID, HMAC_KEY
#   2) ./setup.sh https://<adresse-publique-grafana>/
# Génère des mots de passe aléatoires, crée des jetons InfluxDB à privilèges minimaux
# (écriture seule pour Telegraf, lecture seule pour Grafana) puis démarre tout.
# Ré-exécutable sans risque : les secrets déjà créés sont conservés.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
ROOT_URL="${1:-http://localhost:3000/}"

[[ -f secrets.env ]] || { echo "secrets.env manquant (MQTT_HOST, MQTT_USER, MQTT_PASS, DEVICE_ID, HMAC_KEY)"; exit 1; }
touch .env
getv() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }
setv() { grep -vE "^$1=" .env > .env.tmp || true; echo "$1=$2" >> .env.tmp; mv .env.tmp .env; }

while IFS='=' read -r k v; do [[ -n "$k" && "$k" != \#* ]] && setv "$k" "$v"; done < secrets.env
[[ -n "$(getv INFLUX_ADMIN_PASSWORD)" ]] || setv INFLUX_ADMIN_PASSWORD "$(openssl rand -hex 16)"
[[ -n "$(getv INFLUX_ADMIN_TOKEN)" ]]    || setv INFLUX_ADMIN_TOKEN "$(openssl rand -hex 32)"
[[ -n "$(getv GRAFANA_ADMIN_PASSWORD)" ]] || setv GRAFANA_ADMIN_PASSWORD "$(openssl rand -base64 18 | tr -d '/+=' )"
setv GRAFANA_ROOT_URL "$ROOT_URL"
chmod 600 .env secrets.env

echo "[1/3] InfluxDB..."
docker compose up -d influxdb
for i in $(seq 1 60); do docker compose exec -T influxdb influx ping >/dev/null 2>&1 && break; sleep 2; done
docker compose exec -T influxdb influx ping >/dev/null

echo "[2/3] Jetons a privileges minimaux..."
BUCKET_ID=$(docker compose exec -T influxdb influx bucket list --name irrigation --hide-headers | awk '{print $1}')
mk_token() {   # $1 = --write-bucket|--read-bucket  $2 = description
  docker compose exec -T influxdb influx auth create --org irrigation "$1" "$BUCKET_ID" \
    --description "$2" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])'
}
[[ -n "$(getv INFLUX_WRITE_TOKEN)" ]] || setv INFLUX_WRITE_TOKEN "$(mk_token --write-bucket telegraf-write)"
[[ -n "$(getv INFLUX_READ_TOKEN)" ]]  || setv INFLUX_READ_TOKEN  "$(mk_token --read-bucket grafana-read)"

echo "[3/3] Telegraf, Grafana, service IA..."
docker compose up -d --build
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
echo "Grafana : $ROOT_URL  (lecture seule sans compte ; admin / mot de passe dans .env : GRAFANA_ADMIN_PASSWORD)"
