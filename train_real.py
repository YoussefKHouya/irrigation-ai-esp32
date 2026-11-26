"""Offline, reproducible RF experiment on two Mendeley tomato sectors.

Source: Adamo et al., Mendeley Data v2, DOI 10.17632/c837v6p8ph.2 (CC BY 4.0).
The 2 h target is recomputed from the 10-minute merged grids; the published
preprocessed 24 h target and future-water features are deliberately NOT used.
No live advice/command changes occur when this script runs.
"""
import argparse
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error

DOI = '10.17632/c837v6p8ph.2'
SOURCE_SHA256 = {
    1: '994ae706bf45d83bccfbc77c97977bccf44f7bef939d468d9c1458c680ed2bd3',
    2: '28cb63167aa3648a8b360fe33c8bcf2d54e42b33454557b4cb47ead541d0c4e5',
}
FEATURES = ['soil', 'temp', 'hum', 'hour_sin', 'hour_cos']
HORIZON_STEPS = 12  # 12 * 10 minutes = 2 hours
SPLIT = pd.Timestamp('2025-08-01')


def build_examples(data: pd.DataFrame, sector: int) -> pd.DataFrame:
    """Keep clean, dry, non-irrigated observed 2 h pairs from one regular grid."""
    d = data.sort_values('ts').reset_index(drop=True).copy()
    if not d['ts'].is_unique:
        raise ValueError('duplicate source timestamps')
    d['ts_target'] = d['ts'].shift(-HORIZON_STEPS)
    d['target'] = d['soil_moisture'].shift(-HORIZON_STEPS)
    # Exclude water/rain *after* the input time; neither is a model feature.
    # Their actual values select a dry/no-intervention training cohort only.
    d['future_water'] = d['irrigation_duration_minutes'].shift(-1).rolling(
        HORIZON_STEPS, min_periods=HORIZON_STEPS).sum().shift(-HORIZON_STEPS + 1)
    d['future_rain'] = d['weather_rain'].shift(-1).rolling(
        HORIZON_STEPS, min_periods=HORIZON_STEPS).sum().shift(-HORIZON_STEPS + 1)
    ok = (d['soil_moisture'].between(0, 100) & d['target'].between(0, 100)
          & d['weather_temp'].between(-20, 60) & d['weather_humidity'].between(0, 100)
          & d['irrigation_duration_minutes'].eq(0) & d['future_water'].eq(0)
          & d['future_rain'].lt(0.5)
          & d['ts_target'].sub(d['ts']).eq(pd.Timedelta(hours=2)))
    result = pd.DataFrame({
        'ts': d['ts'], 'ts_target': d['ts_target'], 'sector': sector,
        'soil': d['soil_moisture'], 'temp': d['weather_temp'],
        'hum': d['weather_humidity'],
        'hour_sin': np.sin(2 * np.pi * (d['ts'].dt.hour + d['ts'].dt.minute / 60) / 24),
        'hour_cos': np.cos(2 * np.pi * (d['ts'].dt.hour + d['ts'].dt.minute / 60) / 24),
        'target': d['target'],
    })
    return result.loc[ok].reset_index(drop=True)


def chronological_split(rows: pd.DataFrame, cutoff=SPLIT):
    # A train label never crosses into the test period.
    return rows.loc[rows.ts_target < cutoff].copy(), rows.loc[rows.ts >= cutoff].copy()


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def train(source_dir: Path, output_dir: Path):
    pieces = []
    for sector, digest in SOURCE_SHA256.items():
        path = source_dir / f'dataset_zone_{sector}.csv'
        if sha256(path) != digest:
            raise ValueError(f'{path.name}: differs from published v2 SHA-256')
        pieces.append(build_examples(pd.read_csv(path, parse_dates=['ts']), sector))
    rows = pd.concat(pieces, ignore_index=True).sort_values(['ts', 'sector'])
    tr, te = chronological_split(rows)
    if min(len(tr), len(te)) < 100:
        raise ValueError('too few samples for chronological holdout')
    model = RandomForestRegressor(n_estimators=160, max_depth=12,
                                  min_samples_leaf=6, n_jobs=-1, random_state=42)
    model.fit(tr[FEATURES], tr.target)
    pred = model.predict(te[FEATURES])
    target = te.target.to_numpy()
    persistence = te.soil.to_numpy()
    near = te.soil.between(30, 40)
    report = {
        'source_doi': DOI, 'source_sha256': SOURCE_SHA256,
        'license': 'CC BY 4.0; adapted subset of zones 1 and 2 (open-field tomatoes)',
        'horizon_hours': 2, 'target': 'observed soil moisture at t+2h without intervening irrigation',
        'features': FEATURES, 'split': str(SPLIT.date()),
        'train_rows': len(tr), 'holdout_rows': len(te),
        'holdout_near_30_40': int(near.sum()),
        'holdout_near_30_40_crossings': int((near & te.target.lt(30)).sum()),
        'rf_mae': float(mean_absolute_error(target, pred)),
        'persistence_mae': float(mean_absolute_error(target, persistence)),
        'rf_rmse': float(np.sqrt(mean_squared_error(target, pred))),
        'persistence_rmse': float(np.sqrt(mean_squared_error(target, persistence))),
    }
    # No model is a safe actuator input on a dataset with zero threshold support.
    report['approved_for_live_control'] = bool(
        report['rf_mae'] < report['persistence_mae']
        and report['holdout_near_30_40'] >= 50
        and report['holdout_near_30_40_crossings'] >= 10)
    output_dir.mkdir(parents=True, exist_ok=True)
    rows.to_csv(output_dir / 'real_data_crop.csv', index=False, lineterminator='\n')
    joblib.dump({'model': model, 'features': FEATURES, 'source_doi': DOI,
                 'approved_for_live_control': report['approved_for_live_control']},
                output_dir / 'model_real_candidate.joblib')
    (output_dir / 'model_real_eval.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, required=True, help='Directory with the two original Mendeley v2 zone CSVs')
    parser.add_argument('--output-dir', type=Path, required=True, help='Destination for cropped data, RF candidate, evaluation')
    args = parser.parse_args()
    train(args.source_dir, args.output_dir)
