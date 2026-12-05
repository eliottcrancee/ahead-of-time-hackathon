"""Outils Hub'Eau pour le choix du barrage.

  stations --dept 42 [--riviere Loire]          liste les stations hydro (code, nom, cours d'eau, en service)
  pic --codes K0550010,K0910010 [--g Q,H]       max, date du max, médiane et ratio max/médiane depuis la plus ancienne obs temps réel

  save --codes K0910010 [--g Q,H] --out <dir> [--force]   série temps réel complète en CSV, reprend en sautant les fichiers déjà écrits

Fail-loud : 5 essais par requête (délai 5 s doublé), puis code 2 avec l'URL.
"""
import argparse
import json
import statistics
import sys
import urllib.parse
import urllib.request

B = "https://hubeau.eaufrance.fr/api/v2/hydrometrie"
UA = "kerval-hackathon-prep/1.0 (python urllib)"


def get(url, tries=5):
    """GET JSON avec réessais (délai 5 s doublé) ; échec persistant = code 2 avec l'URL."""
    import time
    delay = 5
    for i in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 — réessai puis sortie explicite
            print(f"RETRY {i + 1}/{tries} {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            time.sleep(delay)
            delay *= 2
    print(f"ERREUR échec après {tries} essais url={url}", file=sys.stderr)
    sys.exit(2)


def stations(a):
    p = {"size": 2000, "format": "json"}
    if a.dept:
        p["code_departement"] = a.dept
    if a.riviere:
        p["libelle_cours_eau"] = a.riviere
    d = get(f"{B}/referentiel/stations?{urllib.parse.urlencode(p)}")
    for s in d.get("data") or []:
        print(f"{s.get('code_station')} | {s.get('libelle_station')} | {s.get('libelle_cours_eau')} | service={s.get('en_service')} | {s.get('libelle_commune')}")
    print(f"n={len(d.get('data') or [])}", file=sys.stderr)


def pic(a):
    for code in a.codes.split(","):
        for g in a.g.split(","):
            url = f"{B}/observations_tr?{urllib.parse.urlencode({'code_entite': code, 'grandeur_hydro': g, 'size': 20000, 'sort': 'asc', 'fields': 'date_obs,resultat_obs'})}"
            vals = []
            while url:
                d = get(url)
                vals += [(r["date_obs"], r["resultat_obs"]) for r in d.get("data") or [] if r.get("resultat_obs") is not None]
                url = d.get("next")
            if not vals:
                print(f"{code} {g} : aucune donnée")
                continue
            mx = max(vals, key=lambda x: x[1])
            med = statistics.median(v for _, v in vals)
            unit = "l/s" if g == "Q" else "mm"
            ratio = (mx[1] / med) if med else float("nan")
            print(f"{code} {g} n={len(vals)} du {vals[0][0][:16]} au {vals[-1][0][:16]} | max={mx[1]:.0f} {unit} le {mx[0][:16]} | médiane={med:.0f} | ratio={ratio:.2f}")


def save(a):
    """Écrit la série temps réel complète (fenêtre ~30 j) de chaque station en CSV : <out>/<code>_<g>.csv."""
    import os
    os.makedirs(a.out, exist_ok=True)
    for code in a.codes.split(","):
        for g in a.g.split(","):
            path = os.path.join(a.out, f"{code}_{g}.csv")
            if os.path.exists(path) and not a.force:
                print(f"{code} {g} déjà présent, ignoré (--force pour réécrire) -> {path}", flush=True)
                continue
            url = f"{B}/observations_tr?{urllib.parse.urlencode({'code_entite': code, 'grandeur_hydro': g, 'size': 20000, 'sort': 'asc', 'fields': 'date_obs,resultat_obs,code_qualification_obs'})}"
            rows = []
            while url:
                d = get(url)
                rows += [(r["date_obs"], r.get("resultat_obs"), r.get("code_qualification_obs")) for r in d.get("data") or []]
                url = d.get("next")
            with open(path + ".part", "w", encoding="utf-8") as f:
                f.write("date_obs,resultat_obs,code_qualification_obs\n")
                for r in rows:
                    f.write(f"{r[0]},{'' if r[1] is None else r[1]},{'' if r[2] is None else r[2]}\n")
            os.replace(path + ".part", path)
            print(f"{code} {g} lignes={len(rows)} -> {path}" + ("" if rows else "  (VIDE)"), flush=True)


ap = argparse.ArgumentParser()
sp = ap.add_subparsers(dest="cmd", required=True)
s3 = sp.add_parser("save")
s3.add_argument("--codes", required=True)
s3.add_argument("--g", default="Q,H")
s3.add_argument("--out", required=True)
s3.add_argument("--force", action="store_true", help="réécrire les fichiers déjà présents")
s1 = sp.add_parser("stations")
s1.add_argument("--dept")
s1.add_argument("--riviere")
s2 = sp.add_parser("pic")
s2.add_argument("--codes", required=True)
s2.add_argument("--g", default="Q,H")
a = ap.parse_args()
{"stations": stations, "pic": pic, "save": save}[a.cmd](a)
