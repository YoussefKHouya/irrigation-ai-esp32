"""Read Wokwi telemetry from InfluxDB and label it only after 2 device-clock hours.

A Random Forest does NOT learn a supervised 2 h target from a new sensor point
until a later measured point exists. Wokwi potentiometer movement is not field
soil physics. No retrained model is auto-promoted into the live service.
"""
import argparse
import csv
from datetime import datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import urllib.parse
import urllib.request

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error

from simulate_training_data import FEATURES

SAFE_NAME = re.compile(r'^[a-zA-Z0-9_-]{1,80}$')
HORIZON_S = 7200


def _flux_csv_to_frame(text):
    header, rows = None, []
    for row in csv.reader(io.StringIO(text)):
        if not row or row[0].startswith('#'):
            continue
        if '_time' in row:
            header = row
        elif header and len(row) == len(header):
            rows.append(dict(zip(header, row)))
    return pd.DataFrame(rows)


def fetch_influx(url, token, device='esp32-01', bucket='irrigation', org='irrigation', days=30):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != 'https' and not (parsed.scheme == 'http' and
            (parsed.hostname in ('localhost', '127.0.0.1') or
             (parsed.hostname == 'influxdb' and parsed.port == 8086)))):
        raise ValueError('Influx token requires HTTPS or private local Influx HTTP')
    if not token or not all(SAFE_NAME.fullmatch(x) for x in (device, bucket, org)):
        raise ValueError('missing token or invalid device/bucket/org')
    if not 1 <= days <= 30:
        raise ValueError('query window must be 1..30 days')

    def query(measurement, fields):
        flux = (f'from(bucket:"{bucket}") |> range(start:-{days}d) '
                f'|> filter(fn:(r)=>r._measurement=="{measurement}" and r.device=="{device}" '
                f'and contains(value:r._field,set:{json.dumps(fields)})) '
                '|> pivot(rowKey:["_time","device"],columnKey:["_field"],valueColumn:"_value") '
                '|> sort(columns:["_time"],desc:true) |> limit(n:20000) |> sort(columns:["_time"])')
        endpoint = url.rstrip('/') + '/api/v2/query?' + urllib.parse.urlencode({'org': org})
        req = urllib.request.Request(endpoint, data=flux.encode(), method='POST', headers={
            'Authorization': 'Token ' + token, 'Content-Type': 'application/vnd.flux',
            'Accept': 'application/csv'})
        with urllib.request.urlopen(req, timeout=30) as r:
            return _flux_csv_to_frame(r.read().decode('utf-8'))
    return (query('telemetry', ['soil', 'temp', 'hum', 'pump', 'rain', 'tank', 'ts']),
            query('decision', ['soil', 'rain_mm', 'et0_mm']))


def write_training_status(url, token, device, status, bucket='irrigation', org='irrigation'):
    """Publish the audit counts, including zero, without calling that training."""
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != 'https' and not (parsed.scheme == 'http' and
            (parsed.hostname in ('localhost', '127.0.0.1') or
             (parsed.hostname == 'influxdb' and parsed.port == 8086)))):
        raise ValueError('Influx token requires HTTPS or private local Influx HTTP')
    if not token or not all(SAFE_NAME.fullmatch(x) for x in (device, bucket, org)):
        raise ValueError('missing write token or invalid device/bucket/org')
    fields = ['telemetry_points', 'decision_points', 'aligned_observations',
              'mature_labeled_pairs', 'retrained']
    line = ('training_status,device=' + device + ',origin=influx_wokwi '
            + ','.join(f'{name}={int(status[name])}i' for name in fields))
    endpoint = url.rstrip('/') + '/api/v2/write?' + urllib.parse.urlencode(
        {'org': org, 'bucket': bucket, 'precision': 's'})
    req = urllib.request.Request(endpoint, data=line.encode(), method='POST', headers={
        'Authorization': 'Token ' + token, 'Content-Type': 'text/plain; charset=utf-8'})
    with urllib.request.urlopen(req, timeout=30) as response:
        if response.status != 204:
            raise RuntimeError('unexpected Influx write response')


def assemble_observations(telemetry, decisions):
    """Join only a contemporaneous forecast to its matching soil observation."""
    if telemetry.empty or decisions.empty:
        return pd.DataFrame()
    t = telemetry.copy()
    d = decisions.copy()
    t['received_at'] = pd.to_datetime(t['_time'], utc=True, errors='coerce')
    d['decision_at'] = pd.to_datetime(d['_time'], utc=True, errors='coerce')
    for col in ('soil', 'temp', 'hum', 'pump', 'rain', 'tank', 'ts'):
        t[col] = pd.to_numeric(t[col], errors='coerce') if col in t else np.nan
    for col in ('soil', 'rain_mm', 'et0_mm'):
        d[col] = pd.to_numeric(d[col], errors='coerce') if col in d else np.nan
    d = d.rename(columns={'soil': 'decision_soil'})
    t = t.dropna(subset=['received_at', 'soil', 'temp', 'hum', 'pump', 'rain', 'tank', 'ts'])
    d = d.dropna(subset=['decision_at', 'decision_soil', 'rain_mm', 'et0_mm'])
    if t.empty or d.empty:
        return pd.DataFrame()
    merged = pd.merge_asof(t.sort_values('received_at'), d.sort_values('decision_at')[
        ['decision_at', 'decision_soil', 'rain_mm', 'et0_mm']],
        left_on='received_at', right_on='decision_at', direction='nearest',
        tolerance=pd.Timedelta(seconds=30))
    mismatch = (merged.soil - merged.decision_soil).abs() > 0.35
    merged.loc[mismatch, ['rain_mm', 'et0_mm']] = np.nan
    return merged


def build_labeled_pairs(observations):
    """Use strictly contiguous, pump-off, non-wet sensor runs; never invent labels."""
    cols = ['origin', 'session_id', 'received_at', 'device_ts', *FEATURES, 'target_soil_2h']
    if observations.empty:
        return pd.DataFrame(columns=cols)
    d = observations.sort_values('received_at').reset_index(drop=True)
    sessions, current = [], []
    def close():
        if current:
            sessions.append(current.copy())
            current.clear()
    for _, r in d.iterrows():
        ts = r['ts']
        ok = (np.isfinite(ts) and ts >= 1700000000 and r['soil'] >= 0 and r['soil'] <= 100
              and -20 <= r['temp'] <= 60 and 0 <= r['hum'] <= 100
              and r['pump'] == 0 and 0 <= r['rain'] < 5 and r['tank'] > 15
              and 0 <= r['rain_mm'] and 0 <= r['et0_mm'])
        if not ok:
            close()
            continue
        if current:
            last = current[-1]
            gap = ts - last['ts']
            host_gap = (r['received_at'] - last['received_at']).total_seconds()
            if (not 0 < gap <= 60 or not 0 < host_gap <= 240
                    or abs(r['soil'] - last['soil']) > 1.5):
                close()  # restart, offline gap or manually dragged Wokwi knob
        current.append(r)
    close()
    out = []
    for session_id, session in enumerate(sessions):
        if len(session) < 100:
            continue
        times = np.array([r['ts'] for r in session])
        for index, start in enumerate(session):
            target_time = start['ts'] + HORIZON_S
            at = int(np.searchsorted(times, target_time))
            if at >= len(session) or abs(times[at] - target_time) > 30 or at - index < 100:
                continue
            end = session[at]
            hour = datetime.fromtimestamp(start['ts'], timezone.utc)
            fraction = hour.hour + hour.minute / 60 + hour.second / 3600
            values = {
                'origin': 'influx_wokwi', 'session_id': session_id,
                'received_at': str(start['received_at']), 'device_ts': int(start['ts']),
                'soil': float(start['soil']), 'temp': float(start['temp']),
                'hum': float(start['hum']), 'rain_mm': float(start['rain_mm']),
                'et0_mm': float(start['et0_mm']),
                'hour_sin': math.sin(2 * math.pi * fraction / 24),
                'hour_cos': math.cos(2 * math.pi * fraction / 24),
                'target_soil_2h': float(end['soil']),
            }
            out.append(values)
    return pd.DataFrame(out, columns=cols)


def train_candidate(pairs, output_dir):
    """Train a separate Wokwi-only candidate; never replace the deployed model."""
    if (len(pairs) < 500 or pairs.session_id.nunique() < 3
            or int(((pairs.soil >= 30) & (pairs.soil < 40)
                    & (pairs.target_soil_2h < 30)).sum()) < 10):
        raise ValueError('not enough independently labeled Wokwi data for retraining')
    sessions = sorted(pairs.session_id.unique())
    tr = pairs.loc[pairs.session_id.isin(sessions[:-1])]
    te = pairs.loc[pairs.session_id == sessions[-1]]
    if len(te) < 40:
        raise ValueError('holdout session too short')
    model = RandomForestRegressor(n_estimators=120, min_samples_leaf=5,
                                  max_depth=12, random_state=42, n_jobs=-1)
    model.fit(tr[FEATURES], tr.target_soil_2h)
    mae = float(mean_absolute_error(te.target_soil_2h, model.predict(te[FEATURES])))
    baseline = float(mean_absolute_error(te.target_soil_2h, te.soil))
    report = {'origin': 'influx_wokwi_supervised', 'labeled_pairs': len(pairs),
              'train_sessions': len(sessions) - 1, 'test_sessions': 1,
              'rf_mae': mae, 'persistence_mae': baseline,
              'promoted': False, 'field_validated': False}
    output_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump({'model': model, 'features': FEATURES, 'simulation_only': True,
                 'approved_for_field_control': False, 'origin': report['origin']},
                output_dir / 'model_influx_candidate.joblib', compress=3)
    (output_dir / 'influx_eval.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default=os.getenv('INFLUX_URL', 'http://127.0.0.1:8086'))
    parser.add_argument('--env-file', type=Path, help='Protected cloud/.env; reads only Influx read/write tokens')
    parser.add_argument('--device', default=os.getenv('DEVICE_ID', 'esp32-01'))
    parser.add_argument('--output-dir', type=Path, default=Path('training-data/influx'))
    parser.add_argument('--retrain-candidate', action='store_true')
    parser.add_argument('--publish-status', action='store_true', help='write honest training_status counts to InfluxDB')
    args = parser.parse_args(argv)
    token = os.getenv('INFLUX_READ_TOKEN')
    write_token = os.getenv('INFLUX_WRITE_TOKEN')
    if args.env_file:
        settings = dict(line.split('=', 1) for line in args.env_file.read_text().splitlines()
                        if '=' in line and not line.startswith('#'))
        token = settings.get('INFLUX_READ_TOKEN')
        write_token = settings.get('INFLUX_WRITE_TOKEN')
    telemetry, decisions = fetch_influx(args.url, token, args.device)
    observations = assemble_observations(telemetry, decisions)
    pairs = build_labeled_pairs(observations)
    status = {'source': 'InfluxDB Wokwi (not a field sensor)',
              'telemetry_points': len(telemetry), 'decision_points': len(decisions),
              'aligned_observations': int(observations.rain_mm.notna().sum()) if not observations.empty else 0,
              'mature_labeled_pairs': len(pairs), 'retrained': False}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if not pairs.empty:
        pairs.to_csv(args.output_dir / 'labeled_wokwi_pairs.csv', index=False, lineterminator='\n')
    if args.retrain_candidate:
        try:
            status['candidate_evaluation'] = train_candidate(pairs, args.output_dir)
            status['retrained'] = True
        except ValueError as exc:
            status['not_retrained_reason'] = str(exc)
    (args.output_dir / 'training_status.json').write_text(json.dumps(status, indent=2) + '\n')
    if args.publish_status:
        write_training_status(args.url, write_token, args.device, status)
    print(json.dumps(status, indent=2))
    return status


if __name__ == '__main__':
    main()
