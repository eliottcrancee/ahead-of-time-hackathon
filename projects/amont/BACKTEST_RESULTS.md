# Backtest Rolling-Origin par Quantiles — Timestral-28M vs Timestral-209M (HAI 23.05 `test1`)

Rapport de validation quantitative pour **Projet Amont** (*Ahead of Time — Mistral × ClickHouse*).  
Tous les chiffres ci-dessous proviennent de l'exécution reproductible de [`backtest_timestral.py`](./backtest_timestral.py) et sont sauvegardés dans [`results/backtest_results.json`](./results/backtest_results.json).

---

## 1. Protocole expérimental (zéro fuite temporelle)

- **Données** : table ClickHouse Cloud `hai_23_05` (1 407 301 lignes à 1 Hz, 86 capteurs P1–P4 + setpoints `x100x`), agrégée côté SQL en buckets de **10 secondes** (`toStartOfInterval(ts, INTERVAL 10 SECOND)`).
- **Calibration strictement causale (`train1`)** : sélection des **49 capteurs analogiques continus** (`std > 1e-3` et `>= 30` valeurs distinctes) et calcul des écarts-types `std_train` faits **exclusivement sur `train1`** (régime 100% nominal).
- **Évaluation rolling-origin (`test1`, calibré sur `test1` uniquement)** :
  - Modèles comparés : `mistralai/Timestral-28M` vs `mistralai/Timestral-209M` (PyTorch CPU, `clip_nonnegative=False`, `symmetric_averaging=False`).
  - Contexte : **256 points** (= 42.7 min) · Horizon : **6 points** (= 1 min) · Stride : **6 points** (fenêtres consécutives).
  - Volume évalué par modèle : **857 fenêtres × 49 capteurs = 41 993 forecasts** couvrant **14.28 heures** et **13 épisodes d'attaques** (durées de 70 s à 640 s).
- **Définition du temps réel de détection** :
  - `delay_s` = temps écoulé en secondes entre le début de l'attaque et la fin du bucket de 10 s où la règle (persistance 20 s) déclenche l'alerte.
  - `e2e_delay_s` = `delay_s + live_tick_latency_ms / 1000` (temps physique + latence d'inférence CPU).
  - **Cooldown Mistral Large 4** : 120 s (2 min) entre deux réveils.

---

## 2. Comparatif global : `Timestral-28M` vs `Timestral-209M`

| Métrique | `Timestral-28M` ★ | `Timestral-209M` | Verdict |
|---|---:|---:|---|
| **Latence live (49 capteurs en 1 batch CPU)** | **32.7 ms** | 154.4 ms | **`28M` est 4.7× plus rapide** |
| **Durée totale des 41 993 forecasts** | **19.37 s** | 123.41 s | **`28M` est 6.4× plus rapide** |
| **Capteurs battant la persistance naïve** | **48 / 49 (98.0%)** | **48 / 49 (98.0%)** | Égalité |
| **Gain médian de MAE vs naïf** | +24.4% | **+24.7%** | Quasi identiques (+0.3 pt) |
| **Pinball loss normalisée médiane (`q10/q50/q90`)** | **0.1203** | 0.1206 | **`28M` légèrement meilleur** |
| **Couverture médiane `[q01, q99]` (cible 98%)** | **98.2%** | 98.3% | Quasi parfaite sur les deux |
| **Meilleur Event F1 (détection d'attaques)** | **0.769** | 0.700 | **`28M` gagne (+6.9 pts)** |
| **Attaques détectées (règle recommandée `+2.0σ`)** | **10 / 13 (76.9%)** | 9 / 13 (69.2%) | **`28M` gagne** |
| **Temps réel de détection (min / médiane / moy. / max)** | **30s / 50.0s / 57.0s / 100s** | 30s / 50.0s / 54.4s / 100s | **~50 s en médiane** (0.03 s de CPU) |

> **Verdict tranché** : **`Timestral-28M` est le choix gagnant pour le temps réel**. Il est **4.7× plus rapide** en inférence live (32.7 ms vs 154.4 ms), a un Pinball loss équivalent/meilleur (`0.1203` vs `0.1206`) et surpasse `Timestral-209M` en détection d'attaques (**Event F1 = 0.769 vs 0.667** sur la même règle `+2.0σ`).

---

## 3. Temps réel de détection & comparatif des règles quantiles

### `mistralai/Timestral-28M` (latence CPU = `32.7 ms` / tick)

| Règle Quantile (persistance 20 s) | FPR | Épisodes détectés | Temps détection (min / méd / moy / max) | Temps E2E moy. | Réveils Mistral (TP / FP) | **Event F1** |
|---|---:|---:|---|---:|---:|---:|
| **`>=1 capteur > [q01,q99] + 2.0σ (20s)` ★** | **0.12%** | **10 / 13 (76.9%)** | **30s / 50.0s / 57.0s / 100s** | **57.03 s** | **13 (10 / 3)** | **0.769** |
| `>=1 capteur > [q01,q99] + 2.5σ (20s)` | **0.04%** | 8 / 13 (61.5%) | 30s / 45.0s / 48.8s / 80s | 48.83 s | **9 (9 / 0)** | 0.762 |
| `>=1 capteur > [q01,q99] + 1.5σ (20s)` | 0.45% | **11 / 13 (84.6%)** | 30s / 40.0s / 52.7s / 100s | 52.73 s | 23 (12 / 11) | 0.645 |
| `>=4 capteurs hors [q01, q99] (20s)` | 2.76% | 11 / 13 (84.6%) | 20s / 40.0s / 48.2s / 100s | 48.23 s | 73 (15 / 58) | 0.331 |
| `>=3 capteurs hors [q01, q99] (20s)` | 6.88% | **13 / 13 (100%)** | 20s / 40.0s / 50.8s / 160s | 50.83 s | 126 (17 / 109) | 0.238 |

### `mistralai/Timestral-209M` (latence CPU = `154.4 ms` / tick)

| Règle Quantile (persistance 20 s) | FPR | Épisodes détectés | Temps détection (min / méd / moy / max) | Temps E2E moy. | Réveils Mistral (TP / FP) | **Event F1** |
|---|---:|---:|---|---:|---:|---:|
| **`>=1 capteur > [q01,q99] + 2.5σ (20s)` ★** | **0.04%** | 7 / 13 (53.8%) | 30s / 50.0s / 51.4s / 90s | 51.55 s | **8 (8 / 0)** | **0.700** |
| `>=1 capteur > [q01,q99] + 2.0σ (20s)` | 0.16% | 9 / 13 (69.2%) | 30s / 50.0s / 54.4s / 100s | 54.55 s | 14 (9 / 5) | 0.667 |
| `>=1 capteur > [q01,q99] + 1.5σ (20s)` | 0.49% | 10 / 13 (76.9%) | 30s / 40.0s / 58.0s / 180s | 58.15 s | 23 (11 / 12) | 0.590 |
| `>=4 capteurs hors [q01, q99] (20s)` | 2.29% | **12 / 13 (92.3%)** | 20s / 55.0s / 70.8s / 180s | 70.95 s | 60 (16 / 44) | 0.414 |
| `>=3 capteurs hors [q01, q99] (20s)` | 5.39% | 12 / 13 (92.3%) | 20s / 40.0s / 51.7s / 160s | 51.85 s | 109 (17 / 92) | 0.267 |

---

## 4. Détail du temps réel de détection par épisode (`Timestral-28M`, `+2.0σ`, 20 s)

| Épisode | Début (UTC) | Durée totale attaque | Détecté | Temps réel pour détecter | Temps restant avant fin attaque | Pic hors `[q01,q99]` | Capteur déclencheur |
|---:|---|---:|---|---:|---:|---:|---|
| 1 | `2022-08-12 17:35:00` | 200 s | Oui | **80 s** | +120 s (2 min) | `5.26σ` | `P1_PCV01Z` |
| 2 | `2022-08-12 18:32:10` | 170 s | Oui | **50 s** | +120 s (2 min) | `816.92σ` | `P1_PCV02Z` |
| 3 | `2022-08-12 19:21:00` | 170 s | Oui | **50 s** | +120 s (2 min) | `319.64σ` | `P1_PCV02Z` |
| 4 | `2022-08-12 20:43:00` | 170 s | **Non** | — | — | `0.86σ` | `P2_SCST` |
| 5 | `2022-08-12 21:36:00` | 200 s | **Non** | — | — | `4.28σ` | `P4_ST_PT01` |
| 6 | `2022-08-12 22:47:00` | 610 s | Oui | **30 s** | +580 s (9.7 min) | `2.64σ` | `P1_PCV01Z` |
| 7 | `2022-08-12 23:35:10` | 110 s | Oui | **90 s** | +20 s | `7.42σ` | `P1_FT03Z` |
| 8 | `2022-08-13 00:25:00` | 140 s | Oui | **40 s** | +100 s (1.7 min) | `5.52σ` | `P1_FCV03D` |
| 9 | `2022-08-13 01:34:00` | 70 s | Oui | **60 s** | +10 s | `8.92σ` | `P1_FT03` |
| 10 | `2022-08-13 02:21:00` | 140 s | Oui | **30 s** | +110 s (1.8 min) | `4.56σ` | `P1_FCV03D` |
| 11 | `2022-08-13 03:26:00` | 90 s | **Non** | — | — | `0.40σ` | `P1_FCV03D` |
| 12 | `2022-08-13 04:43:00` | 140 s | Oui | **100 s** | +40 s | `5.48σ` | `P1_FT01` |
| 13 | `2022-08-13 05:40:00` | 640 s | Oui | **40 s** | +600 s (10 min) | `8.23σ` | `P1_FT03` |

---

## 5. Ce qu'il faut retenir pour le temps réel

1. **La latence CPU est négligeable (`0.03 s`)** : le temps de détection réel (**30 s à 100 s**, **médiane 50 s**) est dominé par la physique du procédé (temps que le capteur dévie hors `[q01, q99]` + 20 s de persistance pour éliminer les faux positifs), pas par le temps de calcul de Timestral.
2. **Marge d'intervention opérateur (« Ahead of Time »)** : sur les attaques longues (Ep 6 = 610 s, Ep 13 = 640 s), on détecte en **30–40 s**, laissant **près de 10 minutes** à Mistral Large 4 et à l'opérateur humain pour intervenir avant la fin de l'attaque.
3. **Honnêteté sur les limites** : `Timestral-28M` rate 3 attaques sur 13 à `+2.0σ` (Ep 5 dépasse sur 1 seul bucket de 10 s ; Ep 4 et Ep 11 restent sous `0.9σ` hors `[q01, q99]`). Passer à `+1.5σ` récupère Ep 5 (**11 / 13**, délai médian **40 s**), au prix de 11 faux réveils au lieu de 3.

---

## 6. Reproduire le benchmark comparatif

```bash
cd projects/amont
uv run python backtest_timestral.py
```

Sorties : comparatif console + JSON complet dans `results/backtest_results.json`.
