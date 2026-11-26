# Simulated two-hour soil dataset — presentation experiment

**This is generated data, not agricultural measurements.** The data generator is a small, openly specified digital twin. Training a Random Forest on it demonstrates an ML workflow, but does not validate irrigation on a real parcel or calibrate the Wokwi potentiometer. Do not call it a field-trained model.

## Artifacts

- `simulate_training_data.py`: deterministic dataset generator (`seed=2026`).
- `simulation-data/simulated_soil_2h.csv`: **15,360** synthetic observations from **240** distinct soil/weather scenarios (64 rows per scenario).
- `train_simulated.py`: trains a RandomForestRegressor, keeping entire scenario IDs out of training for holdout evaluation.
- `simulation-data/model_simulated.joblib`: **simulation-only** trained model. Oracle's `ai-service` uses it for Wokwi two-hour advice in `AI_MODE=simulation` (verified 2026-11-26); this is not real-field validation. Load only a trusted copy: joblib uses pickle deserialization.
- `simulation-data/simulation_eval.json`: exact evaluation, feature list and CSV hash.
- `tests/test_simulated_dataset.py`: determinism, range, no-pump counterfactual, feature separation, scenario holdout, threshold coverage, actual training.

## What a row means

Inputs available at decision time: current soil **%**, current air temperature **°C**, relative humidity **%**, forecast rain in the next two hours **mm**, forecast two-hour ET₀ **mm**, and cyclic time of day. The label `target_soil_2h` is the simulated soil value **two hours later if the pump remains OFF**. `scenario_id` is used only for grouping/splitting. It is never a model feature. Neither the target nor hidden soil properties are passed to the model.

Each scenario has different hidden soil-water capacity, rain infiltration efficiency, field capacity and drainage coefficient. At each observation the generator independently draws starting soil, weather and rain. A forward **12 × 10-minute** water-balance simulation evolves moisture with temperature/humidity/daylight-dependent evaporation, partial rain infiltration, gravity drainage above field capacity and saturation limits. Forecast rain and ET₀ contain noise relative to the simulator's actual weather. The simulator adds **no irrigation** in the future target window, so the label is appropriate for asking *whether watering will become necessary*.

**Caveat:** The simulator is still a set of mathematical assumptions. The RF learns patterns from *those* assumptions, not truths about the user's garden. Forecast errors, field texture, actual soil wetness and pump response may differ substantially. The project still needs real measurements and a separate field validation before agricultural use.

## Measured held-out results (seed 2026)

The test group comprises **48 wholly unseen scenarios / 3,072 rows**; training used the other **192 scenarios / 12,288 rows**. No random row split shares a scenario across train and test. On that simulation-only holdout:

| Two-hour soil error (percentage points) | MAE |
|---|---:|
| Random Forest | **0.438** |
| Original formula without recent trend (100 mm storage assumption) | **0.534** |
| Persistence (soil stays unchanged) | **0.988** |

For clear-rain conditions with current soil in **30–40%**, the holdout contains **829** rows and **45** true crossings below 30%. RF crossing precision **91.3%**, recall **93.3%**, with **4** false early-water indications in that slice. These are *simulated* numbers, not field accuracy. In the Wokwi demo the RF now drives the cloud's advice when its output is plausible; missing or invalid RF results fall back to the rules. Local rain/forecast rain, tank, fault, cooldown, ESP32 acknowledgment and firmware pump interlocks retain priority. The model's metadata explicitly sets `approved_for_field_control=false`.

## Reproduce

From the project directory in an environment with `requirements.txt` installed:

```bash
python simulate_training_data.py --seed 2026 --scenarios 240 --rows-per-scenario 64 --output simulation-data/simulated_soil_2h.csv
python train.py --output-dir simulation-data
python -m pytest tests/ -q
```

Compare the printed CSV SHA-256 and metrics with `simulation_eval.json` (tiny floating-point rounding variation is possible). `train.py` is the default reproducible entry point; `train_simulated.py` implements training; the former `train.py` is retained as `train_legacy.py` for comparison only. `predict_service.py` loads the trusted model once on startup, never fits it on every MQTT point. The `decision` MQTT measurement includes `source=rf_simulated`, `rules`, or `rules_fallback`, visible in Grafana. A docker-image smoke test with a fake MQTT publisher verified real model inference and signed `prediction`/`cmd` construction; it did not actuate a device. Live ESP32 telemetry was offline at deployment, so a live firmware pump outcome was **not** demonstrated.

## Incoming InfluxDB data: actual label gate, not invented retraining

The separate `trainer` container queries InfluxDB approximately every **5 minutes** (a run's processing time is added to the 300-second sleep), joins a current weather decision with Wokwi sensor telemetry, and only creates a supervised row once a **measured** soil point at `t+2h` exists on the device clock. Polling more often updates the progress counter; it does **not** shorten the two-hour label horizon or make an unlabeled stream trainable. It rejects windows containing pump ON, local rain, gaps/reboots and large manual potentiometer jumps; training still represents *Wokwi*, not field soil dynamics. `train_influx.py` requires at least 500 labeled pairs across 3 distinct continuous sessions and 10 crossings of 30% from the 30–40% band. It trains a **separate** candidate, evaluates on the later full session against persistence, writes its report under the private `training-state` volume, and **never auto-promotes** it. The dashboard shows `training_status` counts, not a fake “trained” badge.

On **2026-11-26 00:44 UTC** the actual database returned **94 telemetry rows, 85 weather decisions, 85 aligned observations, zero mature two-hour pairs**. `retrained=false` was written to InfluxDB and read back; **no Influx-trained model exists**. After switching to the five-minute cadence, separate `training_status` points were read back at **00:50:02Z** and **00:55:03Z**, **301 seconds apart**, each still reporting zero eligible pairs. Some Wokwi soil readings are manually set and there was no continuous eligible two-hour run; collecting more points alone does not cure that limitation.

Run the same audit from the project directory (protected `.env` contains existing read/write tokens; do not paste them into chat):

```bash
python train_influx.py --env-file /path/to/cloud/.env --url https://YOUR-INFLUX-HOST:10000 --output-dir training-data/influx --retrain-candidate --publish-status
```

`training-data/influx/training_status.json` stores counts; `labeled_wokwi_pairs.csv` only appears with real paired outcomes; `model_influx_candidate.joblib` only after the gates pass. The deployed Oracle trainer uses the private Docker Influx hostname and `/state` volume instead of the external HTTPS URL. For real-field use, a physically meaningful sensor/irrigation dataset and forward validation around the decision threshold remain required.
