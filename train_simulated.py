"""Train and evaluate a Random Forest on the *synthetic* soil simulator.

Held-out unit = complete soil/weather scenario, NOT random rows. Model is a
simulation candidate, not a calibrated field model or a deployed controller.
"""
import argparse
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, precision_score, recall_score

from simulate_training_data import FEATURES


def split_scenarios(data):
    if len(set(data.scenario_id)) < 5:
        raise ValueError('need at least five scenarios for an independent holdout')
    test = data.scenario_id.mod(5).eq(0)
    train, held = data.loc[~test].copy(), data.loc[test].copy()
    if train.empty or held.empty or set(train.scenario_id) & set(held.scenario_id):
        raise ValueError('invalid scenario holdout')
    return train, held


def train_and_evaluate(data, *, trees=160):
    if data[FEATURES + ['target_soil_2h']].isna().any().any():
        raise ValueError('missing feature or target')
    if not data.soil.between(0, 100).all() or not data.target_soil_2h.between(0, 100).all():
        raise ValueError('soil values outside 0–100')
    tr, te = split_scenarios(data)
    model = RandomForestRegressor(n_estimators=trees, max_depth=16,
                                  min_samples_leaf=3, n_jobs=-1, random_state=42)
    model.fit(tr[FEATURES], tr.target_soil_2h)
    target = te.target_soil_2h.to_numpy()
    pred = np.clip(model.predict(te[FEATURES]), 0, 100)
    baseline = te.soil.to_numpy()
    # The project's original rule without a recent sensor trend, using 100 mm
    # assumed water storage; this is comparison only, not a training label.
    formula = np.clip(te.soil - te.et0_mm + te.rain_mm, 0, 100).to_numpy()
    near = te.soil.between(30, 40) & te.rain_mm.lt(0.5)
    crossing = te.target_soil_2h.lt(30)
    eligible = near.to_numpy()
    actual = crossing.to_numpy()[eligible]
    predicted = pred[eligible] < 30
    report = {
        'source': 'SIMULATED digital twin; no measured farm outcomes',
        'training_rows': len(tr), 'holdout_rows': len(te),
        'train_scenarios': int(tr.scenario_id.nunique()),
        'test_scenarios': int(te.scenario_id.nunique()),
        'features': FEATURES, 'horizon_hours': 2,
        'rf_mae': float(mean_absolute_error(target, pred)),
        'persistence_mae': float(mean_absolute_error(target, baseline)),
        'formula_mae': float(mean_absolute_error(target, formula)),
        'rf_rmse': float(np.sqrt(mean_squared_error(target, pred))),
        'near_threshold_rows': int(eligible.sum()),
        'threshold_crossings': int(actual.sum()),
        'crossing_precision': float(precision_score(actual, predicted, zero_division=0)),
        'crossing_recall': float(recall_score(actual, predicted, zero_division=0)),
        'false_early_watering': int((predicted & ~actual).sum()),
        'approved_for_field_control': False,
    }
    return model, report


def train_file(input_path, output_dir, *, trees=160):
    data = pd.read_csv(input_path)
    model, report = train_and_evaluate(data, trees=trees)
    report['dataset_sha256'] = hashlib.sha256(input_path.read_bytes()).hexdigest()
    report['seed_and_scenario_generator'] = 'simulate_training_data.py --seed 2026 --scenarios 240 --rows-per-scenario 64'
    output_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump({'model': model, 'features': FEATURES,
                 'simulation_only': True, 'approved_for_field_control': False,
                 'dataset_sha256': report['dataset_sha256']}, output_dir / 'model_simulated.joblib', compress=3)
    (output_dir / 'simulation_eval.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    train_file(args.input, args.output_dir)
