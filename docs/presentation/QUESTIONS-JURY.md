# Questions du jury : les 20 plus probables

**Résumé.** Vingt questions, chacune avec une réponse honnête de deux ou trois phrases en anglais (tu la dis telle quelle) et la preuve à avoir sous la main. Règle : l'aveu de la limite d'abord, aucun chiffre gonflé, et si tu ne sais pas, tu dis « not measured yet ». Chiffres : `projects/amont/BACKTEST_RESULTS.md`, `results/backtest_results.json` (`test1`) et `results/backtest_test2_results.json` (`test2`), modèle `Timestral-28M`, règle `+2.0σ`, 20 s. Le dossier `projects/starter-forecast-prescribe` a été retiré du repo au gel (commit `0449279`) : il reste visible dans l'historique git, mais plus dans l'arbre. L'écran `/operator` est maintenant servi par `amont.server` (`projects/amont`).

## 1. « Which attacks did you miss, and how many false alarms? »

> We detected 10 attacks out of 13 on `test1`. We missed 3, and the rule raised 3 false wake-ups out of 13 wake-ups.

Preuve : `BACKTEST_RESULTS.md` §3 et §4. Épisodes 4, 5 et 11 ; l'épisode 5 culmine à 4,28σ mais sous le seuil de persistance de 20 s, les épisodes 4 et 11 restent sous 0,9σ.

Ne pas dire : ce chiffre vient de `test1`, où la règle a été choisie (voir 3 et 18).

## 2. « Are the attacks real? »

> No. HAI 23.05 is a public test-bench dataset with labelled attacks, and we replay it; our demo incident is injected by us. No real plant was attacked, and we claim nothing about real sites.

Preuve : `docs/HAI_DATASET.md`, `projects/amont/src/amont/replay_live.py` (rejeu à 1 Hz de la fin de `test2`).

## 3. « Did you tune the detection rule on the test set? »

> Yes. We chose the +2.0σ rule among five candidate rules on `test1`, so the 0.769 score is optimistic; the sensor selection and sigma scales come from `train1` only. The unbiased number is on `test2`, which we never tuned on: the same rule detects 15 of 38 attack episodes, with 61 false wake-ups out of 83, event F1 0.317.

Preuve : `results/backtest_results.json` (`config.calibration_split`, `evaluation_split`, cinq règles) ; `test2` : `results/backtest_test2_results.json`, règle `Q_ex99_1c_2.0_20s` (15 / 38, F1 0,317, délai médian 70 s, 63,28 h mesurées).

## 4. « Only 10 out of 13 episodes: is that good? What about point-level recall? »

> Event-level, the rule found 10 of 13 episodes, 30 to 100 seconds after the start, median 50. At the level of individual 10-second buckets it is much weaker: 28 attack buckets flagged out of 285, a recall of 9.8 percent.

Preuve : `results/backtest_results.json`, règle `Q_ex99_1c_2.0_20s` (`tp` 28, `fn` 257, `point_recall` 0.098). Sur `test2`, le même rappel par bucket est de 0,076.

Ne pas dire : « 77 % de détection » sans « par épisode » et sans « sur `test1` ».

## 5. « Does your forecast beat a simple baseline? »

> Yes, on normal data: 48 of 49 sensors beat the naive persistence forecast, with a median MAE gain of 24.4 percent. That is measured on `test1` at a one-minute horizon only; we have not tested longer horizons.

Preuve : `forecast_quality_normal` dans `results/backtest_results.json`. Sur `test2` : 46 capteurs sur 49, gain médian 23,8 % (`BACKTEST_RESULTS.md` §6).

## 6. « Why the 28M model and not the 209M? »

> The 28M model runs in 32.7 ms for 49 sensors on CPU, against 154.4 ms for the 209M model, and forecast quality is nearly equal. On the same +2.0σ rule the 28M scored 0.769 against 0.667, but that is one split and 13 episodes, so the gap is weak evidence.

Preuve : `BACKTEST_RESULTS.md` §2 et §6, README `projects/amont` §5. Le tableau §3 donne 0,700 pour le 209M avec sa meilleure règle (`+2.5σ`) : cite « same rule, 0.667 ».

## 7. « Is it really a multi-agent system? »

> In the real-time worker, one alert goes through five traced steps: a simulated search, a data agent, a forecast agent, a critic and a drafter. Two steps call Mistral: the critic and the drafter, which uses Mistral Large 4. The data agent runs a read-only SQL query and the forecast agent only formats numbers, so they are roles in code, not separate models.

Preuve : `projects/amont/src/amont/agent_worker.py`, `process_alert` : trace Langfuse `amont_alert_triage`, spans `simulated_web_search`, `agent_data`, `agent_forecast`, `agent_critic`, `agent_drafter` (vérifié dans le code). Le critic (`MISTRAL_CRITIC_MODEL`, défaut = `MISTRAL_MODEL`) rend CONFIRM, DOWNGRADE ou INSUFFICIENT_EVIDENCE ; toute erreur ou réponse invalide devient INSUFFICIENT_EVIDENCE, et le drafter doit alors écrire « escalate to a human, no action ». Prix : Mistral Large 4 à 0,70 $ / 2,10 $ par million de tokens (docs.mistral.ai/inference/pricing, lu le 5 déc. 2026) ; le coût par run reste une estimation.

Ne pas dire : « read-only database identity ». Dans `amont`, `agent_data` n'envoie qu'un `SELECT`, mais il se connecte avec le même identifiant ClickHouse que le reste (`get_client` de `ingest_hai.py`) ; une identité en lecture seule existait dans le starter retiré du repo au gel (visible dans l'historique git). Ne dis pas non plus « the critic blocks » : il peut forcer l'escalade, il ne bloque pas le bouton Approve.

## 8. « Is the hurricane bulletin a real web search? »

> No. It is a scripted scenario: on some alerts the search tool finds nothing, on others it returns a hurricane bulletin we wrote, served by our own server. It tests whether the model uses external context and cites the link, not whether it can search the web.

Preuve : `simulated_web_search` dans `agent_worker.py`, route `GET /news/hurricane-alert` de `server.py` (mode `alternate` : une alerte sur deux reçoit le bulletin).

## 9. « Is the cost per run measured? What does your Langfuse evaluation measure? »

> The cost is estimated from fixed token prices, not read from the provider bill. Every run is traced and scored with two numbers: `context_groundedness`, a rule check that the verdict follows the injected context and cites its link, and `estimated_cost_usd`. Neither one says the verdict is right about a real attack.

Preuve : `agent_worker.py` (`lf.score_current_trace` : `context_groundedness` et `estimated_cost_usd`, seuls scores écrits par le worker ; coût = appel critic + appel drafter). Valeur du coût par run : non mesurée avant la démo, tu la lis sur la trace Langfuse à l'écran.

Ne pas dire : « range_ok » ou « evidence_grounded » comme scores Langfuse. Ces scores appartenaient au critic du starter retiré ; dans `operator_live.py`, les champs `range_ok` et `evidence_grounded` affichés par l'écran sont fixés à `True`, ils ne sont pas calculés.

## 10. « What stops the system from acting by itself? Can I see the reject path? »

> Nothing in the code acts on a plant: no actuator is connected, and every prescription waits in the status `PENDING_HUMAN_APPROVAL`. The only write after that is a human decision, stored with the reviewer name. We can click Reject now, and a second decision on the same alert is refused with HTTP 409.

Preuve : écran `/operator` servi par `amont.server` ; boutons vers `POST /api/approvals/{alert_id}/decide` (qui appelle `decide_prescription`, comme `POST /prescriptions/{alert_id}/decision`). Une décision déjà prise renvoie 409, une alerte inconnue 404 (`server.py`). Le worker écrit `PENDING_HUMAN_APPROVAL` (`save_prescription`).

Ne pas dire : « we verified that Approve on a blocked proposal gives 403 » : ce 403 n'existe pas dans `amont` (il venait du starter, retiré). Il n'y a pas d'authentification, le nom du relecteur est du texte libre, et `POST /api/approvals/{alert_id}/escalate` renvoie `ESCALATED` sans rien écrire ni notifier.

## 11. « Why isn't Timestral called from SQL? »

> Honestly, it is not. We aggregate in SQL, we run Timestral inference in Python with PyTorch on CPU, and we persist the results back into ClickHouse. The forecasts are queryable in SQL afterwards, with the model id and the run time on each row.

Preuve : `server.py` (lecture SQL des 256 buckets, INSERT dans `predictions`), table `predictions` (`run_ts`, `target_ts`, `model_id`).

## 12. « What happens if we give you an unknown holdout dataset? »

> We have a script for it: `backtest_timestral.py --eval-split`, which scores the model and the rule on a split we have not tuned on. On `test2` the same rule detects 15 of 38 attack episodes (event F1 0.317, against 0.769 on `test1`): the rule does not generalise well yet, and we say so.

Preuve : `projects/amont/backtest_timestral.py`, `results/backtest_test2_results.json`. Hypothèse à dire : les capteurs, les `std_train` et les règles viennent de `train1` ; un jeu inconnu demande une nouvelle calibration. Ne rien promettre sur ses résultats.

## 13. « What does Approve actually do? »

> It records a decision. The prescription gets a new version with the status `APPROVED`, and the reviewer name is stored. No setpoint is sent anywhere and no physical action happens, with or without a click.

Preuve : `decide_prescription` dans `server.py` (INSERT d'une ligne `version + 1` dans `prescriptions`, statut `APPROVED` ou `REJECTED`, `reviewer` ; la réponse renvoie `alert_id`, `status`, `version`, `reviewer`). Aucun actionneur dans le code.

Ne pas dire : « approved_simulated » ni « a human_approval score goes to Langfuse » : ni ce statut ni ce score n'existent dans `amont` (ils venaient du starter retiré du repo au gel). Le bouton « senior » de l'écran n'est pas un contrôle d'accès.

## 14. « Why is there a second project in your history? »

> Two of us worked in parallel for one day. At the freeze we merged the operator screen into Amont and removed the second folder; it is still visible in the git history. Now one server, `amont.server`, serves the detection, the API and the `/operator` screen, and one worker writes the prescriptions.

Preuve : commit `0449279` (suppression de `projects/starter-forecast-prescribe`), `server.py` (`GET /operator`, `GET /api/operator/situation`), `operator_live.py` (l'écran lit les tables `observations`, `predictions`, `alerts`, `prescriptions`). Le chemin complet alerte → agents → écran → décision tient par la lecture du code ; avec la règle à 2 buckets, nos deux rejeux avant le gel n'ont pas déclenché d'alerte (voir 20).

## 15. « How many series do you forecast? Is that "scale"? »

> 49 analog sensors, each forecast at 6 horizons every 10 seconds, so 294 rows per tick and about 2.5 million forecast rows per day if it runs all day (294 × 8,640, computed, not measured). That is modest: the backtest stored 41,993 forecasts, and the source table `hai_23_05` holds 1,180,800 rows at 1 Hz.

Preuve : `server.py`, `BACKTEST_RESULTS.md` §1.

Ne pas dire : « massive scale ».

## 16. « Why a dam if your data does not come from a dam? »

> Our data is from an industrial test bench, not from a dam. HAI 23.05 is a public dataset from a boiler, a turbine and a water-treatment plant. Génissiat on the Rhône is the use case we aim at, not a site we instrumented.

Preuve : `docs/HAI_DATASET.md` (HAI = banc d'essai public) ; `agent_worker.py --mode hydro` n'ajoute qu'un contexte hydrologique (voir 17) ; `projects/amont/README.md` : « les capteurs restent ceux du banc HAI, pas ceux d'un barrage ».

Ne pas dire : « our dam sensors », « we monitor Génissiat ».

## 17. « Is your weather real? »

> Two parts are real, one is scripted. The river flow is a real historical day: 15 February 1990, the maximum of the Rhône series at the Hub'Eau station, 1,550 cubic metres per second. It is a replayed day, not a live measure. The hurricane bulletin is a scenario we wrote.

Preuve : `agent_worker --mode hydro --hydro-date 1990-02-15` ; `docs/presentation/data/hubeau_genissiat.json` (station `V102002002` Surjoux-Bognes, débits journaliers 1920-2024) ; `hubeau_context.py`. Pluie : `meteo_context.py` récupère Open-Meteo, modèle `meteofrance_seamless` (AROME puis ARPEGE, modèles physiques, pas IA) dans `meteo_genissiat.json`, mais aucun autre fichier du code ne l'utilise : récupérée, non branchée dans l'agent.

Ne pas dire : « live weather », « real-time river data » (Hub'Eau n'a pas de temps réel pour cette station), « the AI predicts the rain ».

## 18. « Why 0.769 on test1 and 0.317 on test2? »

> We picked the rule on `test1`, so 0.769 is the best case. On `test2`, which we did not tune on, the same rule gives 0.317: 15 of 38 episodes found and 61 false wake-ups out of 83. The rule generalises badly, and 0.317 is the number to trust.

Preuve : `BACKTEST_RESULTS.md` §6 ; `results/backtest_test2_results.json` (3 797 fenêtres, 186 053 prévisions, 63,28 h, délai médian 70 s, contre 50 s sur `test1`). Cause du recul non établie : pas testée, ne pas l'affirmer.

Ne pas dire : « the F1 is 0.769 » sans « on `test1`, where we chose the rule ».

## 19. « What happens if ClickHouse goes down during the demo? »

> The demo stops showing live data. The server keeps running and reports a degraded status, and the operator screen shows a waiting message. ClickHouse Cloud was unreachable for several minutes during our own tests, so we know it can happen. We have not tested a full recovery, so I will say not measured yet.

Preuve : `server.py` (la boucle de tick attrape l'erreur, la garde dans `last_error`, `GET /health` répond `degraded`, la boucle continue) ; `operator_live.py` (`live_situation` renvoie `empty`) et `operator.html` (badge « EN ATTENTE FLUX ») ; `agent_worker.py` (échec de lecture : attend et réessaie). ClickHouse Cloud injoignable de 16:03 à au moins 16:12 le 5 déc. : c'est pour cela que le gel n'a pas été re-mesuré (voir 20). Le comportement exact de l'écran et d'une décision pendant la panne n'a pas été testé.

Ne pas dire : « it recovers on its own » (non mesuré) ; « we have a fallback dataset » : le repli sur fixtures appartenait au starter retiré, pas à `amont`.

## 20. « Is the live rule the same as the backtest rule? »

> Not exactly. Live, an alert needs two consecutive 10-second buckets above +2.0 sigma, with a 60-second cooldown; the backtest used a 120-second cooldown and mixed forecast horizons. Before the freeze, two replays on fresh tables raised no alert with the two-bucket rule. Since the freeze, the live rule compares to the forecast made 50 seconds earlier, and we have not measured that yet.

Preuve : `server.py` (`EXCESS_THRESHOLD` 2.0, `PERSISTENCE_TICKS` 2, `COOLDOWN_SEC` 60 ; `fetch_prior_predictions` prend la prévision `run_ts <= target_ts - 50 s`, horizon 60 s, commit `0449279`). Mesures d'avant le gel : un seul bucket en dépassement (5,3σ sur `P1_FT03`, puis 0,4σ), donc pas d'alerte ; avec `AMONT_PERSISTENCE_TICKS=1`, l'alerte part (3,15σ sur `P1_FT03`) et l'agent la traite en mode hydro. Le gel n'a pas été re-mesuré : ClickHouse Cloud était injoignable de 16:03 à au moins 16:12. Aucun backtest de la règle à 1 bucket.

Ne pas dire : « the live rule is the backtested rule » ; « it always fires on an attack ».

## Formulations défendables

| Sujet | Dis | Ne dis jamais |
|---|---|---|
| Détection | « 10 of 13 episodes on `test1`, 15 of 38 on `test2` » | « 77 % of attacks stopped » |
| Généralisation | « the rule generalises badly » | « 0.769 is our F1 » |
| Données | « replayed test bench, simulated attacks » | « real attack detected », « our dam » |
| Météo | « replayed real river day; hurricane is scripted » | « live weather » |
| Agents | « five traced steps, two Mistral calls per alert » | « read-only database identity », « the critic blocks » |
| Coût | « estimated from fixed token prices » | « real cost per run » |
| Impact | « a recorded human decision, nothing executed » | « protects the plant » |
| Timestral | « inference in Python, results in ClickHouse » | « Timestral runs in SQL » |
| Règle live | « same threshold, not the same rule; not re-measured since the freeze » | « same as the backtest » |

## À vérifier avant la démo

- [ ] Un clic sur Rejeter, un clic sur Approuver, et un second clic sur la même alerte (409) ont été faits une fois sur `/operator`.
- [ ] La valeur du coût par run est lue sur la trace Langfuse, pas citée de mémoire.
- [ ] ClickHouse répond avant de monter sur scène (`GET /health`).
- [ ] Une seule voix répond aux questions de chiffres.
