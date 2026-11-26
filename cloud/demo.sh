#!/usr/bin/env bash
# Commandes de démo sur le VPS (dans ~/irrigation-cloud/cloud).
#   ./demo.sh pluie_on   -> prévision de pluie simulée (scénario 2)
#   ./demo.sh pluie_off  -> retour à la vraie météo Open-Meteo
#   ./demo.sh logs       -> décisions du service IA en direct
#   ./demo.sh status     -> état des conteneurs
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
  pluie_on)  docker compose exec -T ai-service touch /tmp/force_rain && echo "Pluie simulee ACTIVEE (effet au prochain message de l'ESP32)" ;;
  pluie_off) docker compose exec -T ai-service rm -f /tmp/force_rain && echo "Pluie simulee DESACTIVEE" ;;
  logs)      docker compose logs -f --tail 20 ai-service ;;
  status)    docker compose ps --format 'table {{.Service}}\t{{.Status}}' ;;
  *) echo "usage: $0 pluie_on|pluie_off|logs|status"; exit 1 ;;
esac
