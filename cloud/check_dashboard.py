"""Exécute chaque requête Flux du tableau de bord contre InfluxDB (appareil de test) et signale les erreurs."""
import json, subprocess, sys

d = json.load(open(sys.argv[1]))
ok = bad = 0
for p in d["panels"]:
    for t in p["targets"]:
        flux = (t["query"].replace('"esp32-01"', '"pipeline-test"')
                .replace("v.timeRangeStart", "-30m").replace("v.timeRangeStop", "now()")
                .replace("v.windowPeriod", "10s"))
        r = subprocess.run(["docker", "compose", "exec", "-T", "influxdb", "influx", "query", "--raw", flux],
                           capture_output=True, text=True)
        rows = [l for l in r.stdout.splitlines() if l and not l.startswith("#") and not l.startswith(",result")]
        if r.returncode or "rror" in r.stderr:
            bad += 1
            print(f"ERREUR  {p['title']} [{t['refId']}]: {r.stderr.strip()[:200]}")
        else:
            ok += 1
            print(f"ok ({len(rows):2d} lignes)  {p['title']} [{t['refId']}]")
print(f"\n{ok} requêtes OK, {bad} en erreur")
sys.exit(1 if bad else 0)
