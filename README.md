# Amont — Ahead of Time (Mistral × ClickHouse Hackathon, Paris)

Zero-shot cyber-physical anomaly monitoring with a human-in-the-loop response, on two data sources stored in **ClickHouse Cloud**:

- **HAI 23.05**: 1.18M rows, one per second, from 86 sensors of a public industrial testbed (boiler, turbine, pumped-storage hydro), with labelled attacks to measure detection;
- **Hub'Eau**: real river flows around the Génissiat dam on the Rhône, including the flood of 22–23 November 2026.

Timestral produces every forecast and anomaly score. Mistral Large 4 agents triage each case, and a human makes every decision. The attacks come from the public HAI testbed or are simulated by us: the Génissiat dam and its operator were never attacked.

## Repository layout

```text
.
├── AGENTS.md              # Rules and verified SDK notes for our coding assistants (French)
├── BUILT-BEFORE.md        # What was prepared before the event
├── HACKATHON_GUIDE.md     # Official schedule, judging criteria and rules (French)
├── docs/                  # Official slides, HAI dataset reference, stack guide (French)
├── prep/                  # Hub'Eau scripts, light river data and feasibility tests, prepared before the event
├── datasets/              # Local raw data (gitignored)
└── projects/
    └── amont/             # Main Python project (uv + pyproject.toml)
```

## Quickstart (`projects/amont`)

Requirements: [`uv`](https://docs.astral.sh/uv/) and a `.env` file at the repository root with `MISTRAL_API_KEY`, `CLICKHOUSE_*` and `LANGFUSE_*`.

```bash
git clone https://github.com/eliottcrancee/ahead-of-time-hackathon.git
cd ahead-of-time-hackathon/projects/amont

uv sync
uv run python -m amont.ingest_hai
uv run python demo_timestral.py
```

## Hackathon rules we build against

1. **Stack**: ClickHouse Cloud + Timestral (every forecast and anomaly score) + Mistral Large 4 + Langfuse (every agent run traced, at least one scored eval, cost per run).
2. **Backtest**: at least one rolling-origin backtest on unseen data, with no temporal leakage.
3. **Safety, human in the loop**: *"Nothing touches the real world unsupervised."*
4. **Deadlines**: 12:30 team registration · 16:00 hard stop (repository + short demo video + Langfuse link).
