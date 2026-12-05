"""Verification hors ligne : charge Timestral depuis le paquet et prevoit 6 h sur un CSV Hub'Eau.

Usage : python -I -X utf8 verifier_timestral.py <csv Q Hub'Eau> [repo] [--cpu]
Diagnostic seulement : aucun code du projet. Code de sortie 0 = OK, 1 = echec explicite.
"""
import csv, os, sys, time

os.environ.setdefault("HF_HUB_OFFLINE", "1")
args = [a for a in sys.argv[1:] if not a.startswith("--")]
if not args:
    sys.exit("ECHEC : donne un CSV Q Hub'Eau (colonnes date_obs,resultat_obs)")
path = args[0]
repo = args[1] if len(args) > 1 else "mistralai/Timestral-123M"
if "--cpu" in sys.argv:
    os.environ["CUDA_VISIBLE_DEVICES"] = ""

import numpy as np
import torch
from timestral import TimestralForecaster

hourly = {}
with open(path, encoding="utf-8") as f:
    for row in csv.DictReader(f):
        try:
            hourly.setdefault(row["date_obs"][:13], []).append(float(row["resultat_obs"]) / 1000.0)
        except (KeyError, ValueError):
            continue
keys = sorted(hourly)
y = np.array([np.mean(hourly[k]) for k in keys], dtype=np.float32)
if len(y) < 48:
    sys.exit(f"ECHEC : {len(y)} heures seulement dans {path}")
ctx = y[-512:]
dev = "cuda" if torch.cuda.is_available() else "cpu"
t0 = time.time()
model = TimestralForecaster.from_pretrained(repo, device=dev)
t1 = time.time()
fc = model.forecast(ctx[None, :], prediction_length=6)
med = fc.median[0, 0].float().cpu().numpy()
if not np.isfinite(med).all():
    sys.exit(f"ECHEC : prevision non finie {med}")
print(f"OK {repo} sur {dev} : chargement {t1 - t0:.1f} s, prevision {time.time() - t1:.1f} s")
print(f"Derniere heure {keys[-1]}Z : {y[-1]:.0f} m3/s ; mediane +1..+6 h : " + ", ".join(f"{v:.0f}" for v in med))
