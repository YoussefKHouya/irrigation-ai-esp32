"""Generate an explicitly SIMULATED two-hour, no-irrigation soil dataset.

This is a reproducible digital-twin *assumption*, not field measurements.
Labels come from a forward 12-step water-balance simulator (evaporation,
infiltration, saturation, drainage) with hidden soil parameters per scenario;
they are NOT copied from weather_decision.py's short formula. Forecast
rain/ET0 are noisy estimates of independently generated actual weather.
"""
import argparse
import math
from pathlib import Path

import numpy as np
import pandas as pd

FEATURES = ['soil', 'temp', 'hum', 'rain_mm', 'et0_mm', 'hour_sin', 'hour_cos']
STEPS = 12


def simulate_two_hours(*, soil, temp, hum, hour, et0_mm, true_rain_mm,
                       capacity_mm, rain_efficiency, field_capacity, drainage):
    """Two-hour counterfactual with pump OFF throughout; output is simulated soil %."""
    if not (0 <= soil <= 100 and 0 <= hum <= 100 and capacity_mm > 0
            and 0 <= true_rain_mm and 0 <= et0_mm):
        raise ValueError('invalid simulator input')
    moisture = float(soil)
    # A short storm in the middle of the window. No irrigation is applied.
    storm_weights = (0, 0, 0, 0.1, 0.3, 0.3, 0.2, 0.1, 0, 0, 0, 0)
    for i in range(STEPS):
        hour_i = (hour + i / 6) % 24
        daylight = max(0.0, math.sin(math.pi * (hour_i - 6) / 12))
        climate = max(0.45, min(1.55, 0.76 + (temp - 20) * 0.012
                                 + (55 - hum) * 0.004 + daylight * 0.14))
        moisture_availability = 0.55 + 0.65 * moisture / 100
        evaporation = et0_mm / STEPS * 100 / capacity_mm * climate * moisture_availability
        infiltrated = (true_rain_mm * storm_weights[i] * 100 / capacity_mm
                      * rain_efficiency * max(0.1, 1 - moisture / 120))
        gravitational_loss = drainage * max(0.0, moisture - field_capacity) ** 1.25 / STEPS
        moisture = max(0.0, min(100.0, moisture - evaporation - gravitational_loss + infiltrated))
    return moisture


def generate_dataset(*, seed=2026, scenarios=240, rows_per_scenario=64):
    if scenarios < 5 or rows_per_scenario < 1:
        raise ValueError('at least five scenarios and one row each are required')
    rng = np.random.default_rng(seed)
    records = []
    for scenario_id in range(scenarios):
        # These soil properties differ between complete scenarios. They are
        # NOT inference features; the held-out scenarios have new values.
        capacity = rng.uniform(27, 85)
        rain_eff = rng.uniform(0.35, 0.9)
        fieldcap = rng.uniform(52, 82)
        drainage = rng.uniform(0.025, 0.14)
        for _ in range(rows_per_scenario):
            band = rng.random()
            soil = (rng.uniform(28, 42) if band < 0.55 else
                    rng.uniform(4, 28) if band < 0.72 else rng.uniform(42, 86))
            hour = rng.uniform(0, 24)
            temp = rng.uniform(12, 39)
            hum = rng.uniform(20, 90)
            daylight = max(0.0, math.sin(math.pi * (hour - 6) / 12))
            actual_et0 = max(0.05, min(1.35, 0.23 + 0.016 * (temp - 16)
                              + 0.003 * (60 - hum) + 0.17 * daylight
                              + rng.normal(0, 0.08)))
            actual_rain = min(8.0, float(rng.gamma(1.5, 1.5))) if rng.random() < 0.3 else 0.0
            forecast_rain = max(0.0, actual_rain * rng.uniform(0.7, 1.3)
                                + (rng.normal(0, 0.12) if actual_rain else 0))
            forecast_et0 = max(0.0, actual_et0 * rng.uniform(0.87, 1.13))
            target = simulate_two_hours(
                soil=soil, temp=temp, hum=hum, hour=hour, et0_mm=actual_et0,
                true_rain_mm=actual_rain, capacity_mm=capacity,
                rain_efficiency=rain_eff, field_capacity=fieldcap, drainage=drainage)
            records.append((scenario_id, soil, temp, hum, forecast_rain,
                            forecast_et0, math.sin(2 * math.pi * hour / 24),
                            math.cos(2 * math.pi * hour / 24), target))
    return pd.DataFrame.from_records(records,
        columns=['scenario_id', *FEATURES, 'target_soil_2h'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=2026)
    parser.add_argument('--scenarios', type=int, default=240)
    parser.add_argument('--rows-per-scenario', type=int, default=64)
    parser.add_argument('--output', type=Path, default=Path('simulated_soil_2h.csv'))
    args = parser.parse_args()
    df = generate_dataset(seed=args.seed, scenarios=args.scenarios,
                          rows_per_scenario=args.rows_per_scenario)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(args.output, index=False, lineterminator='\n')
    print(f'SIMULATED rows={len(df)} scenarios={args.scenarios} seed={args.seed} output={args.output}')
