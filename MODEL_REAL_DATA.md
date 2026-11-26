# Real-data Random Forest experiment — NOT active in pump control

Source: Tommaso Adamo et al., *Soil Moisture, Irrigation Actuator and Weather Dataset from a Multi-Sector Precision-Irrigation*, Mendeley Data v2, DOI **10.17632/c837v6p8ph.2**, https://data.mendeley.com/datasets/c837v6p8ph/2 . The source is CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/); this project crops/derives its data and does not claim author endorsement.

## What was actually done

- Downloaded and SHA-256-verified only the two **merged 10-minute CSVs** for sectors 1 and 2 (open-field tomato); no 481 MB raw export or precomputed 24-hour target was used. Source SHA-256 values and provenance are in `train_real.py` and `real-data-candidate/model_real_eval.json`.
- Reconstructed a **2-hour** label from the source's soil probe at precisely 12 ten-minute bins after each input. Kept valid 0–100% current/target soil observations with valid current weather temperature and humidity; excluded current/future valve activity and future precipitation ≥0.5 mm. The source's future-water and 24-hour target fields are **not** features. Future recorded rain and water are used only for cohort selection, never supplied as an inference input.
- Fitted a 160-tree RandomForestRegressor on current soil, weather temperature/humidity, and cyclic hour. Used a temporal split at August 1, 2025 with a 2-hour target embargo. Saved the eligible crop, model candidate and evaluation beside this note. The sources' weather columns are ERA5 historical reanalysis, **not** the live Open-Meteo forecast; no equivalence of Italian farm sensors to a Wokwi potentiometer has been established.

## Holdout result (actual run)

| Metric | Real-data RF | Trivial prediction `soil(t+2h) = soil(t)` |
|---|---:|---:|
| Mean absolute error, percentage points | **3.840** | **0.238** |
| RMSE, percentage points | **4.789** | **0.987** |

Training rows: **2,594**. Held-out rows: **10,623**. Held-out current soil **30–40%**: **0 rows**; held-out crossings below the project's **30%** threshold: **0**. This farm's soil readings were often flat for two hours and drifted across the season. The model loses badly to persistence and has **no evidence for early watering near the threshold**. A good-looking training score or an invented random split would conceal this. The decision gate `approved_for_live_control` is therefore **false**.

## Consequence

**Do not replace the active simulation-trained RF with this candidate.** The Oracle service uses a separate RF trained on explicitly simulated pump-OFF outcomes (`SIMULATION_DATASET.md`); weather/rain rules and ESP32 safety interlocks still govern control. This real-data experiment is not promoted, and the old synthetic RF remains comparison-only. The new `model_real_candidate.joblib` is an offline experiment, *not* a deployed AI controller. A serialized joblib model must be loaded only from a trusted project artifact.

To make an RF **trained on real measured soil** responsible for early watering, we need real, calibrated examples spanning the project's 30–40% decision band, valid two-hour targets with no future intervention, a forward-time holdout with enough actual 30% crossings, and error / crossing performance at least competitive with a no-change baseline. A Wokwi-only dataset may support a **clearly labeled simulation experiment**, but would not become field-validated merely by using a Random Forest.

## Reproduce

Download only `dataset_zone_1.csv` and `dataset_zone_2.csv` from the Mendeley v2 page into one directory. Their SHA-256 hashes are verified before training. Then, in a Python environment with this project's `requirements.txt`:

```bash
python train_real.py --source-dir /path/to/two/CSVs --output-dir real-data-candidate
python -m pytest tests/test_train_real.py -q
```

Run `python -m pytest -q` to execute the full suite. Never load an unknown `.joblib` as a harmless data file: it is pickle-based code deserialization.
