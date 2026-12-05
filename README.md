# Amont — Ahead of Time (Hackathon Mistral × ClickHouse, Paris)

Autonomous zero-shot cyber-physical monitoring & human-in-the-loop response across **1.18M+ industrial sensor rows (`HAI 23.05`)** stored in **ClickHouse Cloud**.

**Langfuse project (traces, scores, cost per run):** https://cloud.langfuse.com/project/cmxa9762m000ead0jofvigrx2

## Architecture du repo

```text
.
├── AGENTS.md                        # Règles & pièges SDK vérifiés (Antigravity / Vibe / Paseo)
├── HACKATHON_GUIDE.md               # Horaires officiels, barème jury & règles
├── docs/                            # Slides officielles, specs & notes
└── projects/
    ├── amont/                       # Projet principal Python (uv + pyproject.toml)
    └── backtest-langfuse/           # Publication des évaluations backtest dans Langfuse
```

## Quickstart (`projects/amont`)

Prérequis : [`uv`](https://docs.astral.sh/uv/) installé et un fichier `.env` dans `projects/amont/` avec `MISTRAL_API_KEY`, `CLICKHOUSE_HOST`, `CLICKHOUSE_PORT` (443), `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_DATABASE`, `CLICKHOUSE_SECURE` (true), `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` et `LANGFUSE_BASE_URL`.

```bash
git clone https://github.com/eliottcrancee/ahead-of-time-hackathon.git
cd ahead-of-time-hackathon/projects/amont

uv sync
./run.sh        # Terminal 1 : FastAPI + Timestral-28M + Agent Mistral Large 4 + UI /operator
./live.sh       # Terminal 2 : stream temps réel ClickHouse (observations 1 Hz)
```

## Règles non négociables du hackathon
1. **Stack** : **ClickHouse Cloud** + **Timestral** (tous les forecasts et scores d'anomalie) + **Mistral Large 4** + **Langfuse** (100% des runs tracés + au moins 1 eval scoré + coût par run).
2. **Backtest obligatoire** : au moins un backtest *rolling-origin* sur données jamais vues (zéro fuite temporelle).
3. **Safety / HITL** : *"Nothing touches the real world unsupervised."*
4. **Deadlines** : **12h30** enregistrement équipe · **16h00 hard stop** (repo + courte vidéo + lien Langfuse).

## How we meet the rules

Evidence over polish: each row points to the file or endpoint that proves the claim. "partial" means we do not fully meet it.

Note (freeze, commit `0449279`): `projects/starter-forecast-prescribe` was removed from `main`; the operator screen now lives in `projects/amont` (`/operator`). Lines below that cite the starter (`ro-check`, `MOVE4_READONLY_CRITIC.md`, chDB) describe code that is only in the git history, not in the frozen tree.

| Ground rule | Status | Where to check |
|---|---|---|
| Timestral does the forecasting | yes | `projects/amont/src/amont/server.py` (live quantile forecasts, Timestral-28M, every 10 s), `projects/amont/backtest_timestral.py`. Timestral runs in Python (PyTorch CPU) on 10 s buckets aggregated in SQL, not inside SQL. |
| Everything lands in ClickHouse | partial | `projects/amont`: `observations`, `predictions`, `alerts`, `prescriptions` in ClickHouse Cloud (`GET /health`, `GET /alerts`, `GET /prescriptions`). `projects/starter-forecast-prescribe` defaults to a local chDB for its app tables (`CLICKHOUSE_MODE=chdb`). Backtest results are a JSON file plus a Langfuse dataset, not a ClickHouse table. |
| Everything shows up in Langfuse | partial | Traced: every Mistral Large 4 run of `projects/amont/src/amont/agent_worker.py` (eval score + estimated cost per run, trace id stored in `prescriptions.langfuse_trace_id`); critic scores in `projects/starter-forecast-prescribe` (`MOVE4_READONLY_CRITIC.md`); backtest dataset and runs via `projects/backtest-langfuse`. Not traced: the Timestral ticks of `server.py`. Cost is an estimate at fixed prices. |
| Show one backtest | partial | `projects/amont/BACKTEST_RESULTS.md` (rolling-origin on `test1`, calibration on `train1`, 13 of 14 attacks evaluated, 3 missed, 3 false wake-ups). The detection rule was picked on `test1` itself, so the numbers are optimistic; Held-out `test2` with the same +2.0σ rule (`results/backtest_test2_results.json`, 3,797 windows, 63.28 hours): 15 of 38 attack episodes detected, 61 false wake-ups out of 83, event F1 0.317, median delay 70 s. |
| Nothing touches the real world unsupervised | yes (nothing is executed) | Prescriptions stay `PENDING_HUMAN_APPROVAL` until `POST /prescriptions/{alert_id}/decision` (`projects/amont`); read-only agent identity, critic and approval queue in `projects/starter-forecast-prescribe` (`ro-check`, `/api/approvals`, `/operator`). No actuator is connected: recommendations are text. |
| Tell us what's new | yes | [`BUILT-BEFORE.md`](./BUILT-BEFORE.md): what was written during the event, what comes from elsewhere, what is still to be confirmed by the team. |

Scripted scenario, not a real web search: the "hurricane bulletin" (`GET /news/hurricane-alert` in `server.py`, `simulated_web_search` in `agent_worker.py`) is a fictional page served by our own server and injected into one alert out of two by the demo harness. Ground truth is the HAI labels.

## Run it

- `projects/amont` (real-time server + agent worker): see [`projects/amont/README.md`](./projects/amont/README.md). Warning: `run.sh` truncates `predictions`, `alerts` and `prescriptions` in ClickHouse unless `AMONT_NO_RESET=1`.
- `projects/starter-forecast-prescribe` (operator screen `/operator`, read-only agents, critic): `uv run ahead-of-time-starter serve`, then open `http://127.0.0.1:8000/operator`. Other commands in `projects/starter-forecast-prescribe/MOVE4_READONLY_CRITIC.md`. Both services default to port 8000: use `--port` or `AMONT_PORT` to run them side by side.
- `projects/backtest-langfuse`: `uv run python publish_backtest.py --dry-run`, see its README.
- Presentation material (demo script, video plan, jury Q&A): `docs/presentation/`.

## Known limits (from our own blind audit, 5 Dec)

- No authentication on any endpoint; CORS is open (`*`) on the amont API; the reviewer name is free text.
- Operator screen (`starter-forecast-prescribe`): the "senior" approval gate is a client-sent boolean, not an access control.
- If the Mistral key is missing or the call fails, the starter's drafter falls back to hard-coded offline text and the screen does not say so.
- "Escalate" on the operator screen only writes a Langfuse score; it reports success even when nothing was recorded; nobody is notified.
- On the operator screen, Approve/Reject works on the local run only; rows read live from the amont tables are read-only.
- The starter's own app tables are tested on local chDB only; its cloud mode is not supported (table name clash with amont's `prescriptions`).
- When the live source fails, the operator screen silently falls back to fixtures (badge tooltip only).
- The legacy dashboard at `/` of the starter injects LLM output into HTML without escaping (the `/operator` screen does escape).
- `replay_live.py` now deletes the time window it is about to write, so two runs no longer overlap. Rows doubled by earlier runs (5 Dec, 13:17 to 14:17 UTC) are still in the shared `observations` table and produced one false alert.
- Live rule vs backtest: with the default settings (2 consecutive 10 s buckets above +2.0 sigma), two replays on fresh tables did not raise an alert. `test1` burst 3: one bucket only above the threshold. `test1` burst 14 (the default replay): one bucket at 5.3 sigma on `P1_FT03`, then 0.4 sigma. Likely cause, not proven: the live server compares each bucket to the 1-step forecast, which follows the new level one bucket later, while the backtest scores 6 horizons from a fixed origin. `AMONT_PERSISTENCE_TICKS=1` makes the live rule fire on one bucket; that setting has no backtest.
- ClickHouse Cloud timed out for several minutes during our tests (10 s read timeout). The replay now retries each insert 5 times, then stops with an error.
- No automated tests in `projects/amont`; the starter's tests cover the critic with a dummy forecaster, not Timestral.
