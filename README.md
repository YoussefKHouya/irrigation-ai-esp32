# ESP32 smart-irrigation simulation

An ESP32 circuit in Wokwi measures soil moisture, rain, air conditions and tank level. It controls the simulated pump locally; a Python service uses Open-Meteo forecasts and a **simulation-trained** Random Forest to send signed two-hour advice. MQTT carries messages, Telegraf stores them in InfluxDB, and Grafana displays the results. This is a teaching simulation, **not a field-validated irrigation controller**.

```text
Wokwi ESP32 ──telemetry──> MQTT/TLS ──> Telegraf ──> InfluxDB ──> Grafana
      ^                       │                          │
      └──signed advice────────┤                          └──> candidate trainer
                              └──> Python forecast + RF service <── Open-Meteo
```

| Part | Files | Role |
| --- | --- | --- |
| Device | `sketch.ino`, `diagram.json`, `libraries.txt` | Sensors, pump and safety interlocks in Wokwi |
| Forecast service | `predict_service.py`, `weather_decision.py` | Two-hour advice and signed MQTT messages |
| Model | `simulate_training_data.py`, `train.py`, `simulation-data/` | Reproducible, simulation-only Random Forest |
| Cloud | `cloud/` | Docker Compose, Telegraf, InfluxDB, Grafana and the forecast service |
| Candidate trainer | `train_influx.py` | Checks incoming data for measured two-hour labels; never auto-promotes a model |

## Run the simulation

1. Create your **own copy** of the circuit in Wokwi using `sketch.ino`, `diagram.json` and `libraries.txt` from this repository.
2. In **your private Wokwi copy**, replace the four `CHANGE_ME` values in `sketch.ino`: `MQTT_HOST`, `MQTT_USER`, `MQTT_PASS` and `HMAC_KEY`. Use credentials for a broker you control. Keep `DEVICE_ID` and `HMAC_KEY` identical on the device and service. The sketch uses Wokwi's `Wokwi-GUEST` Wi-Fi and MQTT/TLS port 8883. **Do not publish the credential-filled Wokwi copy.**
3. Start the simulator and open its Serial Monitor. Look for `telemetrie publiee` and `[IA] conseil=...`. Adjust the soil potentiometer to observe advice and pump state. `sol=45` and `sol=auto` in the Serial Monitor provide a manual soil demonstration; these artificial changes do **not** count as natural training outcomes.
4. View the readings in Grafana. If the last 30 minutes show no data, select a longer time range. Wokwi may run slower than wall-clock time.

**The public source contains no working broker credentials.** Without your own broker and matching service configuration, the circuit can compile and run locally but will not deliver cloud telemetry or receive signed advice. Only one prediction service should publish for a given `DEVICE_ID`; if the Oracle demonstration service already runs for `esp32-01`, do not start another one against that same broker/device.

## Run your own cloud stack

You need Docker with Compose, a reachable MQTT/TLS broker with credentials, and a host for the stack. From the repository root:

```bash
cd cloud
cp secrets.env.example secrets.env
# Edit secrets.env: replace every CHANGE_ME with YOUR broker values and HMAC key.
./setup.sh http://localhost:3000/
docker compose ps
```

`setup.sh` creates ignored `cloud/.env`, generates separate Grafana/InfluxDB passwords and InfluxDB tokens, and starts the containers. `cloud/.env.example` lists the configuration keys but is **not** a credential file. Grafana listens on the host's `127.0.0.1:3000`; InfluxDB listens on `127.0.0.1:8086`. For remote access, configure your own authenticated HTTPS proxy rather than exposing those ports directly. If using the operator controls behind a proxy, set `CONTROL_ORIGIN` in private `cloud/.env` to that proxy's exact origin (scheme, hostname and port) and redeploy the service. The prediction service and candidate trainer are started by Compose; do not launch a second `predict_service.py` for the same device.

## Test or retrain locally

From the repository root, in an isolated Python environment:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt pytest
python -m pytest tests/ -q
python simulate_training_data.py --seed 2026 --scenarios 240 --rows-per-scenario 64 --output training-data/simulated/simulated_soil_2h.csv
python train.py --input training-data/simulated/simulated_soil_2h.csv --output-dir training-data/simulated
```

The outputs under `training-data/` are ignored by Git; the committed model remains unchanged. Never load an untrusted `.joblib` file: it uses pickle serialization.

## Data and status

The active RF was evaluated on **held-out simulated scenarios**, not on real soil. A separate InfluxDB trainer polls for eligible, *measured* soil values two device-clock hours after the inputs; polling is not proof that it has trained a replacement. Any candidate remains separate from the active model. See [SIMULATION_DATASET.md](SIMULATION_DATASET.md), [GUIDE_DEMO.md](GUIDE_DEMO.md) and [MODEL_REAL_DATA.md](MODEL_REAL_DATA.md) for methods, reproduction notes and the inactive real-data experiment.

The cropped real-data experiment derives from Tommaso Adamo et al., *Soil Moisture, Irrigation Actuator and Weather Dataset from a Multi-Sector Precision-Irrigation*, Mendeley Data v2, DOI `10.17632/c837v6p8ph.2` (CC BY 4.0). It is **not** the model used for pump advice.

The firmware retains pump safety interlocks, but its simulated MQTT client currently uses `setInsecure()` and does not verify the broker certificate. Do not connect this project to a physical pump without redesign and validation. Corrections and reproducible issues are welcome.
