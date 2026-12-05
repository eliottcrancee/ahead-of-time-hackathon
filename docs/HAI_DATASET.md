# HAI 23.05 Dataset — Référence Technique & Schéma ClickHouse

Documentation partagée pour l'équipe **Amont** (*Data Eng · TSF · Cybersécurité · Cockpit Opérateur*).  
Source officielle : [github.com/icsdataset/hai](https://github.com/icsdataset/hai) (version **`hai-23.05`**).

---

## 1. Ce que simule HAI 23.05 (Système Cyber-Physique)

Le dataset provient d'un banc d'essai industriel **ICS + Hardware-In-the-Loop (HIL)** couplant **production thermique vapeur** et **hydroélectricité par pompage-turbinage** à **1 Hz** (1 ligne = 1 seconde) :

1. **`P1` — Boiler Process (Chaudière, Emerson Ovation DCS)** : échange thermique eau-eau à basse pression et température modérée (vannes de débit `FCV`, pression `PCV`, niveau `LCV`, débits `FT`, pressions `PIT`, températures `TIT`, pompes `PP`).
2. **`P2` — Turbine Process (Turbine vapeur, GE Mark VIe DCS)** : machine tournante synchronisée (vitesse `SIT`, `SCO`, vibrations `VIBTR01..04`, états d'arrêt d'urgence / auto `AutoSD`, `ManualSD`).
3. **`P3` — Water Treatment / Hydropower (Hydraulique, Siemens S7-300 PLC)** : pompage vers un réservoir supérieur et turbinage/restitution vers le réservoir inférieur (`P3_LIT01` niveau, `P3_FIT01` débit, `P3_PIT01` pression, `P3_LCP01D` commande pompe, `P3_LCV01D` commande vanne).
4. **`P4` — HIL Power Generation Simulator (dSPACE SCALEXIO + S7-1500)** : couple `P1+P2+P3` à la génération électrique virtuelle hydro (`P4_HT_*`) et vapeur (`P4_ST_*`) et à la charge réseau (`P4_LD`).
5. **`x1001..x1003_*` — Logique interne / Setpoints** : 7 sorties de contrôleurs / consignes internes (`SETPOINT_OUT`, `ASSIGN_OUT`, `SUM_OUT`).

### Nomenclature utile des tags capteurs (crucial en cyber / TSF)
- **`*D`** : *Demand / Command* (consigne envoyée à l'actionneur, ex. `P1_FCV01D`, `P3_LCP01D`).
- **`*Z`** : *Measured Position / Feedback* (retour réel mesuré de vanne/débit, ex. `P1_FCV01Z`, `P1_FT01Z`).
  > **Angle Cyber / Timestral :** si la consigne `*D` reste normale mais que le capteur physique `*Z` ou `*IT` décroche par rapport au cône prédit par Timestral (ou inversement), c'est un signal fort d'attaque spoofing ou d'anomalie actionneur.
- **`LIT`** : *Level Indicator Transmitter* (niveau) · **`FIT`/`FT`** : *Flow* (débit) · **`PIT`** : *Pressure* · **`TIT`** : *Temperature* · **`SIT`** : *Speed* · **`VIBTR`** : *Vibration*.

---

## 2. État exact dans votre ClickHouse Cloud (`hai_23_05`)

Table : **`default.hai_23_05`** · Engine : `SharedMergeTree` · `ORDER BY (split, ts)` · **89 colonnes** (`split LowCardinality(String)`, `label UInt8`, `ts DateTime('UTC')`, + 86 capteurs `Float64`).

| `split` | Lignes (1 Hz) | Secondes d'attaque (`label=1`) | Attaques | Début (UTC) | Fin (UTC) | Usage recommandé |
|---|---:|---:|---:|---|---|---|
| `train1` | 280 800 | 0 | 0 | `2022-08-04 18:00:01` | `2022-08-08 00:00:00` | Contexte nominal / calibration |
| `train2` | 291 600 | 0 | 0 | `2022-08-13 07:00:01` | `2022-08-16 16:00:00` | Contexte nominal / calibration |
| `train3` | 126 000 | 0 | 0 | `2022-08-19 16:00:01` | `2022-08-21 03:00:00` | Contexte nominal / calibration |
| `train4` | 198 000 | 0 | 0 | `2022-08-22 17:00:01` | `2022-08-25 00:00:00` | Backtest *unseen data* nominal |
| `test1` | 54 000 | 2 981 (5.49%) | 14 | `2022-08-12 16:00:01` | `2022-08-13 07:00:00` | **Éval détection rapide & démo live** (15h) |
| `test2` | 230 400 | 8 403 (3.65%) | 38 (ou 40 selon résumé) | `2022-08-17 00:00:01` | `2022-08-19 16:00:00` | Éval détection large échelle (64h) |
| **Total** | **1 180 800** | **11 384** | — | — | — | **1 ligne exacte / seconde (0 doublon)** |

*(Notes sur `test2` : `summary_label2.txt` liste 38 intervalles dans son tableau après un en-tête indiquant 40, et `label-test2.csv` dans le repo officiel a ses timestamps tronqués à la minute `H:MM` sans secondes. `ingest_hai.py` reconstruit automatiquement les timestamps à 1 Hz alignés ligne par ligne pour garantir `0` doublon et les `8 403` secondes d'attaque exactes.)*

### Fenêtres d'attaque exactes dans `test1` (14 attaques, idéal pour scénarios de démo)
- `[1]` `2022-08-12 16:25:04` → `16:29:01` (3m57s)
- `[2]` `2022-08-12 17:35:01` → `17:38:19` (3m18s)
- `[3]` `2022-08-12 18:32:17` → `18:34:53` (2m36s)
- `[4]` `2022-08-12 19:21:04` → `19:23:48` (2m44s)
- `[5]` `2022-08-12 20:43:01` → `20:45:42` (2m41s)
- `[6]` `2022-08-12 21:36:01` → `21:39:18` (3m17s)
- `[7]` `2022-08-12 22:47:01` → `22:57:05` (**10m04s — longue attaque**)
- `[8]` `2022-08-12 23:35:15` → `23:36:51` (1m36s)
- `[9]` `2022-08-13 00:25:04` → `00:27:14` (2m10s)
- `[10]` `2022-08-13 01:34:09` → `01:35:04` (55s)
- `[11]` `2022-08-13 02:21:04` → `02:23:15` (2m11s)
- `[12]` `2022-08-13 03:26:03` → `03:27:21` (1m18s)
- `[13]` `2022-08-13 04:43:02` → `04:45:15` (2m13s)
- `[14]` `2022-08-13 05:40:08` → `05:50:35` (**10m27s — longue attaque**)

---

## 3. Profil des 86 capteurs (mesuré sur `split = 'test1'`)

### Capteurs dynamiques (utiles en cibles Timestral ou covariables)
- **P1 — Boiler (23 colonnes dynamiques)** :
  - Vannes & commandes : `P1_FCV01D/Z` (`0..70.9`), `P1_FCV02D/Z` (`12.3..100`), `P1_FCV03D/Z` (`42.5..60.2`), `P1_LCV01D/Z` (`0.3..29.7`), `P1_PCV01D/Z` (`14.0..56.0`), `P1_PCV02D/Z` (`11.7..15.9`)
  - Débits : `P1_FT01/Z` (`1.0..808.7`), `P1_FT02/Z` (`3.3..3174.7`), `P1_FT03/Z` (`167.9..1054.4`)
  - Niveau / Pression / Température / Pompe : `P1_LIT01` (`292.3..461.4`), `P1_PIT01` (`0.49..2.04`), `P1_PIT02` (`0.31..1.54`), `P1_TIT01` (`28.5..32.6`), `P1_TIT02` (`32.6..39.1`), `P1_TIT03` (`25.9..29.8`), `P1_PP04` (`0..45`), `P1_PP04D` (`0/1` binaire)
- **P2 — Turbine (8 colonnes dynamiques)** :
  - `P2_SIT01` (`891..944`), `P2_SCO` (`54736..54804`), `P2_SCST` (`719.4..721.1`), `P2_AutoSD` (`112.4..123.7`), `P2_VT01` (`11.88..12.04`)
  - Vibrations : `P2_VIBTR01` (`5.9..7.5`), **`P2_VIBTR02` (`-3.93..-2.24`)**, `P2_VIBTR03` (`8.77..10.27`), **`P2_VIBTR04` (`-1.77..-0.22`)** *(valeurs négatives !)*
- **P3 — Hydraulique / Pompage-Turbinage (5 colonnes dynamiques)** :
  - `P3_LIT01` (`8025..19726`, niveau réservoir), `P3_FIT01` (`21..5407`, débit), `P3_PIT01` (`17..4406`, pression), **`P3_LCP01D` (`-8..13816`)**, **`P3_LCV01D` (`-176..17712`)** *(peut être négatif !)*
- **P4 — HIL Power Grid (9 colonnes dynamiques)** :
  - Hydro : `P4_HT_PO` (`0..81.9`), `P4_HT_PS` (`1.3..7.9`)
  - Vapeur : `P4_ST_GOV` (`13237..25867`), `P4_ST_LD` (`235.9..486.3`), `P4_ST_PO` (`242.2..475.3`), `P4_ST_PS` (`15.1..20.2`), `P4_ST_PT01` (`9805..10225`), `P4_ST_TT01` (`26916..27323`)
  - Charge globale : `P4_LD` (`235.8..495.2`)
- **Setpoints internes (`x1001..x1003`, 7 colonnes dynamiques)** :
  - `x1001_05_SETPOINT_OUT` (`0.05..0.15`), `x1001_15_ASSIGN_OUT` (`0.78..1.54`), `x1002_07_SETPOINT_OUT` (`316.1..398.6`), `x1002_08_SETPOINT_OUT` (`950.6..982.0`), `x1003_10_SETPOINT_OUT` (`17.1..3174.7`), `x1003_18_SETPOINT_OUT` (`26.1..26.5`), `x1003_24_SUM_OUT` (`29.0..31.3`)

### Colonnes constantes sur `test1` (à exclure des cibles Timestral)
`P1_PIT01_HH` (`524320`), `P1_PP01AD/AR` (`0`), `P1_PP01BD/BR` (`1`), `P1_PP02D/R` (`1`), `P1_PP04SP` (`27.49`), `P1_SOL01D/03D` (`524320`), `P1_STSP` (`1`), `P2_24Vdc` (`28.02`), `P2_ATSW_Lamp` (`1`), `P2_AutoGO` (`1`), `P2_Emerg` (`0`), `P2_MASW` (`0`), `P2_MASW_Lamp` (`0`), `P2_ManualGO` (`0`), `P2_ManualSD` (`12.93`), `P2_OnOff` (`1`), `P2_RTR` (`2880`), `P2_TripEx` (`1`), `P2_VTR01..04` (`50`), `P3_LH01` (`70`), `P3_LL01` (`30`), `P4_HT_FD` (`-0.028`), `P4_ST_FD` (`-0.009`).

---

## 4. Pièges pratiques & Requêtes ClickHouse prêtes

1. **Séries signées :** `P2_VIBTR02`, `P2_VIBTR04`, `P3_LCP01D`, `P3_LCV01D` prennent des valeurs négatives → toujours appeler Timestral avec `clip_nonnegative=False, symmetric_averaging=False`.
2. **Résolution temporelle :** 1 Hz brut = 1 point/seconde. Pour des prévisions à 15–60 min avec contexte long sans exploser la latence, agréger côté ClickHouse à `10s` (`toStartOfInterval(ts, INTERVAL 10 SECOND)`) ou `1min` (`toStartOfMinute(ts)`).
3. **Requêtes utiles dans `/play` ou `clickhouse-connect` :**

```sql
-- 1. Vue d'ensemble des splits et secondes d'attaque
SELECT split, count() AS rows, sum(label) AS attack_rows, min(ts) AS start_ts, max(ts) AS end_ts
FROM hai_23_05
GROUP BY split
ORDER BY split;

-- 2. Extraire les fenêtres d'attaque exactes d'un split
SELECT
    min(ts) AS attack_start,
    max(ts) AS attack_end,
    count() AS duration_sec
FROM (
    SELECT ts, label,
           ts - toIntervalSecond(row_number() OVER (ORDER BY ts)) AS grp
    FROM hai_23_05
    WHERE split = 'test1' AND label = 1
)
GROUP BY grp
ORDER BY attack_start;

-- 3. Préparer un vecteur ordonné (1 min) prêt pour Timestral
SELECT
    arrayMap(p -> p.2, arraySort(p -> p.1, groupArray((m, water_level)))) AS target_ctx,
    arrayMap(p -> p.3, arraySort(p -> p.1, groupArray((m, water_level, flow)))) AS past_cov_flow
FROM (
    SELECT toStartOfMinute(ts) AS m, avg(P3_LIT01) AS water_level, avg(P3_FIT01) AS flow
    FROM hai_23_05
    WHERE split = 'test1'
    GROUP BY m
    ORDER BY m
    LIMIT 240
);
```
