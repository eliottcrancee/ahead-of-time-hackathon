# BUILT-BEFORE: what was built during the event, and what was not

Source: `git log --reverse --format='%ad %an %s' --date=iso` on branch `antoine/conformite` (state of 5 December 2026). Anything git cannot prove is marked **to be confirmed by the team**.

## Written during the event (verifiable in git)

- Every commit in this repository is dated 5 December 2026, from 10:48 (first commit) to 15:10 (Europe/Paris). No earlier history exists in the repo.
- `projects/amont`: ClickHouse ingestion of HAI (`ingest_hai.py`), the Timestral quantile backtest (`backtest_timestral.py`, 28M vs 209M), the real-time FastAPI server (`server.py`), the agent worker with Langfuse tracing (`agent_worker.py`), the live replay (`replay_live.py`), `run.sh`. Committed from 12:08 onward.
- `projects/starter-forecast-prescribe` extensions (read-only agents, critic scored in Langfuse, human approval, `/operator` screen, hybrid mode with a real HAI window) and `projects/backtest-langfuse`: committed from 11:35 UTC (12:35 Paris) onward under the author name "Claude" and through pull requests merged by Kodoque1.
- `docs/HAI_DATASET.md`, `docs/presentation/`, this file and the README rule table.

## Not written by the team

| What | Origin |
|---|---|
| HAI 23.05 dataset | Public dataset, ingested and label-aligned by us, not created by us |
| Timestral 28M and 209M | Mistral models |
| Mistral Large 4, Langfuse, ClickHouse Cloud | Third-party services |
| Official slides PDF in `docs/` | Organisers |
| `projects/starter-forecast-prescribe` base | First committed at 10:48 in the initial commit ("starter kit"). Whether it comes from the organisers or was written by the team: **to be confirmed by the team** |

## Not in this repository

- Preparation notes from before the event (ideation, research, plans for an earlier project idea) are not in this repository and are not part of the submission. Exact list and dates: **to be confirmed by the team**.
- Whether any code, prompt or schema was reused from that earlier work, and whether any file was written before 10:00 and committed later (commit times can differ from writing times): **to be confirmed by the team**.

## Tools used

AI coding assistants were used; to be detailed by the team (which assistants, which parts). The git author name "Claude" on several commits indicates at least one was used.

## What this file does not claim

No claim that the code was written without assistance, and no claim about work outside this repository beyond the lines above.
