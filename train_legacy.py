"""Entraînement du modèle prédictif : humidité du sol dans 2 h.

Sans jeu de données réel, on génère des données synthétiques avec un
petit simulateur physique (évaporation selon température, lumière et
humidité de l'air ; pluie ; irrigation automatique).
"""
import numpy as np
import pandas as pd
import joblib
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.model_selection import train_test_split

STEP_MIN = 30
HORIZON_STEPS = 4          # 4 x 30 min = 2 h
FEATURES = ["soil", "temp", "hum", "light", "rain", "pump",
            "hour_sin", "hour_cos", "soil_delta"]

rng = np.random.default_rng(42)


def simulate(days=180):
    n = days * 24 * 60 // STEP_MIN
    soil, pump_left = 50.0, 0
    rows = []
    for i in range(n):
        t = i * STEP_MIN / 60
        hour, day = t % 24, int(t // 24)
        temp = 22 + 8 * np.sin((hour - 9) / 24 * 2 * np.pi) \
            + 4 * np.sin(day / 30 * np.pi) + rng.normal(0, 1)
        hum = float(np.clip(60 - 1.5 * (temp - 22) + rng.normal(0, 5), 15, 95))
        light = max(0.0, np.sin((hour - 6) / 12 * np.pi)) * 100 \
            if 6 <= hour <= 18 else 0.0
        light = float(np.clip(light + rng.normal(0, 3), 0, 100))
        rain = float(rng.exponential(3)) if rng.random() < 0.03 else 0.0

        evap = 0.02 * max(temp - 5, 0) * (1 + light / 100) * (1 - hum / 150)
        pump = 1 if (soil < 30 and rain == 0) or pump_left > 0 else 0
        if pump and pump_left == 0:
            pump_left = 2
        elif pump_left > 0:
            pump_left -= 1

        soil = float(np.clip(soil - evap + 2.5 * rain + 8 * pump, 0, 100))
        rows.append(dict(soil=soil, temp=temp, hum=hum, light=light,
                         rain=rain, pump=pump, hour=hour))
    return pd.DataFrame(rows)


def build_features(df):
    df = df.copy()
    df["hour_sin"] = np.sin(2 * np.pi * df["hour"] / 24)
    df["hour_cos"] = np.cos(2 * np.pi * df["hour"] / 24)
    df["soil_delta"] = df["soil"].diff().fillna(0)
    return df


if __name__ == "__main__":
    df = build_features(simulate())
    df["target"] = df["soil"].shift(-HORIZON_STEPS)
    df = df.dropna()

    X, y = df[FEATURES], df["target"]
    # shuffle=False : on teste sur la période la plus récente (série temporelle)
    X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=0.2, shuffle=False)

    model = RandomForestRegressor(n_estimators=200, max_depth=12,
                                  n_jobs=-1, random_state=42)
    model.fit(X_tr, y_tr)

    pred = model.predict(X_te)
    print(f"MAE : {mean_absolute_error(y_te, pred):.2f} points d'humidité")
    print(f"R2  : {r2_score(y_te, pred):.3f}")
    # Référence naïve : "le sol ne change pas"
    print(f"MAE naïve : {mean_absolute_error(y_te, X_te['soil']):.2f}")

    joblib.dump({"model": model, "features": FEATURES}, "model.joblib")
    print("Modèle sauvegardé dans model.joblib")