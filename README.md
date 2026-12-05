# Amont — Ahead of Time (Hackathon Mistral × ClickHouse, Paris)

Autonomous zero-shot cyber-physical monitoring & human-in-the-loop response across **1.18M+ industrial sensor rows (`HAI 23.05`)** stored in **ClickHouse Cloud**.

## Architecture du repo

```text
.
├── AGENTS.md                        # Règles & pièges SDK vérifiés (Antigravity / Vibe / Paseo)
├── HACKATHON_GUIDE.md               # Horaires officiels, barème jury & règles
├── docs/                            # Slides officielles, specs & notes
├── datasets/                        # Données brutes locales (gitignored)
└── projects/
    ├── amont/                       # Projet principal Python (uv + pyproject.toml)
    └── starter-forecast-prescribe/  # Starter + Move 4 (agents lecture seule, critic, HITL) — voir MOVE4_READONLY_CRITIC.md
```

## Quickstart (`projects/amont`)

Prérequis : [`uv`](https://docs.astral.sh/uv/) installé et un fichier `.env` à la racine avec `MISTRAL_API_KEY`, `CLICKHOUSE_*` et `LANGFUSE_*`.

```bash
git clone https://github.com/eliottcrancee/ahead-of-time-hackathon.git
cd ahead-of-time-hackathon/projects/amont

uv sync
uv run python -m amont.ingest_hai
uv run python demo_timestral.py
```

## Règles non négociables du hackathon
1. **Stack** : **ClickHouse Cloud** + **Timestral** (tous les forecasts et scores d'anomalie) + **Mistral Large 4** + **Langfuse** (100% des runs tracés + au moins 1 eval scoré + coût par run).
2. **Backtest obligatoire** : au moins un backtest *rolling-origin* sur données jamais vues (zéro fuite temporelle).
3. **Safety / HITL** : *"Nothing touches the real world unsupervised."*
4. **Deadlines** : **12h30** enregistrement équipe · **16h00 hard stop** (repo + courte vidéo + lien Langfuse).
