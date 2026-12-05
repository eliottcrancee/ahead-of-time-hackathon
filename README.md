# Ahead of Time — Hackathon Mistral × ClickHouse (5 déc. 2026, Paris)

Workspace orchestrateur + sous-projets Python (`uv`) pour le thème **"Forecast, then prescribe."**

## Architecture du repo

```text
.
├── AGENTS.md                        # Contexte & pièges SDK vérifiés pour agents (Antigravity / Vibe / Paseo)
├── HACKATHON_GUIDE.md               # Playbook, horaires & règles jury
├── docs/                            # Specs, schémas, notes du jour J
├── datasets/                        # Datasets CSV / Parquet (gitignored)
└── projects/
    └── starter-forecast-prescribe/  # Starter kit fonctionnel (ClickHouse + Timestral + Mistral Large 4 + Langfuse + HITL)
```

> Chaque service ou module du hackathon vit dans `projects/<nom>/` avec son propre `pyproject.toml` géré via `uv`.

## Quickstart (pour les teammates)

Prérequis : [uv](https://docs.astral.sh/uv/) installé.

```bash
git clone https://github.com/eliottcrancee/ahead-of-time-hackathon.git
cd ahead-of-time-hackathon/projects/starter-forecast-prescribe

cp .env.example .env
# Remplir MISTRAL_API_KEY, LANGFUSE_* et (optionnel) CLICKHOUSE_MODE=cloud

uv sync --frozen
uv run pytest -v
uv run ahead-of-time-starter serve --port 8000
```

Ouvrir `http://127.0.0.1:8000` (dashboard interactif avec cône d'incertitude `q10–q90`, backtest hors échantillon et file de validation HITL).

## Commandes CLI utiles

```bash
uv run ahead-of-time-starter seed --force
uv run ahead-of-time-starter backtest --series dc-paris-gpu-temp --horizon 24 --windows 3
uv run ahead-of-time-starter prescribe --series dc-paris-gpu-temp --horizon 24
uv run ahead-of-time-starter approvals
uv run ahead-of-time-starter decide <prescription_id> --approve
```

## Règles non négociables du hackathon
1. **Stack** : **ClickHouse** (`chdb` en dev local, ClickHouse Cloud en prod) + **Timestral** (`28M`/`209M`) + **Mistral Large 4** (`mistral-large-4`) + **Langfuse**.
2. **Observabilité** : toutes les exécutions d'agent tracées dans Langfuse.
3. **Backtest** : au moins un backtest rolling-origin strictement sur données non vues (zéro fuite temporelle).
4. **Safety / HITL** : *"Nothing touches the real world without a human saying yes."*
