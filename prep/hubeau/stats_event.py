"""Statistiques d'événement sur les CSV sauvés par hubeau_scan.py save (date_obs,resultat_obs,code_qualification_obs).

  python -I -X utf8 stats_event.py <csv> [<csv> ...]
      max, horodatage du premier max (UTC), médiane, ratio max/médiane, nb de points, plus grand trou.
  python -I -X utf8 stats_event.py --persist <csv> --cutoff 2026-11-22T15:00:00Z --horizon-h 12
      témoin naïf « débit constant » : dernière valeur connue au cutoff, MAE et sous-estimation de la pointe
      sur les valeurs horaires (première obs de chaque heure) des horizon-h heures suivantes.

Unités : Q en l/s et H en mm dans Hub'Eau ; affichage divisé par 1000 (m³/s, m).
Fail-loud : fichier vide ou sans valeur = code 2.
"""
import argparse
import csv
import statistics
import sys
from datetime import datetime, timedelta


def load(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["resultat_obs"] == "":
                continue
            t = datetime.fromisoformat(r["date_obs"].replace("Z", "+00:00"))
            rows.append((t, float(r["resultat_obs"]) / 1000.0))
    rows.sort()
    if not rows:
        print(f"ERREUR {path} : aucune valeur", file=sys.stderr)
        sys.exit(2)
    return rows


def stats(path):
    rows = load(path)
    mx = max(rows, key=lambda x: x[1])
    first = next(r for r in rows if r[1] == mx[1])
    med = statistics.median(v for _, v in rows)
    gap = max((b[0] - a[0] for a, b in zip(rows, rows[1:])), default=timedelta(0))
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    print(f"{name} n={len(rows)} {rows[0][0]:%d/%m %H:%M}→{rows[-1][0]:%d/%m %H:%M} | max={mx[1]:.3f} le {first[0]:%d/%m %H:%M}Z | "
          f"médiane={med:.3f} | ratio={mx[1] / med if med else float('nan'):.2f} | trou max={gap}")


def persist(path, cutoff, horizon_h):
    rows = load(path)
    c = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    past = [r for r in rows if r[0] <= c]
    if not past:
        print("ERREUR aucune obs avant le cutoff", file=sys.stderr)
        sys.exit(2)
    last = past[-1][1]
    fut = {}
    for t, v in rows:
        if c < t <= c + timedelta(hours=horizon_h):
            h = t.replace(minute=0, second=0, microsecond=0)
            fut.setdefault(h, v)
    if not fut:
        print("ERREUR aucune obs après le cutoff", file=sys.stderr)
        sys.exit(2)
    vals = list(fut.values())
    mae = sum(abs(v - last) for v in vals) / len(vals)
    print(f"persistance cutoff={cutoff} dernière={last:.3f} points_horaires={len(vals)} MAE={mae:.2f} "
          f"pointe={max(vals):.3f} sous-estimation={max(vals) - last:.2f}")


ap = argparse.ArgumentParser()
ap.add_argument("csv", nargs="*")
ap.add_argument("--persist")
ap.add_argument("--cutoff")
ap.add_argument("--horizon-h", type=int, default=12)
a = ap.parse_args()
if a.persist:
    persist(a.persist, a.cutoff, a.horizon_h)
for p in a.csv:
    stats(p)
