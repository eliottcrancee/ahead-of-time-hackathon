"""Aspiration Hub'Eau hydrométrie temps réel (API v2 observations_tr), toutes stations.

Pourquoi : la rétention de observations_tr est glissante (~30 jours, mesuré le 2026-12-04 :
plus ancienne obs Q = 2026-11-04T20:50Z). Chaque heure de retard perd une heure d'historique.

Méthode :
- fenêtres de WINDOW_H heures, de la plus ancienne disponible à maintenant, plus anciennes d'abord ;
- Q (débit, l/s) et H (hauteur, mm) traitées en parallèle ;
- pagination par curseur (lien `next`), size=20000 ;
- un fichier CSV.gz par fenêtre, écrit en .part puis renommé : relance = reprise (fenêtres faites sautées) ;
- manifest.jsonl : lignes écrites contre `count` annoncé par l'API (écart = alerte, pas de silence) ;
- échec persistant d'une fenêtre = code de sortie 2 et fenêtre listée dans failed.jsonl.

Usage : python -I -X utf8 fetch_hubeau_tr.py --out D:/data/hackathon-mistral-amont/hubeau-tr [--workers 4]
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://hubeau.eaufrance.fr/api/v2/hydrometrie/observations_tr"
STATIONS_URLS = [
    "https://hubeau.eaufrance.fr/api/v2/hydrometrie/referentiel/stations",
    "https://hubeau.eaufrance.fr/api/v1/hydrometrie/referentiel/stations",
]
FIELDS = "code_station,date_obs,resultat_obs"
PAGE = 20000
WINDOW_H = 6
UA = "kerval-hackathon-prep/1.0 (python urllib)"
LOCK = threading.Lock()


def log(out, msg):
    line = f"{dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}"
    with LOCK:
        print(line, flush=True)
        with open(os.path.join(out, "fetch.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")


def append_jsonl(out, name, obj):
    with LOCK:
        with open(os.path.join(out, name), "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def get_json(url, out, tries=6):
    delay = 2.0
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as r:
                status = r.status
                body = r.read()
            if status not in (200, 206):
                raise RuntimeError(f"HTTP {status}")
            return json.loads(body.decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, RuntimeError,
                json.JSONDecodeError, ConnectionError, OSError) as e:
            last = e
            log(out, f"RETRY {i + 1}/{tries} {type(e).__name__}: {e} url={url[:160]}")
            time.sleep(delay)
            delay = min(delay * 2, 60)
    raise RuntimeError(f"ECHEC après {tries} essais : {last} url={url[:200]}")


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def oldest_obs(g, out):
    q = urllib.parse.urlencode({"grandeur_hydro": g, "sort": "asc", "size": 1, "fields": FIELDS})
    d = get_json(f"{BASE}?{q}", out)
    if not d.get("data"):
        raise RuntimeError(f"Aucune observation {g} : réponse vide")
    return dt.datetime.strptime(d["data"][0]["date_obs"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc), d.get("count")


def fetch_window(g, t0, t1, out):
    gdir = os.path.join(out, g)
    name = f"{g}_{t0.strftime('%Y%m%dT%H')}.csv.gz"
    final = os.path.join(gdir, name)
    if os.path.exists(final):
        return ("skip", g, name, 0)
    part = final + ".part"
    q = urllib.parse.urlencode({
        "grandeur_hydro": g,
        "date_debut_obs": iso(t0),
        "date_fin_obs": iso(t1 - dt.timedelta(seconds=1)),
        "sort": "asc",
        "size": PAGE,
        "fields": FIELDS,
    })
    url = f"{BASE}?{q}"
    rows = 0
    pages = 0
    api_count = None
    with gzip.open(part, "wt", encoding="utf-8", newline="") as f:
        f.write("code_station,date_obs,resultat_obs\n")
        while url:
            d = get_json(url, out)
            pages += 1
            if api_count is None:
                api_count = d.get("count")
            for r in d.get("data") or []:
                v = r.get("resultat_obs")
                f.write(f"{r.get('code_station')},{r.get('date_obs')},{'' if v is None else v}\n")
                rows += 1
            url = d.get("next")
    os.replace(part, final)
    status = "ok" if (api_count is None or api_count == rows) else "count_mismatch"
    append_jsonl(out, "manifest.jsonl", {
        "grandeur": g, "debut": iso(t0), "fin_exclue": iso(t1), "fichier": f"{g}/{name}",
        "lignes": rows, "count_api": api_count, "pages": pages, "statut": status,
        "aspire_le": iso(dt.datetime.now(dt.timezone.utc)),
    })
    return (status, g, name, rows)


def fetch_stations(out):
    final = os.path.join(out, "stations.json")
    if os.path.exists(final):
        return
    for base in STATIONS_URLS:
        try:
            url = f"{base}?{urllib.parse.urlencode({'size': 10000, 'format': 'json'})}"
            allrows = []
            while url:
                d = get_json(url, out, tries=3)
                allrows.extend(d.get("data") or [])
                url = d.get("next")
            with open(final, "w", encoding="utf-8") as f:
                json.dump({"source": base, "n": len(allrows), "data": allrows}, f, ensure_ascii=False)
            log(out, f"STATIONS {len(allrows)} depuis {base}")
            return
        except Exception as e:  # noqa: BLE001 — on logue et on tente l'autre version, échec final = alerte
            log(out, f"STATIONS échec {base} : {e}")
    log(out, "ALERTE stations : aucune source n'a répondu")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--grandeurs", default="Q,H")
    a = ap.parse_args()
    out = a.out
    os.makedirs(out, exist_ok=True)
    gs = [g.strip() for g in a.grandeurs.split(",") if g.strip()]
    for g in gs:
        os.makedirs(os.path.join(out, g), exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    tasks = []
    for g in gs:
        start, total = oldest_obs(g, out)
        log(out, f"DEBUT {g} plus ancienne obs {iso(start)} count_total={total}")
        t = start.replace(minute=0, second=0, microsecond=0)
        t = t.replace(hour=(t.hour // WINDOW_H) * WINDOW_H)
        while t < now:
            tasks.append((t, g))
            t += dt.timedelta(hours=WINDOW_H)
    tasks.sort()  # plus anciennes d'abord, Q et H entrelacées
    log(out, f"PLAN {len(tasks)} fenêtres de {WINDOW_H} h, {a.workers} workers")
    failed = 0
    done_rows = 0
    with cf.ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(fetch_window, g, t, t + dt.timedelta(hours=WINDOW_H), out): (g, t) for t, g in tasks}
        for i, fu in enumerate(cf.as_completed(futs), 1):
            g, t = futs[fu]
            try:
                status, g, name, rows = fu.result()
                done_rows += rows
                if status != "skip":
                    log(out, f"[{i}/{len(tasks)}] {status} {name} lignes={rows} cumul={done_rows}")
            except Exception as e:  # noqa: BLE001 — fenêtre en échec : listée, code de sortie non nul
                failed += 1
                log(out, f"[{i}/{len(tasks)}] ECHEC {g} {iso(t)} : {e}")
                append_jsonl(out, "failed.jsonl", {"grandeur": g, "debut": iso(t), "erreur": str(e)})
    fetch_stations(out)
    log(out, f"FIN fenêtres={len(tasks)} échecs={failed} lignes={done_rows}")
    sys.exit(2 if failed else 0)


if __name__ == "__main__":
    main()
