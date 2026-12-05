# Amont: forecast, then prescribe, with a human in the loop

*60-second read. Mistral x ClickHouse "Ahead of Time", 5 December 2026. Items marked `[À CONFIRMER au gel]` are not verified yet.*

## The problem

An industrial site operator must decide which sensor readings to believe while the plant is under attack.

## What the system does

- **Forecasts** every analog sensor with Timestral-28M (49 sensors, 6 horizons of 10 s to 60 s, quantiles q01 to q99) every 10 seconds; inference runs in Python on CPU in 32.7 ms. ClickHouse does the aggregation (10-second buckets) and stores every forecast with its model id and run time.
- **Wakes an agent only on an alert**: a sensor outside its q01-q99 band by more than 2 sigma for 20 s. Calm ticks cost no model call.
- **Prescribes**: an orchestrator splits the work between a read-only data agent, a forecast agent, a Mistral Large 4 drafter and a critic that can block a proposal. The operator sees the action with its range, for example the q90 and the median at +60 s `[À CONFIRMER au gel]` for the exact figures of the demo run.
- **A human decides.** "Approve" records a decision with a name; nothing acts on the plant. Every run is traced in Langfuse, with scores and an estimated cost.

## Four measured numbers (HAI 23.05, split `test1`, `Timestral-28M`, rule `+2.0σ`, 20 s)

| Number | Value | Source |
|---|---|---|
| Attack episodes detected | 10 of 13, with 3 false wake-ups (event F1 0.769) | `projects/amont/BACKTEST_RESULTS.md` §3 |
| Median detection delay | 50 s (min 30 s, max 100 s) | `BACKTEST_RESULTS.md` §3, `results/backtest_results.json` |
| Sensors beating the naive forecast | 48 of 49 (median MAE gain 24.4 %) | `BACKTEST_RESULTS.md` §2 |
| Coverage of the [q01, q99] band | 98.2 % (target 98 %) | `BACKTEST_RESULTS.md` §2 |

Protocol: 857 rolling-origin windows, 41,993 forecasts, 14.28 hours, calibration on `train1` only. The rule was tuned on `test1` itself, so these numbers are optimistic. Held-out `test2` with the same +2.0σ rule (`results/backtest_test2_results.json`, 3,797 windows, 63.28 hours): 15 of 38 attack episodes detected, 61 false wake-ups out of 83, event F1 0.317, median delay 70 s.

## Limits

- The rule was chosen among five on `test1`, so 0.769 is optimistic; 3 attacks of 13 were missed, and bucket-level recall is 9.8 %.
- Attacks are replayed test-bench data or injected by us; the hurricane bulletin is a scripted scenario, not a web search; cost per run is estimated at fixed token prices.
- Timestral is not called from SQL: SQL aggregates, Python infers, ClickHouse stores. The real-time worker traces one Langfuse trace `amont_alert_triage` with five spans in sequence: `simulated_web_search`, `agent_data` (read-only SQL), `agent_forecast` (formats q50/q90, no LLM), `agent_critic` (Mistral call, `MISTRAL_CRITIC_MODEL`, default = `MISTRAL_MODEL`; verdict CONFIRM / DOWNGRADE / INSUFFICIENT_EVIDENCE) and `agent_drafter` (Mistral Large 4). That is two Mistral calls per alert (critic + drafter); on INSUFFICIENT_EVIDENCE the code forces the action "escalate to a human, no action"; a human decision already taken cannot be reversed (HTTP 409). Price: Mistral Large 4 at $0.70 in / $2.10 out per million tokens (docs.mistral.ai/inference/pricing, read 5 Dec 2026); the cost per run stays an estimate (tokens x catalogue price).

## Where the proof is, per scoring criterion

| Criterion (points) | Proof |
|---|---|
| Forecast and prescription quality (25) | `projects/amont/BACKTEST_RESULTS.md` and `results/backtest_results.json` (rolling origin, misses listed in §4); held-out `test2`: 15 of 38, event F1 0.317 (`results/backtest_test2_results.json`) |
| Multi-agent design (25) | Langfuse graph of `dam_incident_orchestrator`; `projects/starter-forecast-prescribe/MOVE4_READONLY_CRITIC.md` (roles, read-only identity, critic blocks, 403 on a blocked approval) |
| Observability (20) | Langfuse trace of the demo run: latency, estimated cost, scores `range_ok`, `runbook_conformity`, `evidence_grounded`, `critic_verdict`, `human_approval`, `context_groundedness` |
| ClickHouse at scale (15) | Tables `observations`, `predictions` (294 rows per tick, 49 series), `prescriptions`; SQL bucketing in `projects/amont/src/amont/server.py` |
| Decision and impact (15) | `/operator` screen: action with q50 and q90 at +60 s next to it, Approve / Reject / Escalate, reviewer name recorded |
