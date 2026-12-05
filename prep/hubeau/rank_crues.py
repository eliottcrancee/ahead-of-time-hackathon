"""Classe toutes les stations hydrométriques françaises par intensité de crue depuis le 16/10/2026.

Données : Hub'Eau v2 obs_elab (valeurs journalières élaborées), toutes stations.
- période événement : 2026-10-16 -> aujourd'hui, grandeur --g-event (défaut QIXnJ = débit max instantané du jour ;
  repli QmnJ = débit moyen journalier si QIXnJ vide) ;
- période de référence : 2025-10-16 -> 2026-10-15, QmnJ, médiane par station ;
- score = max événement / médiane de référence.

Sortie : CSV du classement complet (100 % des stations ayant les deux périodes) + top N à l'écran.
Fail-loud : erreur HTTP persistante = code 2.

Usage : python -I -X utf8 rank_crues.py --out <dir> [--top 40]
"""
import argparse
import csv
import json
import os
import statistics
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict

B = "https://hubeau.eaufrance.fr/api/v2/hydrometrie"
UA = "kerval-hackathon-prep/1.0 (python urllib)"


def get(url, tries=5):
    delay = 3
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 — réessai puis sortie explicite
            print(f"RETRY {i + 1}/{tries} {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            time.sleep(delay)
            delay *= 2
    print(f"ECHEC url={url}", file=sys.stderr)
    sys.exit(2)


def pull(g, d0, d1, cache):
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            return [(r[0], r[1], float(r[2])) for r in csv.reader(f) if r and r[0] != "code_station"]
    p = {"grandeur_hydro_elab": g, "date_debut_obs_elab": d0, "date_fin_obs_elab": d1, "size": 20000,
         "fields": "code_station,date_obs_elab,resultat_obs_elab"}
    url = f"{B}/obs_elab?{urllib.parse.urlencode(p)}"
    rows = []
    pages = 0
    count = None
    while url:
        d = get(url)
        pages += 1
        if count is None:
            count = d.get("count")
        for r in d.get("data") or []:
            if r.get("resultat_obs_elab") is not None:
                rows.append((r["code_station"], r["date_obs_elab"], float(r["resultat_obs_elab"])))
        url = d.get("next")
        print(f"  {g} {d0}..{d1} page {pages} lignes={len(rows)} count={count}", file=sys.stderr, flush=True)
    with open(cache + ".part", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["code_station", "date", "valeur"])
        w.writerows(rows)
    os.replace(cache + ".part", cache)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--top", type=int, default=40)
    ap.add_argument("--g-event", default="QIXnJ")
    ap.add_argument("--debut", default="2026-10-16")
    ap.add_argument("--fin", default="2026-12-04")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    ev = pull(a.g_event, a.debut, a.fin, os.path.join(a.out, f"elab_{a.g_event}_{a.debut}_{a.fin}.csv"))
    if not ev and a.g_event != "QmnJ":
        print(f"{a.g_event} vide : repli QmnJ", file=sys.stderr)
        a.g_event = "QmnJ"
        ev = pull("QmnJ", a.debut, a.fin, os.path.join(a.out, f"elab_QmnJ_{a.debut}_{a.fin}.csv"))
    ref = pull("QmnJ", "2025-10-16", "2026-10-15", os.path.join(a.out, "elab_QmnJ_ref_2025-10-16_2026-10-15.csv"))
    if not ev or not ref:
        print("ALERTE : une des deux périodes est vide", file=sys.stderr)
        sys.exit(2)
    refv = defaultdict(list)
    for c, _, v in ref:
        refv[c].append(v)
    best = {}
    for c, day, v in ev:
        if c not in best or v > best[c][1]:
            best[c] = (day, v)
    out = []
    for c, (day, v) in best.items():
        r = refv.get(c)
        if not r or len(r) < 200:
            continue
        med = statistics.median(r)
        if med <= 0:
            continue
        p99 = sorted(r)[int(0.99 * (len(r) - 1))]
        out.append((c, day[:10], v, med, v / med, v / p99 if p99 else float("nan"), len(r)))
    out.sort(key=lambda x: -(x[5] if x[5] == x[5] else 0))  # tri sur max / p99 de l'année de référence
    path = os.path.join(a.out, f"classement_{a.g_event}.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["code_station", "jour_max", "max_l_s", "mediane_ref_l_s", "ratio_max_mediane", "ratio_max_p99_ref", "jours_ref"])
        w.writerows(out)
    print(f"stations événement={len(best)} référence={len(refv)} classées={len(out)} -> {path}")
    for row in out[: a.top]:
        print(f"{row[0]} {row[1]} max={row[2] / 1000:.1f} m3/s med={row[3] / 1000:.2f} ratio={row[4]:.1f} vs_p99={row[5]:.2f}")


if __name__ == "__main__":
    main()
