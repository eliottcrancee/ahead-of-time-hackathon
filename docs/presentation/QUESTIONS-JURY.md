# Questions du jury : les 15 plus probables

**Résumé.** Quinze questions, chacune avec une réponse honnête de deux phrases en anglais (tu la dis telle quelle) et la preuve à avoir sous la main. Règle : l'aveu de la limite d'abord, aucun chiffre gonflé, et si tu ne sais pas, tu dis « not measured yet ». Chiffres : `projects/amont/BACKTEST_RESULTS.md` et `results/backtest_results.json` seulement (`Timestral-28M`, règle `+2.0σ`, 20 s, split `test1`). `[À CONFIRMER au gel]` = à vérifier une fois le code figé (15:35), sinon dire « not measured yet ».

## 1. « Which attacks did you miss, and how many false alarms? »

> We detected 10 attacks out of 13 on `test1`. We missed 3, and the rule raised 3 false wake-ups out of 13 wake-ups.

Preuve : `BACKTEST_RESULTS.md` §3 et §4. Épisodes 4, 5 et 11 ; l'épisode 5 culmine à 4,28σ mais sous le seuil de persistance de 20 s, les épisodes 4 et 11 restent sous 0,9σ.

## 2. « Are the attacks real? »

> No. HAI 23.05 is a public test-bench dataset with labelled attacks, and we replay it; our demo incident is injected by us. No real plant was attacked, and we claim nothing about real sites.

Preuve : `docs/HAI_DATASET.md`.

## 3. « Did you tune the detection rule on the test set? »

> Yes. We chose the +2.0σ rule among five candidate rules on `test1`, so the 0.769 score is optimistic; the sensor selection and sigma scales come from `train1` only. The unbiased number is on `test2`, which we never tuned on: the same rule detects 15 of 38 attack episodes, with 61 false wake-ups out of 83, event F1 0.317.

Preuve : `backtest_results.json` (`config.calibration_split`, `evaluation_split`, cinq règles) ; `test2` : `results/backtest_test2_results.json`, règle `Q_ex99_1c_2.0_20s` (15 / 38, F1 0,317, délai médian 70 s).

## 4. « Only 10 out of 13 episodes: is that good? What about point-level recall? »

> Event-level, the rule found 10 of 13 episodes, 30 to 100 seconds after the start, median 50. At the level of individual 10-second buckets it is much weaker: 28 attack buckets flagged out of 285, a recall of 9.8 percent.

Preuve : `backtest_results.json`, règle `Q_ex99_1c_2.0_20s` (`tp` 28, `fn` 257, `point_recall` 0.098). Ne dis jamais « 77 % de détection » sans « par épisode ».

## 5. « Does your forecast beat a simple baseline? »

> Yes, on normal data: 48 of 49 sensors beat the naive persistence forecast, with a median MAE gain of 24.4 percent. That is measured on `test1` at a one-minute horizon only; we have not tested longer horizons.

Preuve : `forecast_quality_normal` dans `backtest_results.json`.

## 6. « Why the 28M model and not the 209M? »

> The 28M model runs in 32.7 ms for 49 sensors on CPU, against 154.4 ms for the 209M model, and forecast quality is nearly equal. On the same +2.0σ rule the 28M scored 0.769 against 0.667, but that is one split and 13 episodes, so the gap is weak evidence.

Preuve : `BACKTEST_RESULTS.md` §2 et README §5. Le tableau §3 donne 0,700 pour le 209M avec sa meilleure règle (`+2.5σ`) : cite « same rule, 0.667 ».

## 7. « Is it really a multi-agent system? »

> In the operator pipeline, yes: an orchestrator with four traced roles, a data agent with a read-only ClickHouse identity, a forecast agent, a drafter on Mistral Large 4 and a critic that can block. In the real-time Amont worker, it traces one Langfuse trace `amont_alert_triage` with five spans in sequence: `simulated_web_search`, `agent_data` (read-only SQL), `agent_forecast` (formats q50/q90, no LLM), `agent_critic` (Mistral call, `MISTRAL_CRITIC_MODEL`, default = `MISTRAL_MODEL`; verdict CONFIRM / DOWNGRADE / INSUFFICIENT_EVIDENCE) and `agent_drafter` (Mistral Large 4). That is two Mistral calls per alert (critic + drafter); on INSUFFICIENT_EVIDENCE the code forces the action "escalate to a human, no action"; a human decision already taken cannot be reversed (HTTP 409). Price: Mistral Large 4 at $0.70 in / $2.10 out per million tokens (docs.mistral.ai/inference/pricing, read 5 Dec 2026); the cost per run stays an estimate (tokens x catalogue price).

Preuve : `projects/starter-forecast-prescribe/MOVE4_READONLY_CRITIC.md` (arbre de la trace), `agent_worker.py` (`process_alert`). Rôles du worker confirmés dans le code (2 appels Mistral par alerte : critic + drafter).

## 8. « Is the hurricane bulletin a real web search? »

> No. It is a scripted context-injection scenario: on some alerts the search tool finds nothing, on others it returns a hurricane bulletin we wrote, served by our own server. It tests whether the model uses external context and cites the link, not whether it can search the web.

Preuve : `simulated_web_search` dans `agent_worker.py`, route `/news/hurricane-alert` de `server.py`.

## 9. « Is the cost per run measured? What does your Langfuse evaluation measure? »

> The cost is estimated from fixed token prices, not read from the provider bill. Every run is traced and scored; `context_groundedness` is a rule check that the verdict follows the injected context, and the critic scores check bounds, runbook and cited numbers, not whether the verdict is right about a real attack.

Preuve : trace Langfuse du jour (scores `estimated_cost_usd`, `context_groundedness`, `range_ok`, `evidence_grounded`). Valeur du coût par run : `<Y>` lue à l'écran, `[À CONFIRMER au gel]`.

## 10. « What stops the system from acting by itself? Can I see the reject path? »

> Nothing in the code acts on a plant. The agents are read-only at the database level, the critic can block a proposal, and the only write after that is the human decision, stored with the reviewer name. We can click Reject now, and Approve on a blocked proposal is refused with HTTP 403.

Preuve : `agent_ro.sql` (`ro-check` : DROP TABLE refusé), `POST /api/approvals/{id}/decide` et `POST /prescriptions/{alert_id}/decision`. Une décision déjà prise ne peut pas être inversée : l'API Amont répond HTTP 409 (`server.py`, `decide_prescription`).

## 11. « Why isn't Timestral called from SQL? »

> Honestly, it is not. We aggregate in SQL, we run Timestral inference in Python with PyTorch on CPU, and we persist the results back into ClickHouse. The forecasts are queryable in SQL afterwards, with the model id and the run time on each row.

Preuve : `server.py` (lecture SQL des 256 buckets, INSERT dans `predictions`), table `predictions` (`run_ts`, `target_ts`, `model_id`).

## 12. « What happens if we give you an unknown holdout dataset? »

> We have a script for it: `backtest_timestral.py --eval-split`, which scores the model and the rule on a split we have not tuned on. On `test2` the same rule detects 15 of 38 attack episodes (event F1 0.317, against 0.769 on `test1`): the rule does not generalise well yet, and we say so.

Preuve : `projects/amont/backtest_timestral.py`. Hypothèse à dire : les capteurs, les `std_train` et les règles viennent de `train1` ; un jeu inconnu demande une nouvelle calibration. Ne rien promettre sur ses résultats.

## 13. « What does Approve actually do? »

> It records a decision: the status becomes `approved_simulated`, the reviewer name and note are stored, and a `human_approval` score is added to the same Langfuse trace. No setpoint is sent anywhere and no physical action happens, with or without a click.

Preuve : `MOVE4_READONLY_CRITIC.md` (statut final `approved_simulated`). Sur les lignes lues directement dans les tables upstream, l'écran `/operator` est en lecture seule : « Décision non branchée » `[À CONFIRMER au gel]`.

## 14. « Why two sub-projects? »

> Two of us worked in parallel for one day: Amont does real-time detection and the Mistral wake-up on HAI, and the operator project does the screen, the read-only agents, the critic and the approval queue. They meet in ClickHouse tables `predictions`, `observations` and `prescriptions`; the operator screen derives its alerts from those, and the alerts table holds only test rows so far.

Preuve : `operator_live.py` (docstring), `projects/amont/README.md`. À dire : le chemin complet alerte Amont vers pipeline à quatre rôles n'est pas de bout en bout `[À CONFIRMER au gel]`.

## 15. « How many series do you forecast? Is that "scale"? »

> 49 analog sensors, each forecast at 6 horizons every 10 seconds, so 294 rows per tick and about 2.5 million forecast rows per day if it runs all day (294 × 8,640, computed, not measured). That is modest: the backtest stored 41,993 forecasts, and the source table `hai_23_05` holds 1,180,800 rows at 1 Hz.

Preuve : `server.py`, `BACKTEST_RESULTS.md` §1. Ne dis pas « massive scale ».

## Formulations défendables

| Sujet | Dis | Ne dis jamais |
|---|---|---|
| Détection | « 10 of 13 episodes, 3 missed, 3 false wake-ups » | « 77 % of attacks stopped » |
| Données | « replayed test bench, simulated attacks » | « real attack detected » |
| Agents | « four roles in the operator pipeline, one call in the worker » | « four agents everywhere » |
| Coût | « estimated from fixed token prices » | « real cost per run » |
| Impact | « a recorded human decision » | « protects the plant » |
| Timestral | « inference in Python, results in ClickHouse » | « Timestral runs in SQL » |

## À vérifier avant la démo

- [ ] Chaque réponse marquée `[À CONFIRMER au gel]` est tranchée ou reformulée en « not measured yet ».
- [ ] Les deux chemins (Rejeter, Approuver) et le 403 ont été cliqués une fois.
- [ ] Une seule voix répond aux questions de chiffres.
