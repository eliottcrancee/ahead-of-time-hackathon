# Vidéo de dépôt Amont : plan de tournage (5 décembre 2026)

> **Écart à régler avant tout.** `HACKATHON_GUIDE.md:14` donne **16:00 = HARD STOP**, soumission = repo GitHub + courte vidéo de démo + lien Langfuse. Ce plan suppose que l'équipe a l'accord de publier avant 16:30. Si ce n'est pas confirmé par les organisateurs, tourner tout de suite.
> **Durée exigée par les organisateurs : non précisée** (le guide dit seulement « courte vidéo de démo », ligne 14). Format, résolution, hébergement, nom de fichier : non précisés par les organisateurs. Les 2:30 ci-dessous sont **notre** cible, pas une règle.

## 1. Encadré

- **Durée cible** : 2:30 (tolérance interne 3:00 si la variante A attend l'alerte). Une prise, 3 essais au maximum.
- **Qui parle** : une seule voix, Antoine. Une seconde personne tient le clavier si possible. Écran + voix, pas de visage.
- **À ouvrir** : 1 terminal (serveur), 1 terminal (rejeu et commandes), navigateur à 125 % avec 4 onglets : `/health`, console SQL ClickHouse, Langfuse, `BACKTEST_RESULTS.md`.
- **Ne pas ouvrir** : `/operator`. Approuver/Rejeter n'y marche que sur le run local, pas sur les lignes d'Amont.
- **Action unique à faire en premier** : lancer le serveur avec `AMONT_NO_RESET=1 ./run.sh` (voir §2, étape 1). Ne jamais lancer `./run.sh` sans cette variable : il vide `predictions`, `alerts` et `prescriptions` (`projects/amont/run.sh:13-23`).

## 2. Check-list avant la prise

- [ ] **Fermer** : tout onglet ou fenêtre montrant un `.env`, une clé Mistral, Langfuse (page des clés d'API), identifiants ClickHouse, historique d'éditeur. Notifications Windows coupées.
- [ ] **Affichage** : navigateur à 125 %, police des terminaux 18 pt minimum, fenêtres en plein écran une à la fois. Micro testé 10 s.
- [ ] **Étape 1, terminal 1** : `cd /c/Kerval/lab/ahead-of-time-hackathon/projects/amont` puis `AMONT_NO_RESET=1 ./run.sh`. Attendre que `http://127.0.0.1:8000/health` réponde `ok` et que `tick` dans `/status` soit au moins 3 (environ 30 s, à noter : `<lu à l'écran>`).
- [ ] **Étape 2, vérifier `observations` propre** (console SQL) : `SELECT count(), uniqExact(ts) FROM observations`. Les deux nombres doivent être égaux. Sinon : **ne pas filmer la variante A** (lignes en double = fausse alerte).
- [ ] **Étape 3, état de `alerts` et `prescriptions`** : ouvrir `/alerts?limit=5` et `/prescriptions?limit=5`. Noter l'`alert_id` d'une prescription `PENDING_HUMAN_APPROVAL` déjà en base (nécessaire pour la variante B) et son `alert_ts`.
- [ ] **Étape 4, Langfuse** : ouvrir en fenêtre privée la trace `amont_alert_triage` de cette prescription (son `langfuse_trace_id` est dans `/prescriptions`). Lire latence et coût estimé, les noter : `<lu à l'écran>`.
- [ ] **Étape 5, terminal 2, rejeu, UNE seule fois, 2 minutes avant d'appuyer sur Enregistrer** : `uv run python -m amont.replay_live --delay 135`. L'attaque arrive environ 15 s après le début de la prise (`replay_live.py:111`, timestamps décalés). Relire la ligne `[info]` : si elle affiche `[warn]` ou une erreur, corriger avant la prise, sans relancer deux fois (`projects/amont/README.md:206`). Ne pas filmer le démarrage.
- [ ] **Étape 6, onglets prêts** : `/health`, `/status`, `/alerts?limit=5`, `/prescriptions?limit=5`, console SQL, trace Langfuse, `BACKTEST_RESULTS.md` §3 (ouvert dans le navigateur ou un lecteur Markdown, pas dans un éditeur avec `.env` à côté).
- [ ] **Étape 7, commande de décision prête dans le terminal 2** (à ne pas lancer avant le plan 6), `<alert_id>` remplacé : `curl -s -X POST http://127.0.0.1:8000/prescriptions/<alert_id>/decision -H "Content-Type: application/json" -d '{"decision":"APPROVED","reviewer":"operator"}'`.
- [ ] **Étape 8** : démarrer l'enregistrement (`Win+Maj+R`, outil Capture de Windows), 3 secondes de silence, puis parler. Retake : une approbation déjà faite répond 409 ; utiliser une autre prescription en attente.

## 3. Plan par plan

Chaque phrase dite fait 20 mots ou moins. `<lu à l'écran>` : prononcer la valeur affichée, jamais de mémoire.

| # | Minutage | À l'écran (exact) | Phrase à dire (anglais) | Preuve du barème |
|---|---|---|---|---|
| 1 | 0:00-0:15 | `http://127.0.0.1:8000/health` | "This is Amont. It forecasts industrial sensors. Then it prescribes an action that a human must approve." | Cadre : décision humaine |
| 2 | 0:15-0:35 | Console SQL : `SELECT count(), max(ts) FROM observations`, relancée 2 fois à 5 s d'intervalle | "A replay script inserts one row per second into ClickHouse. The count grows. Data is a public test bench, HAI." | ClickHouse (15) |
| 3 | 0:35-1:00 | Console SQL : `SELECT model_id, count() AS n, max(run_ts) AS last_run FROM predictions GROUP BY model_id`, puis `/status` | "Every ten seconds, Timestral-28M forecasts 49 sensors. That is 294 rows per tick, stored with the model id." "Timestral runs in Python on CPU, not inside SQL." | ClickHouse (15), prévision (25) |
| 4 | 1:00-1:15 | `/status` : `top_5_sensors`, champs `forecast_t_plus_60s_q50` et `forecast_t_plus_60s_q90` en surbrillance | "Each forecast has a median, q50, and an upper bound, q90, one minute ahead. The rule: more than 2.0 standard deviations outside the range, for two ticks, raises an alert." | Décision et intervalle (15) |

### Séquence alerte : variante A (l'alerte part en direct)

Condition : à 1:15 de la prise, `/alerts?limit=5` montre une ligne **nouvelle**, `alert_ts` après le début de la prise.

| # | Minutage | À l'écran | Phrase à dire (anglais) | Preuve |
|---|---|---|---|---|
| 5A | 1:15-1:35 | `/alerts?limit=5`, `alert_ts` et `top_sensor` de la nouvelle ligne | "This alert was raised live by the rule, during the replay. Sensor: `<lu à l'écran>`. Peak: `<lu à l'écran>` sigma." | Prévision et prescription (25) |
| 6A | 1:35-2:00 | `/prescriptions?limit=5`, nouvelle ligne : `status`, `recommended_action`, `projected_impact`, puis le terminal 2 : la commande `curl` APPROVED, puis la même commande une 2e fois | "Mistral Large 4 made two calls: a critic, then a drafter. Status: pending human approval." "I approve with this call. A second call returns 409." | Multi-agent (25), décision humaine (15) |

Si la prescription n'est pas encore là à 2:00 : parler du plan 7 (Langfuse du run préparé, étape 4), revenir à `/prescriptions` avant le plan 8. Ne jamais attendre en silence plus de 5 s.

### Séquence alerte : variante B (pas d'alerte en direct)

Condition : à 1:15, aucune nouvelle ligne dans `/alerts`. Bascule immédiate, sans attendre.

| # | Minutage | À l'écran | Phrase à dire (anglais) | Preuve |
|---|---|---|---|---|
| 5B | 1:15-1:35 | `/alerts?limit=5` : la ligne en base, son `alert_ts` bien visible | "No alert fired live in this take. The replayed attack stayed under our threshold. We report it as it is." "This alert was stored earlier by the same pipeline." | Honnêteté sur les erreurs (25) |
| 6B | 1:35-2:00 | `/prescriptions?limit=5` : la prescription en base, puis le terminal 2 : `curl` APPROVED, puis la même commande une 2e fois | "Here is its prescription, produced by Mistral Large 4. Still pending human approval." "I approve with this call. A second call returns 409." | Multi-agent (25), décision humaine (15) |

À dire en plus en 5B **seulement si l'alerte en base vient des lignes en double** : "That earlier alert came from duplicated replay rows, a bug we fixed." Si l'origine n'est pas connue : ne rien affirmer sur l'origine, dire seulement "stored earlier". Ne jamais présenter la ligne de 5B comme un déclenchement du jour.

### Suite commune

| # | Minutage | À l'écran | Phrase à dire (anglais) | Preuve |
|---|---|---|---|---|
| 7 | 2:00-2:20 | Langfuse : trace `amont_alert_triage` de la prescription montrée (A ou B), liste des spans, puis latence et coût | "Every alert is traced in Langfuse. Five spans: web search, data, forecast, critic, drafter." "Latency `<lu à l'écran>` seconds. Estimated cost `<lu à l'écran>` dollars, from list prices times tokens." "The web search is simulated. The bulletin is fictional." | Observabilité Langfuse (20) |
| 8 | 2:20-2:30 | `BACKTEST_RESULTS.md` §3 (ligne `+2.0σ`) | "Backtest on test1: ten of thirteen attacks detected, three missed, three false wake-ups. Median delay fifty seconds." "On the held-out split, test2, the same rule detects fifteen of thirty-eight attacks, with sixty-one false wake-ups. That is our honest number." | Prévision (25), honnêteté |

Chiffres facultatifs pour le plan 8 si la voix a de la marge : F1 0,769 ; couverture 98,2 % ; 48 sensors of 49 beat the naive forecast ; 32,7 ms par inférence ; 857 fenêtres ; 41 993 prévisions. Aucun autre chiffre.

Si la prise dépasse la cible : couper d'abord la répétition de la requête au plan 2, puis les chiffres facultatifs.

## 4. Trois phrases d'honnêteté, à dire telles quelles

1. "The attacks come from the HAI dataset. They are simulated on a test bench. No real plant was attacked." (plan 2 ou 5)
2. "The hurricane bulletin is fictional. Our own server serves it. It is a scripted scenario, not a real web search." (plan 7)
3. "We chose the rule on test1, so these numbers are optimistic. On held-out test2 the same rule detects fifteen of thirty-eight attacks." (plan 8)

Ne jamais dire « held-out » à propos de nos chiffres. Si le bulletin ouragan apparaît dans `external_context` de la prescription, ouvrir `/news/hurricane-alert` 3 secondes pour le montrer.

## 5. Plan de secours (3 cas)

- **Serveur ou ClickHouse en panne pendant la prise** : arrêter, relancer l'étape 1, refaire une prise ; en dernier recours filmer les mêmes onglets en disant dès la première phrase "this is a recorded run", sans le faire passer pour du direct.
- **Aucune alerte à 1:15** : basculer en variante B tout de suite, sans relancer le rejeu (relancer = lignes en double).
- **Langfuse lent ou illisible** : utiliser l'onglet privé déjà chargé (étape 4) et dire "this trace was loaded earlier" ; si rien ne s'affiche, le dire dans la soumission, ne pas le remplacer par une capture présentée comme directe.

## 6. Après la prise

- [ ] **Export** : fichier MP4 par l'outil Capture de Windows ; renommer en `amont-demo-2026-12-05.mp4`. Format et résolution exigés : non précisés par les organisateurs.
- [ ] **Durée et son** : `ffprobe -v error -show_entries format=duration:stream=codec_type -of default=nw=1 amont-demo-2026-12-05.mp4` doit montrer une durée proche de la cible et une piste `audio`. Écouter les 10 premières secondes et les 10 dernières.
- [ ] **Aucun secret visible** : parcourir la vidéo entière en avance rapide ; arrêter sur chaque changement d'onglet. Rien de `.env`, clé, identifiant ClickHouse, page des clés Langfuse.
- [ ] **Où déposer** : mode de dépôt de la vidéo non précisé dans `HACKATHON_GUIDE.md` (il cite seulement repo GitHub, vidéo, lien Langfuse). Dépôt fait par un humain de l'équipe, jamais par un agent. Copie du fichier dans le dossier prévu par l'équipe, pas sur le Bureau.
- [ ] **Avant de publier** : lien Langfuse ouvert en fenêtre privée, ouvert depuis un second appareil, vidéo relue une fois en entier.

## Annexe : chiffres autorisés (backtest test1, Timestral-28M, règle +2.0σ, 20 s)

857 fenêtres, 41 993 prévisions, 13 épisodes évalués sur 14, 10/13 détectés, 3 manqués, 3 faux réveils, F1 0,769, délai médian 50 s, couverture 98,2 %, 48/49 capteurs meilleurs que le naïf, 32,7 ms par inférence, 294 lignes par tick. Règle choisie sur `test1` lui-même : optimiste. Held-out `test2` avec la même règle +2.0σ (`results/backtest_test2_results.json`, 3 797 fenêtres, 63,28 h) : 15 épisodes d'attaque détectés sur 38, 61 faux réveils sur 83, F1 événement 0,317, délai médian 70 s. Sources : `projects/amont/BACKTEST_RESULTS.md` §2, §3, §6.
