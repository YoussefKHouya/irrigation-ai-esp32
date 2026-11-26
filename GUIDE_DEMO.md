# Projet d'irrigation intelligente — démonstration ESP32/Wokwi

## Ce qui fonctionne et ce que cela prouve

Le circuit ESP32 simulé lit humidité du sol, pluie locale, air et niveau de réservoir. Il publie les mesures en MQTT/TLS. Sur le serveur, Telegraf les enregistre dans InfluxDB, Grafana les visualise et `predict_service.py` prend la météo Open-Meteo en compte pour publier un conseil signé. **Un seul service de prédiction doit publier pour `esp32-01` à la fois** : le service Oracle est normalement celui utilisé pour la démonstration.

Le Random Forest en service (`source=rf_simulated`) a appris sur les **15 360 exemples générés** par `simulate_training_data.py` et prédit l'état du sol à deux heures si la pompe reste éteinte. Son erreur MAE **0,438 point** a été obtenue sur des scénarios simulés tenus à l'écart de l'entraînement, **pas sur une parcelle réelle**. Voir `SIMULATION_DATASET.md` pour les méthodes et les limites. La pluie, les règles de décision et toutes les sécurités de la pompe restent prioritaires dans le firmware. La démo Wokwi ne valide pas un système d'arrosage physique ; le client TLS utilise actuellement `setInsecure()` et ne vérifie pas le certificat du broker.

Le conteneur `trainer` consulte les mesures InfluxDB environ toutes les cinq minutes. Il ne peut entraîner un candidat qu'après avoir associé des données d'entrée à des **mesures futures observées à t+2 h**, suffisamment nombreuses et éligibles. Il ne promeut jamais un candidat automatiquement. Le champ `soil_2h` publié aujourd'hui est une **prédiction**, pas une étiquette mesurée. Le modèle Mendeley dans `MODEL_REAL_DATA.md` est un essai non promu, différent du modèle simulé en service.

## Reproduire le simulateur sans publier les clés

1. Sur Wokwi, créer votre copie avec `sketch.ino`, `diagram.json` et `libraries.txt`. Dans **votre copie privée de `sketch.ino`**, remplacer les quatre `CHANGE_ME` (`MQTT_HOST`, `MQTT_USER`, `MQTT_PASS`, `HMAC_KEY`) avec les valeurs transmises **séparément**. Garder exactement la même clé HMAC et le même identifiant `DEVICE_ID` que le service. Ne pas republier la copie Wokwi contenant les identifiants.
2. Démarrer la simulation et ouvrir le moniteur série. Le Wi-Fi de la simulation est `Wokwi-GUEST`. Vérifier les lignes `telemetrie publiee` et `[IA] conseil=...`. L'OLED et le potentiomètre de sol permettent de voir la décision et l'état de la pompe. Le moniteur série accepte `sol=45` et `sol=auto` pour une démonstration manuelle ; ces changements ne constituent **pas** des mesures naturelles valables pour entraîner le modèle InfluxDB.
3. Pour observer un arrosage anticipé, descendre progressivement le sol vers 33–35 %, avec capteur de pluie sec, réservoir rempli, capteurs valides et service IA actif. Une prévision de pluie peut l'empêcher ; aucune activation n'est garantie. En cas d'activation, simuler la remontée du sol, car Wokwi ne modélise pas automatiquement l'effet de la pompe. Après 45 s de pompage sans hausse de 3 points, le firmware arrête et verrouille la pompe jusqu'à acquittement manuel.
4. Dans Grafana, élargir la fenêtre temporelle à 6–12 h si le simulateur a été arrêté ; « No data » sur 30 minutes ne signifie pas que l'historique a disparu. Une simulation lente peut faire apparaître les mesures avec un retard réel.

Le **projet Wokwi en ligne partagé séparément** peut contenir une ancienne version du sketch avec des identifiants embarqués : ne jamais le copier dans un dépôt public. Cette copie GitHub est volontairement épurée et doit recevoir ses paramètres privés avant compilation.

## Reproduire le serveur sur une instance distincte

Dans `cloud/`, copier `secrets.env.example` en `secrets.env` et remplacer les quatre `CHANGE_ME` par des identifiants MQTT privés cohérents avec les quatre champs du sketch. `setup.sh` crée ensuite `cloud/.env` et des mots de passe/jetons InfluxDB et Grafana propres à cette installation. `cloud/.env.example` documente les noms des variables, **sans fournir d'identifiants réels**. Les fichiers `cloud/.env` et `cloud/secrets.env` sont ignorés par Git. Ne pas relancer un deuxième `predict_service.py` sur le même `DEVICE_ID` que le service Oracle en cours.

Installer les dépendances Python dans un environnement isolé avec `requirements.txt`, puis exécuter `python -m pytest tests/ -q`. Pour reconstruire le modèle de la démo : `python simulate_training_data.py --seed 2026 --scenarios 240 --rows-per-scenario 64 --output simulation-data/simulated_soil_2h.csv`, puis `python train.py --output-dir simulation-data`. Le fichier joblib fourni est un artefact sérialisé : ne le charger qu'à partir d'une source de confiance. Les données réelles téléchargées depuis Mendeley ne sont **pas** nécessaires à l'exécution du modèle simulé.

**Accès enseignant :** les liens Grafana, InfluxDB et Wokwi ainsi que les accès nécessaires sont communiqués hors du dépôt. Ne pas mettre de mots de passe, de jetons InfluxDB ni de clé HMAC dans GitHub, des tickets publics ou une copie publique de Wokwi.
