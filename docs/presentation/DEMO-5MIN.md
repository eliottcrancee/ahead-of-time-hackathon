# Démo jury de 5 minutes, Amont (5 décembre 2026)

**Résumé.** Les 5 temps écrits par le jury, dans l'ordre : (1) déclencheur live, (2) plan de l'orchestrateur, (3) SQL et appel de prévision, (4) décision avec fourchette, (5) trace Langfuse de CE run. Voix en anglais, tu la dis telle quelle. Règle du jury : « Evidence beats polish ». Chaque chiffre vient de `projects/amont/BACKTEST_RESULTS.md` ou `results/backtest_results.json` (`Timestral-28M`, règle `+2.0σ`, 20 s, split `test1`).

**Qui parle (proposition, à ajuster)** : A = Antoine (fil rouge, chiffres, décision) ; Z = Zakaria (écran `/operator`) ; E = Eliott (terminal SQL, Langfuse). Un seul micro à la fois. `[À CONFIRMER au gel]` = à vérifier une fois le code figé (15:35), sinon le retirer de la phrase.

**Trois écrans, onglets ouverts d'avance** : (a) `/operator` (écran de Zakaria), (b) terminal avec `clickhouse-client` ou la console SQL ClickHouse Cloud, (c) Langfuse, trace de CE run déjà ouverte. Navigateur à 125 %, aucun `.env` visible, `CLICKHOUSE_PORT=443` (le Wi-Fi bloque 8443).

## Découpage (5:00)

| Temps | Jury | Qui | Écran | Phrase exacte (anglais) |
|---|---|---|---|---|
| 0:00–0:50 | **1. Déclencheur live** | A puis Z | `/operator` : alarme active du run préparé. Zakaria clique sur l'alarme. Le serveur Amont tourne en fond (`/status`, tick toutes les 10 s). | A: "An industrial operator has to decide which readings to trust during an attack. Here, we injected an incident: a level sensor frozen, and a valve that opens by itself." Z: "This is the alarm, raised by our own runs. The data is the HAI test bench, replayed. No real plant is involved." |
| 0:50–1:50 | **2. Plan de l'orchestrateur** | E | Langfuse, vue graphe de la trace `dam_incident_orchestrator` : `data_agent`, `forecast_agent`, `drafter`, `critic_review`. | "The orchestrator plans four steps. The data agent reads ClickHouse with a read-only identity. The forecast agent calls Timestral on the history before the incident. The drafter, Mistral Large 4, proposes actions. The critic checks them against the runbook. The agents cannot write: ClickHouse itself refuses a DROP TABLE for their identity." `[À CONFIRMER au gel]` : ajouter "In the real-time worker the same four roles are traced as agent_data, agent_forecast, agent_critic, agent_drafter." |
| 1:50–2:50 | **3. SQL et appel de prévision** | E | Langfuse : clic sur l'observation `agent_sql_tool` (le SQL), puis `forecast_agent`. Terminal : requête sur `predictions` (compte par `model_id`, dernière `run_ts`). | "This is the SQL the data agent ran. ClickHouse does the bucketing: ten-second buckets, last 256 points, 49 sensors. Then Timestral-28M forecasts the next minute: five quantiles per sensor, 294 rows every ten seconds, stored with the model id and the run time. Honest note: Timestral runs in Python on CPU, not inside SQL. The results are persisted in ClickHouse." |
| 2:50–3:50 | **4. Décision avec fourchette** (moment fort) | Z puis A | `/operator` : fiche « Que faire ? », prescription en attente, `q50` et `q90` à +60 s côte à côte. Clic **Rejeter** sur la prescription dangereuse bloquée par le critique (le bouton Approuver est refusé, HTTP 403). Clic **Approuver** sur l'autre. | A: "[PAUSE 2 s] The decision, with its range: hold the valve at `<A>` percent to cover the q90 of `<q90>` at plus sixty seconds, or `<B>` percent at the median of `<q50>`." Z: "The critic blocked this other proposal: out of bounds. It cannot be approved. This one, a human approves." A: "Approved means a recorded decision with a name. Nothing acts on the plant." |
| 3:50–4:40 | **5. Trace Langfuse de ce run** | E | Langfuse : la trace de CE run, `Latency` en haut, coût, onglet Scores (`range_ok`, `runbook_conformity`, `evidence_grounded`, `critic_verdict`, `human_approval`). | "Same run, same trace. Latency `<X>` seconds, estimated cost `<Y>` dollars, from fixed token prices, not the provider bill. Five scores from the critic. The human approval lands on the same trace. Calm ticks cost nothing: no model runs." `<X>` `<Y>` : lire à l'écran avant, `[À CONFIRMER au gel]`. |
| 4:40–5:00 | Clôture | A | Une ligne à l'écran : limites. | "Backtest on test1, rule tuned on that same split: ten attacks of thirteen, three missed, three false wake-ups, median detection fifty seconds. Simulated attacks, simulated web search, no real plant. Evidence is in the repo." |

**Remplir `<A>`, `<B>`, `<q50>`, `<q90>`, `<X>`, `<Y>`** à partir de l'écran de la prescription du run préparé, jamais de mémoire. Exemple de forme mesurée (capteur `P1_FT01Z`, extrait de `/status` dans `projects/amont/README.md`, tick du 5 déc.) : `q50 = 370,5`, `q90 = 413,4` à +60 s. Les valeurs réelles de la démo remplacent celles-ci.

## Règle des chiffres

Chiffres autorisés à voix haute : 857 fenêtres, 41 993 prévisions, 14,28 h, 13 épisodes, 10 / 13 détectés, 3 faux réveils, F1 0,769, détection 30 s / 50 s / 100 s, couverture 98,2 %, 48 / 49 capteurs meilleurs que le naïf, 32,7 ms, 294 lignes par tick (49 × 6). Tout autre chiffre : `<X>` lu à l'écran ou « not measured yet ». Held-out `test2` avec la même règle +2.0σ (`results/backtest_test2_results.json`, 3 797 fenêtres, 63,28 h) : 15 épisodes d'attaque détectés sur 38, 61 faux réveils sur 83, F1 événement 0,317, délai médian 70 s.

## À dire sans qu'on le demande

- Les attaques sont celles du dataset HAI (ou l'incident injecté par nous) : banc d'essai, aucune installation réelle.
- Le bulletin ouragan est un scénario scripté servi par notre serveur, pas une recherche web.
- Le coût par run est une estimation à prix fixes.
- « Approve » enregistre une décision, aucune action physique.
- La règle `+2.0σ` a été choisie sur `test1` ; sur le held-out `test2`, la même règle fait 15 / 38 et F1 0,317 (à dire tel quel).

## Plan B si le live casse

| Panne | Décision | Phrase (anglais) |
|---|---|---|
| `/operator` ne charge pas ou ClickHouse injoignable | Passer à la vidéo de dépôt, lue en direct par Antoine (couper le son de la vidéo, commenter) | "The live stack is down, so this is the recorded run we submitted. I will comment it live." |
| `/operator` sans données upstream (mode `fixtures`) | Continuer : le badge source l'indique, le dire | "This screen runs on our local demo data: the dam scenario. The numbers I quote come from the backtest, not from this screen." |
| Langfuse lent ou illisible | Ouvrir la trace dans l'onglet privé déjà chargé ; sinon capture du jour, annoncée comme capture | "Langfuse is slow. This is the same trace, loaded earlier." |
| Mistral ou réseau lent (la démo complète prend environ 2,5 min avec Mistral) | Ne jamais relancer « Rejouer la démo » sur scène : utiliser le run préparé | "We prepared this run before; replaying it takes about two and a half minutes." |
| Plus rien ne marche | `BACKTEST_RESULTS.md` à l'écran, §3 et §4, puis la phrase de clôture | "No live demo. The evidence is this table: ten of thirteen, three missed, three false wake-ups." |

Point de bascule : si rien n'est à l'écran à 0:20, bascule sur la vidéo sans attendre.

## Avant de monter sur scène

- [ ] Run préparé avec Mistral (environ 2,5 min), 2 prescriptions en attente dont 1 bloquée par le critique ; trace Langfuse ouverte, latence et coût lus.
- [ ] Chemins Approuver et Rejeter essayés une fois ; le 403 sur le bloqué vu une fois.
- [ ] Lien Langfuse testé en fenêtre privée.
- [ ] Serveur Amont : `/health` répond `ok`.
- [ ] Vidéo de dépôt ouverte dans un lecteur local, prête pour le plan B.
