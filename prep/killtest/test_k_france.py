"""Test K : FRANCE. Timestral contre 4 références sur les débits horaires Hub'Eau autour de Génissiat, Vouglans, Villerest.

RÈGLE FIGÉE AVANT TOUT CALCUL (2026-12-04 ~22:35 heure de Paris). Après le 1er run : corrections de bug seulement,
journalisées dans CHANGELOG en bas de ce fichier. Adapté de 2026-12-03-.../tests-locaux/test_j_barrages.py (test J).
- Données : CSV Hub'Eau observations_tr sauvés par data/hubeau_scan.py save (Q en l/s -> m³/s). Grille horaire UTC,
  valeur = moyenne des obs de l'heure, NaN si aucune. G0 = 2026-11-05 00:00Z (la fenêtre Hub'Eau glisse : sha256, nb de
  lignes, min/max horodatage de chaque CSV écrits dans le JSON = données gelées).
- Séries : SERIES ci-dessous, 9 débits. Verdict sur TOUTES les séries avec >= 50 cellules (rôles amont/aval incertains
  sur des fleuves équipés en chaîne : on ne trie pas). Médianes par groupe de barrage = information.
- Banque de prévisions : origine o horaire de O_FIRST = 06/11 00:00Z à n-1, contexte = 672 h max (complété de NaN à
  gauche), horizons 1..12 h ; fc[s, o, h] prévoit Y[o+h]. Cibles >= n ignorées.
- Survie : origines o % 3 == 0, horizons 1..6 h, cibles >= TEST0 = 16/11 00:00Z (toutes >= 16/10). Cellule notée ssi
  vérité, Timestral, P, L24, MH7, S7 finis et Y[o-1] fini.
  Références pour la cible t : P = Y[o-1] (persistance) ; L24 = Y[t-24] ; MH7 = médiane des Y[t-24k], k=1..7, au moins
  5 finies ; S7 = Y[t-168]. M4 (médiane 4 semaines du test J) impossible : ~30 j d'historique (écart déclaré).
  r = MAE_T / MAE_ref par série. SURVIT ssi médiane des r <= 0,95 contre CHACUNE de P, L24, MH7, S7 ; MEURT sinon ;
  NON TESTABLE si N < 3.
- Échecs Timestral bruyants : par série, origines où le contexte finit sur une valeur finie mais la prévision n'est pas
  finie, et cellules perdues pour cette seule raison.
- Bloc crue (INFORMATION, N <= 5) : séries des groupes genissiat et vouglans ; origines horaires du 21/11 12:00Z au
  24/11 00:00Z inclus, horizons 1..12 h, cellules avec vérité, Timestral et P finis. Critère déclaré : médiane des
  MAE_T / MAE_P <= 0,95. Pointe : heure tp du max horaire des cibles 21/11 12:00Z..24/11 12:00Z ; pour L = 1, 3, 6, 12 h
  d'avance : T = fc[tp-L+1, L-1], P = Y[tp-L], vérité Y[tp].
  Illustration seulement (choisie après coup par le run Astra) : V126402401, origine 22/11 16:00Z (= dernière obs 15:00Z).
- Détecteur (copie du test J, horizon 6 h) : R_t = |y_t - f_t|, f_t = prévision à 6 h d'avance (Timestral) ou y_{t-6}
  (persistance). Seuil par série = 99e centile de R sur les cibles 06/11..15/11. Attaques injectées sur cibles >= 16/11,
  départs 00:00/12:00Z : FIGÉ y'=y_{s-1} 6 h ; LÂCHER y'=1,5*y 3 h. Détecté ssi au moins une alerte dans la fenêtre.

Usage : HF_HUB_OFFLINE=1 python -I -X utf8 test_k_france.py <data_dir> <repo_id> <revision> <out_json>
"""
import datetime as dt
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

torch.set_num_threads(6)
from timestral import TimestralForecaster  # noqa: E402

T0 = time.time()
data_dir, repo, rev, out_json = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])
UTC = dt.timezone.utc
# (groupe, code, libellé Hub'Eau, rôle estimé)
SERIES = [
    ("genissiat", "V100001002", "Rhône à Pougny", "amont Génissiat (aval Chancy-Pougny)"),
    ("genissiat", "V102002001", "Rhône à Surjoux", "aval proche Génissiat"),
    ("genissiat", "V126402401", "Rhône à Anglefort, Entrant Chautagne", "aval Génissiat et Seyssel, inclut le Fier"),
    ("vouglans", "V231000201", "Ain à Pont-de-Poitte", "amont Vouglans"),
    ("vouglans", "V271201001", "Ain à Pont-d'Ain", "aval éloigné de la chaîne de l'Ain, rôle estimé"),
    ("villerest", "K060001001", "Loire à St-Just-St-Rambert, barrage de Grangent", "aval Grangent, amont Villerest"),
    ("villerest", "K069001001", "Loire à Montrond-les-Bains", "amont Villerest"),
    ("villerest", "K091001012", "Loire à Villerest, sortie barrage", "sortie Villerest"),
    ("villerest", "K091001010", "Loire à Villerest, aval", "aval Villerest"),
]
DIRS = {"genissiat": "genissiat-tr", "vouglans": "vouglans-tr", "villerest": "villerest-tr"}
G0 = dt.datetime(2026, 11, 5, tzinfo=UTC)
H, CTX, HS = 12, 672, 6


def idx(y, m, d, hh=0):
    return int((dt.datetime(y, m, d, hh, tzinfo=UTC) - G0).total_seconds() // 3600)


# ---------- chargement + gel des données ----------
acc, freeze, tmax = [], [], 0
for grp, code, _, _ in SERIES:
    p = data_dir / DIRS[grp] / f"{code}_Q.csv"
    if not p.exists():
        print(f"ERREUR fichier absent {p}", file=sys.stderr)
        sys.exit(2)
    raw = p.read_bytes()
    a, n_rows, ts = {}, 0, []
    for line in raw.decode("utf-8").splitlines()[1:]:
        d, v, _q = line.split(",")
        if v == "":
            continue
        t = dt.datetime.fromisoformat(d.replace("Z", "+00:00"))
        n_rows += 1
        ts.append(t)
        h = int((t - G0).total_seconds() // 3600)
        if h < 0:
            continue
        tmax = max(tmax, int(t.timestamp()))
        s = a.setdefault(h, [0.0, 0])
        s[0] += float(v) / 1000.0
        s[1] += 1
    if not n_rows:
        print(f"ERREUR {p} sans valeur", file=sys.stderr)
        sys.exit(2)
    acc.append(a)
    freeze.append({"code": code, "file": str(p), "sha256": hashlib.sha256(raw).hexdigest(), "rows": n_rows,
                   "first": min(ts).isoformat(), "last": max(ts).isoformat()})
n = (tmax - int(G0.timestamp())) // 3600  # dernière heure, peut-être partielle, exclue
S = len(SERIES)
Y = np.full((S, n), np.nan)
for k, a in enumerate(acc):
    for h, (s, c) in a.items():
        if h < n:
            Y[k, h] = s / c
print(f"series={S} hours={n} last={G0 + dt.timedelta(hours=n)} load={time.time()-T0:.0f}s", flush=True)

TEST0, O_FIRST = idx(2026, 11, 16), idx(2026, 11, 6)
CAL = (idx(2026, 11, 6), idx(2026, 11, 16))
dev = "cuda" if torch.cuda.is_available() else "cpu"
model = TimestralForecaster.from_pretrained(repo, device=dev, revision=rev)
origins = list(range(O_FIRST, n))
fc = np.full((S, n, H), np.nan)
nonfinite_origins = np.zeros(S, int)
Yp = np.concatenate([np.full((S, CTX), np.nan), Y], axis=1)
for o in origins:
    ctx = Yp[:, o:o + CTX]  # = Y[o-CTX:o]
    sel = np.where(np.isfinite(Y[:, o - 1]))[0]
    if len(sel):
        f = model.forecast(ctx[sel], prediction_length=H)
        v = f.median[:, 0].float().cpu().numpy()
        fc[sel, o, :] = v
        bad = ~np.isfinite(v).all(axis=1)
        nonfinite_origins[sel[bad]] += 1
print(f"forecasts done origins={len(origins)} {time.time()-T0:.0f}s on {dev}", flush=True)

# ---------- survie ----------
REFS = ("P", "L24", "MH7", "S7")
cells = np.zeros(S, int)
lost_T = np.zeros(S, int)
err = {m: np.zeros(S) for m in ("T",) + REFS}
for o in origins:
    if o % 3:
        continue
    for h in range(HS):
        t = o + h
        if t < TEST0 or t >= n:
            continue
        for s in range(S):
            y, last = Y[s, t], Y[s, o - 1]
            past = Y[s, [t - 24 * k for k in range(1, 8)]]
            refs = {"P": last, "L24": Y[s, t - 24], "S7": Y[s, t - 168],
                    "MH7": np.median(past[np.isfinite(past)]) if np.isfinite(past).sum() >= 5 else np.nan}
            if not (np.isfinite(y) and all(np.isfinite(v) for v in refs.values())):
                continue
            if not np.isfinite(fc[s, o, h]):
                lost_T[s] += 1
                continue
            cells[s] += 1
            err["T"][s] += abs(fc[s, o, h] - y)
            for m in REFS:
                err[m][s] += abs(refs[m] - y)
mae = {m: np.where(cells > 0, err[m] / np.maximum(cells, 1), np.nan) for m in err}


def summarize(ids):
    used = [k for k in ids if cells[k] >= 50 and all(mae[m][k] > 0 for m in REFS)]
    out = {"N": len(used), "stations": [SERIES[k][1] for k in used]}
    for m in REFS:
        r = np.array([mae["T"][k] / mae[m][k] for k in used])
        out[f"median_ratio_vs_{m}"] = float(np.median(r)) if len(r) else None
        out[f"T_wins_vs_{m}"] = int((r < 1).sum())
    ok = out["N"] >= 3 and all(out[f"median_ratio_vs_{m}"] <= 0.95 for m in REFS)
    out["verdict"] = "NON TESTABLE" if out["N"] < 3 else ("SURVIT" if ok else "MEURT")
    return out


surv_all = summarize(range(S))
surv_groups = {g: summarize([k for k in range(S) if SERIES[k][0] == g]) for g in DIRS}

# ---------- bloc crue (information) ----------
E0, E1 = idx(2026, 11, 21, 12), idx(2026, 11, 24, 0)
ev_ids = [k for k in range(S) if SERIES[k][0] in ("genissiat", "vouglans")]
event = {"origins": f"{G0 + dt.timedelta(hours=E0)} .. {G0 + dt.timedelta(hours=E1)}", "per_station": []}
ratios = []
for k in ev_ids:
    eT = eP = 0.0
    c = 0
    for o in range(E0, E1 + 1):
        for h in range(H):
            t = o + h
            if t >= n:
                continue
            y, last, f = Y[k, t], Y[k, o - 1], fc[k, o, h]
            if np.isfinite(y) and np.isfinite(last) and np.isfinite(f):
                eT += abs(f - y)
                eP += abs(last - y)
                c += 1
    win = Y[k, E0:min(idx(2026, 11, 24, 12) + 1, n)]
    tp = E0 + int(np.nanargmax(win))
    peak = {"hour": str(G0 + dt.timedelta(hours=tp)), "truth": float(Y[k, tp])}
    for L in (1, 3, 6, 12):
        o = tp - L + 1
        peak[f"lead{L}h"] = {"T": float(fc[k, o, L - 1]), "P": float(Y[k, tp - L])}
    row = {"code": SERIES[k][1], "cells": c, "MAE_T": eT / c if c else None, "MAE_P": eP / c if c else None, "peak": peak}
    if c and eP > 0:
        row["ratio"] = eT / eP
        ratios.append(eT / eP)
    event["per_station"].append(row)
event["median_ratio_vs_P"] = float(np.median(ratios)) if ratios else None
event["criterion_le_0.95"] = bool(ratios) and float(np.median(ratios)) <= 0.95
kc = [k for k in range(S) if SERIES[k][1] == "V126402401"][0]
oi = idx(2026, 11, 22, 16)
event["illustration_V126402401_origin_2026-11-22T16Z"] = {
    "last": float(Y[kc, oi - 1]), "truth": [float(x) for x in Y[kc, oi:oi + H]], "T": [float(x) for x in fc[kc, oi, :]],
    "MAE_T": float(np.nanmean(np.abs(fc[kc, oi, :] - Y[kc, oi:oi + H]))),
    "MAE_P": float(np.nanmean(np.abs(Y[kc, oi - 1] - Y[kc, oi:oi + H])))}

# ---------- détecteur (copie J, horizon 6 h) ----------


def resid(k, method):
    f = np.full(n, np.nan)
    if method == "T":
        for tt in range(n):
            o = tt - HS + 1
            if o >= O_FIRST:
                f[tt] = fc[k, o, HS - 1]
    else:
        f[HS:] = Y[k, :-HS]
    return f


det = {}
starts = [s for s in range(TEST0, n - HS) if s % 24 in (0, 12)]
weeks = (n - TEST0) / 168.0
for method in ("T", "P"):
    agg = {"frozen": [0, 0], "release": [0, 0]}
    fa = 0
    for k in range(S):
        f = resid(k, method)
        R = np.abs(Y[k] - f)
        cal = R[CAL[0]:CAL[1]]
        cal = cal[np.isfinite(cal)]
        if len(cal) < 50:
            continue
        thr = float(np.quantile(cal, 0.99))
        tr = np.arange(TEST0, n)
        good = np.isfinite(R[tr])
        a = (R[tr] > thr) & good
        fa += int(((a[1:] & ~a[:-1]).sum()) + (1 if a[0] else 0))
        for kind, L in (("frozen", 6), ("release", 3)):
            for s in starts:
                if s + L > n or not np.isfinite(Y[k, s - 1]) or not np.isfinite(Y[k, s:s + L]).all():
                    continue
                if not np.isfinite(f[s:s + L]).all():
                    continue
                ya = np.full(L, Y[k, s - 1]) if kind == "frozen" else 1.5 * Y[k, s:s + L]
                agg[kind][1] += 1
                if (np.abs(ya - f[s:s + L]) > thr).any():
                    agg[kind][0] += 1
    det[method] = {kind: {"detected": v[0], "attacks": v[1], "rate": v[0] / max(v[1], 1)} for kind, v in agg.items()}
    det[method]["false_alert_events_per_week_per_series"] = fa / weeks / S

res = {
    "test": "K-france", "checkpoint": f"{repo}@{rev}", "device": dev, "runtime_s": round(time.time() - T0, 1),
    "grid": "horaire UTC", "G0": str(G0), "series_hours": n, "last_hour": str(G0 + dt.timedelta(hours=n)),
    "test_start": str(G0 + dt.timedelta(hours=TEST0)), "calibration": "2026-11-06 .. 2026-11-15",
    "data_freeze": freeze, "verdict": surv_all["verdict"], "survival_all": surv_all, "survival_by_group": surv_groups,
    "per_series": [{"group": SERIES[k][0], "code": SERIES[k][1], "label": SERIES[k][2], "role": SERIES[k][3],
                    "cells": int(cells[k]), "cells_lost_T_nonfinite": int(lost_T[k]),
                    "origins_T_nonfinite": int(nonfinite_origins[k]),
                    **{f"MAE_{m}": float(mae[m][k]) for m in mae}} for k in range(S)],
    "event_crue_22_23_11": event, "detection": det,
}
out_json.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
print(json.dumps({k: res[k] for k in ("checkpoint", "verdict", "survival_all", "survival_by_group")}, indent=1, ensure_ascii=False))
print(json.dumps({"event": {k: v for k, v in event.items() if k != "per_station"}, "detection": det}, indent=1, ensure_ascii=False)[:3000])

# CHANGELOG (corrections de bug après le 1er run, horodatées) :
