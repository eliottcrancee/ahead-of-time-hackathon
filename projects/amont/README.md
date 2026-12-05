# Projet Amont — Détection d'Attaques Temps Réel & Prescription (Mistral × ClickHouse)

> **Thème :** *« Forecast, then prescribe. »* — Surveillance temps réel d'une centrale industrielle SCADA/ICS (**HAI 23.05** : P1 Chaudière · P2 Turbine · P3 Traitement d'eau · P4 Générateur HIL).

Ce document rassemble l'architecture complète du serveur temps réel, le contrat d'interface ClickHouse + REST pour **l'UI temps réel**, les résultats du benchmark `Timestral-28M` vs `Timestral-209M`, et les commandes de lancement.

---

## 1. Architecture Temps Réel (Vue d'ensemble)

```mermaid
flowchart LR
  SIM[replay_live.py\\nrejoue la fin de test2 à 1 Hz] -->|INSERT continu| OBS[(ClickHouse\\nobservations)]
  OBS -->|SELECT 256 buckets 10s\\nWHERE ts <= now| SRV[Serveur FastAPI local\\namont.server · 10s loop]
  SRV -->|Batch 49 capteurs\\n~35 ms CPU| TS[Timestral-28M\\nq01 / q10 / q50 / q90 / q99]
  TS -->|INSERT 294 lignes/tick| PRED[(ClickHouse\\npredictions)]
  PRED -->|Compare y_t réel vs\\nq01..q99 prédit avant t| HEU{Heuristique\\n>=1 capteur > [q01,q99]+2σ\\npendant 20s ?}
  HEU -->|Oui + hors cooldown 120s| AL[(ClickHouse\\nalerts)]
  AL -->|Réveil conditionnel| ML4[agent_worker.py : Mistral Large 4 + Langfuse\\nVérification & Prescription]
  ML4 -->|INSERT| RX[(ClickHouse\\nprescriptions)]
  RX -->|Approuver / Rejeter| SRV
  SRV -->|REST JSON + CORS| UI[UI Temps Réel\\nCockpit Opérateur]
  PRED --> UI
  AL --> UI
```

---

## 2. Ce qui se passe concrètement toutes les 10 secondes

Le serveur FastAPI local (`src/amont/server.py`) exécute une boucle asynchrone toutes les **10 secondes** :

1. **Lecture temps réel (`observations`)** : requête ClickHouse Cloud (port `443`, `secure=True`) sur les **256 derniers buckets de 10 s** (= 42.7 min d'historique) jusqu'à `now()` pour les **49 capteurs analogiques continus** (sélectionnés et calibrés strictement sur `train1` au démarrage — **zéro fuite temporelle**).
2. **Inférence probabiliste (`Timestral-28M`)** : prédit en un seul batch CPU (**~35–45 ms**) les **6 prochains pas** (`+10 s` à `+60 s`) avec les quantiles `q01`, `q10`, `q50`, `q90`, `q99` (`clip_nonnegative=False`, `symmetric_averaging=False`).
3. **Persistance (`predictions`)** : insère les **294 lignes** (`49 capteurs × 6 horizons`) dans la table ClickHouse **`predictions`** avec `run_ts`, `target_ts`, `sensor`, `model_id` et les 5 quantiles.
4. **Comparaison prédiction passée vs réel** : relit dans `predictions` la dernière prédiction émise **avant** le bucket courant (`run_ts < target_ts`) et calcule pour chaque capteur la distance hors bande de confiance 98% :
   - `excess_sigma = max(0, actual - q99, q01 - actual) / std_train`
5. **Heuristique de détection & réveil Mistral Large 4** :
   - Si au moins **1 capteur** dépasse `[q01, q99] + 2.0 * std_train` pendant **2 ticks consécutifs (20 s)** et hors **cooldown de 120 s**, le serveur écrit une alerte dans la table ClickHouse **`alerts`** (statut `WAKEUP_MISTRAL_READY`) avec le Top 10 des capteurs déviants et la projection future `t + 60 s` (`q50` vs `q90`).
   - En régime nominal : **0 appel LLM**, 0 coût, et l'UI affiche la télémétrie en direct.

---

## 3. Schémas ClickHouse (Cloud, port `443`)

### Table source (alimentée en temps réel par `replay_live.py`)
- **`observations`** : `split`, `label` (`UInt8` ground truth), `ts` (`DateTime('UTC')`), + 86 colonnes capteurs `P1_*`, `P2_*`, `P3_*`, `P4_*`, `x100*`.
- **Origine** : `src/amont/replay_live.py` crée `observations` (`CREATE TABLE ... AS hai_23_05`), lit la fin du split `test2` de `hai_23_05` (dernière rafale `label = 1` + `--context-seconds` de contexte, 3600 s par défaut), décale les timestamps pour que l'attaque arrive `--delay` secondes après le lancement, puis insère 1 ligne/seconde. Ce n'est donc **pas un flux industriel réel** : c'est un rejeu horodaté de données HAI publiques. Le script supprime d'abord les lignes futures (`ts > now()`) de `observations`.
- `hai_23_05` (ingérée par `ingest_hai.py`) sert de table de calibration : capteurs actifs et `std_train` calculés sur `train1`.

### Table `predictions` (créée et alimentée par le serveur)
```sql
CREATE TABLE IF NOT EXISTS predictions (
    run_ts DateTime('UTC'),
    target_ts DateTime('UTC'),
    sensor LowCardinality(String),
    model_id LowCardinality(String),
    q01 Float64,
    q10 Float64,
    q50 Float64,
    q90 Float64,
    q99 Float64
)
ENGINE = MergeTree()
ORDER BY (sensor, target_ts, run_ts)
```

### Table `alerts` (créée et alimentée par le serveur)
```sql
CREATE TABLE IF NOT EXISTS alerts (
    alert_id String,
    alert_ts DateTime('UTC'),
    rule_id LowCardinality(String),
    top_sensor LowCardinality(String),
    peak_excess_sigma Float64,
    triggered_count UInt16,
    triggered_sensors_json String,
    ground_truth_label UInt8,
    status LowCardinality(String)
)
ENGINE = MergeTree()
ORDER BY (alert_ts, alert_id)
```

### Table `prescriptions` (créée par le serveur et le worker, alimentée par `agent_worker.py`)
```sql
CREATE TABLE IF NOT EXISTS prescriptions (
    alert_id String, created_ts DateTime('UTC'), version UInt64,
    model_id LowCardinality(String), verdict LowCardinality(String), confidence Float64,
    external_context String, source_url String, reasoning String,
    projected_impact String, recommended_action String, safety_guardrails String,
    status LowCardinality(String), reviewer String,
    langfuse_trace_id String, estimated_cost_usd Float64
)
ENGINE = ReplacingMergeTree(version)
ORDER BY (alert_id)
```
Une prescription naît en `PENDING_HUMAN_APPROVAL` ; chaque décision humaine insère une **nouvelle version** (`version + 1`, `status` = `APPROVED` ou `REJECTED`, `reviewer`) au lieu d'un `ALTER UPDATE`. Les lectures utilisent `FINAL`.

---

## 4. Contrat d'API REST pour l'UI Temps Réel

Le serveur tourne sur **`http://127.0.0.1:8000`** avec **CORS ouvert (`*`)** pour que le cockpit frontend puisse le poller directement (toutes les 2 à 5 secondes).

| Endpoint | Méthode | Usage dans l'UI Temps Réel |
|---|---|---|
| `/health` | `GET` | Voyant d'état (vert/rouge), latence Timestral (ms), nombre total de ticks, prédictions et alertes |
| `/status` | `GET` | **Endpoint principal du cockpit** : dernier bucket UTC, `alert_triggered`, `consecutive_hits`, Top 5 capteurs (`actual`, `q01`, `q50`, `q99`, `excess_sigma`, projection `t+60s` `q50` vs `q90`) |
| `/predictions/latest?sensor=P1_PCV01Z&limit=30` | `GET` | Courbe temps réel d'un capteur : historique des quantiles `q01`, `q10`, `q50`, `q90`, `q99` + projection future |
| `/alerts?limit=20` | `GET` | Fil d'alertes en direct (horodatage, capteur déclencheur, pic en sigma, capteurs corrélés, statut) |
| `/tick?cutoff_ts=2026-11-23T18:32:50Z` | `POST` | Déclenche un tick manuel immédiat (live `now()` par défaut, ou rejoue un timestamp précis pour la démo) |
| `/prescriptions?limit=20` | `GET` | Dernière version de chaque prescription Mistral Large 4 (verdict, confiance, contexte externe, action recommandée, garde-fous, statut, `langfuse_trace_id`, coût estimé) |
| `/prescriptions/{alert_id}/decision` | `POST` | **Décision humaine (HITL)** : corps `{"decision": "APPROVED" ou "REJECTED", "reviewer": "operator"}` ; insère une nouvelle version dans `prescriptions` (404 si inconnue, 400 si décision invalide, 409 si déjà décidée) |
| `/news/hurricane-alert` | `GET` | **Page fictive** (bulletin « ouragan Atlas ») servie par notre propre serveur, utilisée par le scénario scripté ci-dessous. Ce n'est pas une source externe |

### Exemple de réponse `GET /status` (capturé en live)

```json
{
  "tick": 3,
  "latest_bucket": "2026-12-05T13:21:20+00:00",
  "ground_truth_label": 0,
  "latency_ms": 35.0,
  "predictions_written": 294,
  "compared_sensors": 49,
  "triggered_count": 0,
  "consecutive_hits": 0,
  "persistence_required": 2,
  "in_cooldown": false,
  "alert_triggered": false,
  "alert": null,
  "top_5_sensors": [
    {
      "sensor": "P1_FT01Z",
      "actual": 390.9805,
      "q01": 346.3347,
      "q50": 358.0222,
      "q99": 372.4142,
      "excess_sigma": 0.602,
      "forecast_t_plus_60s_q50": 370.5148,
      "forecast_t_plus_60s_q90": 413.3806
    }
  ]
}
```

### Ce qu'on affiche en temps réel dans l'UI Cockpit

1. **Bandeau santé système** (`/health`) : modèle actif (`Timestral-28M`), latence CPU (`~35 ms`), compteur de prédictions stockées dans ClickHouse, statut nominal / alerte.
2. **Graphes temps réel avec bandes d'incertitude** (`/predictions/latest` + `/status`) : valeur réelle `actual` superposée à la médiane `q50`, la bande `[q10, q90]` et l'enveloppe de sécurité `[q01, q99]` + projection future `t + 60 s`.
3. **Radar Top 5 capteurs en déviation** (`/status`) : classement live par `excess_sigma` pour voir immédiatement quel procédé (`P1`–`P4`) dérive.
4. **Panneau Alertes & Décision HITL** (`/alerts` + `/prescriptions` + `/prescriptions/{alert_id}/decision`) : affiche chaque alerte déclenchée, l'intervalle d'incertitude `q50` vs `q90` à `t + 60 s`, l'analyse Mistral Large 4 et les boutons de validation humaine (**Approuver / Rejeter**).

---

## 4 bis. Worker d'agents (`src/amont/agent_worker.py`)

Processus séparé du serveur. Toutes les 3 s (`--poll-sec 3`) il lit dans `alerts` les alertes **sans prescription** (anti-join sur `prescriptions FINAL`), puis pour chacune :

1. **Recherche « web » simulée** (span Langfuse `simulated_web_search`) ;
2. **Quatre rôles tracés** sous la trace Langfuse `amont_alert_triage`, 5 spans en séquence : `simulated_web_search`, `agent_data` (SQL lecture seule), `agent_forecast` (met en forme q50/q90, aucun LLM), `agent_critic` (appel Mistral, modèle `MISTRAL_CRITIC_MODEL`, défaut = `MISTRAL_MODEL` ; verdict CONFIRM / DOWNGRADE / INSUFFICIENT_EVIDENCE ; si INSUFFICIENT_EVIDENCE, le code force l'action « escalate to a human, no action ») et `agent_drafter`. Donc 2 appels Mistral par alerte (coût = critic + drafter). Le drafter, **Mistral Large 4** (`MISTRAL_MODEL`, défaut `mistral-large-4`), produit un verdict (par exemple `CONFIRMED_ATTACK`, `EXTERNAL_WEATHER_EVENT`, `UNCERTAIN_MONITOR`), une confiance, une action recommandée et des garde-fous ;
3. **Évaluation Langfuse** automatique + score `estimated_cost_usd` ;
4. **Écriture** dans `prescriptions` au statut `PENDING_HUMAN_APPROVAL` : rien n'est appliqué tant qu'un humain n'a pas décidé via l'API.

**Scénario « ouragan » = injection de contexte scriptée, pas une recherche web réelle (*scripted context-injection scenario, not a real web search; ground truth = HAI labels*).** L'« outil de recherche » ne sort jamais du processus : selon `--mode` (`alternate` par défaut, `hurricane`, `none`), il renvoie soit « rien trouvé », soit le texte codé en dur du bulletin « ouragan Atlas » avec l'URL de `/news/hurricane-alert` (page fictive de notre serveur). En mode `alternate`, **une alerte sur deux** reçoit ce faux bulletin, quelle que soit la réalité. La vérité terrain reste les labels HAI (`ground_truth_label`) : aucune météo réelle n'est impliquée. Ce scénario sert à montrer que l'agent cite une source et ne conclut pas à une attaque quand un contexte externe l'explique, et à le noter dans Langfuse ; il ne prouve rien sur un cas réel.

**Honnêteté sur les chiffres** :
- Timestral est appelé **en Python (PyTorch CPU)** par `server.py`, à partir de buckets de 10 s agrégés en SQL dans ClickHouse ; ce n'est pas du forecast exécuté « depuis SQL ».
- Le coût par run (`estimated_cost_usd`) est une **estimation à prix fixes** codés en dur (Mistral Large 4 : 0,70 $ / 2,10 $ par million de tokens en entrée / sortie, docs.mistral.ai/inference/pricing, lu le 5 déc. 2026) appliqués aux tokens renvoyés par l'API ; ce n'est pas une facture.

---

## 5. Résumé du Benchmark (`Timestral-28M` vs `Timestral-209M`)

Backtest rolling-origin strictement causal sur **`test1`** (857 fenêtres consécutives × 49 capteurs = **41 993 forecasts**, 14.28 h, 13 attaques). Rapport détaillé dans [`BACKTEST_RESULTS.md`](./BACKTEST_RESULTS.md). **Réserve** : la règle (`+2.0σ`, `+2.5σ` pour le 209M) a été choisie par F1 maximal sur `test1` lui-même, donc ces chiffres sont optimistes ; le 28M manque 3 attaques sur 13 et déclenche 3 faux réveils (voir §6 « Limites » du rapport). `test1` contient 14 attaques, 13 sont évaluées (la première tombe dans le contexte initial).

| Métrique (41 993 forecasts · `test1`) | `Timestral-28M` ★ | `Timestral-209M` |
|---|---:|---:|
| **Latence live (49 capteurs CPU)** | **32.7 ms** | 154.4 ms (4.7× plus lent) |
| **Capteurs battant le naïf** | **48 / 49 (98.0%)** | 48 / 49 (98.0%) |
| **Gain médian MAE vs naïf** | +24.4% | +24.7% |
| **Couverture `[q01, q99]` (cible 98%)** | **98.2%** | 98.3% |
| **Event F1 (`> [q01,q99] + 2.0σ`, 20 s)** | **0.769** (10/13 · 3 FP) | 0.667 (9/13 · 5 FP) |
| **Mode 0 FP (`> [q01,q99] + 2.5σ`, 20 s)** | **0.762** (8/13 · **0 FP**) | 0.700 (7/13 · 0 FP) |
| **Temps réel de détection (min / méd / max)** | **30 s / 50 s / 100 s** | 30 s / 50 s / 100 s (règle +2,0σ pour les deux) |

---

## 6. Commandes utiles

### Tout lancer : serveur + worker d'agents (`run.sh`)
```bash
cd projects/amont
./run.sh
```
Démarre `uvicorn amont.server:app` (`AMONT_HOST` / `AMONT_PORT`, défaut `127.0.0.1:8000`) **et** `python -m amont.agent_worker --mode $AMONT_WEB_MODE --poll-sec 3` (`alternate` par défaut), puis arrête les deux à `Ctrl+C`.

> **⚠ `run.sh` vide des tables au démarrage** : sauf si `AMONT_NO_RESET=1`, il exécute `TRUNCATE TABLE` sur **`predictions`, `alerts` et `prescriptions`** dans ClickHouse (historique d'alertes et décisions humaines inclus). Pour relancer sans rien effacer : `AMONT_NO_RESET=1 ./run.sh`.

### Contexte hydrologique réel (`--mode hydro`)
```bash
cd projects/amont
uv run python -m amont.agent_worker --mode hydro --hydro-date 1990-02-15 --poll-sec 3
```
Remplace le bulletin d'ouragan scripté par un **jour historique réel** du débit du Rhône à la station Hub'Eau `V102002002` (Surjoux - Bognes, près du barrage de Génissiat), lu dans `docs/presentation/data/hubeau_genissiat.json` (débits journaliers 1920-2024, produit par `amont/hubeau_context.py`). Le 15 février 1990 est le maximum de la série (1 550 m³/s). C'est un jour **rejoué**, pas une mesure en direct : Hub'Eau n'a pas de temps réel pour cette station. Les capteurs restent ceux du banc HAI, pas ceux d'un barrage. Si le fichier ou la date manque, le worker s'arrête au démarrage (code 2).

`amont/meteo_context.py` récupère la pluie prévue près de Génissiat (Open-Meteo, modèle `meteofrance_seamless`, AROME puis ARPEGE : modèles physiques, pas des modèles IA) dans `docs/presentation/data/meteo_genissiat.json`. Ce fichier n'est pas branché dans l'agent.

### Alimenter `observations` (rejeu temps réel de HAI)
```bash
cd projects/amont
uv run python -m amont.replay_live --delay 600
```
(`--delay` : secondes avant l'arrivée de l'attaque rejouée ; `--context-seconds` : contexte avant l'attaque, 3600 par défaut.)

### Lancer le serveur seul
```bash
cd projects/amont
uv run uvicorn amont.server:app --host 127.0.0.1 --port 8000
```

### Suivre les logs temps réel
```bash
tail -f projects/amont/logs/server.log
```

### Reproduire le benchmark `Timestral-28M` vs `Timestral-209M`
```bash
cd projects/amont
uv run python backtest_timestral.py
```

### Variables d'environnement optionnelles
- `AMONT_MODEL_ID` (défaut : `mistralai/Timestral-28M`)
- `AMONT_TICK_INTERVAL_SEC` (défaut : `10`)
- `AMONT_EXCESS_THRESHOLD` (défaut : `2.0`)
- `AMONT_PERSISTENCE_TICKS` (défaut : `2`)
- `AMONT_COOLDOWN_SEC` (défaut : `120`)
- `AMONT_MIN_TRIGGERED_SENSORS` (défaut : `1`)
- `AMONT_NO_RESET=1` : `run.sh` ne vide pas `predictions` / `alerts` / `prescriptions`
- `AMONT_WEB_MODE` (défaut : `alternate`) : mode de la recherche web **simulée** du worker (`alternate`, `hurricane`, `none`)
- `MISTRAL_CRITIC_MODEL` (défaut : valeur de `MISTRAL_MODEL`) : modèle du rôle `agent_critic`
- `MISTRAL_MODEL` (défaut : `mistral-large-4`), `AMONT_NEWS_BASE_URL` (défaut : `http://127.0.0.1:8000`)
