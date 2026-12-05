# AGENTS.md — Orchestrateur Hackathon *Ahead of Time* (Mistral × ClickHouse)

Contexte partagé pour **Antigravity (`agy`)**, **Mistral Vibe (`vibe`)**, et l'orchestration via **Paseo**.
Lire aussi `PROFILE.md` s'il est présent en local pour adapter le niveau technique et le style de réponse.

## 1. Architecture du Workspace (Orchestrateur + Sous-projets)
Ce repo racine est l'**orchestrateur** (documentation, contexte, datasets, coordination multi-agents). **Ne pas mettre de code applicatif Python à la racine.**

```text
Hackhathon Mistral/
├── AGENTS.md                        # Règles partagées Antigravity / Vibe / Paseo
├── PROFILE.md                       # Profil, expertises et préférences d'Eliott
├── HACKATHON_GUIDE.md               # Playbook officiel du hackathon (5 déc. 2026)
├── docs/                            # Notes d'architecture, specs, pitch, annonces
├── datasets/                        # CSV / Parquet bruts du jour J (gitignored)
└── projects/                        # Sous-projets isolés (chacun avec pyproject.toml + .venv)
    └── starter-forecast-prescribe/  # Starter kit validé (chDB/ClickHouse + Timestral + Mistral Large 4 + Langfuse)
```

Tout nouveau service ou projet créé demain va dans `projects/<nom-du-projet>/` avec son propre `pyproject.toml` géré via `uv`.

## 2. Règles non négociables du hackathon
- **Date & lieu** : Samedi 5 décembre 2026, Paris — Thème : **"Forecast, then prescribe."**
- **Stack imposée** :
  1. **ClickHouse** (`chdb` en dev local, ClickHouse Cloud en prod via `CLICKHOUSE_MODE=cloud`).
  2. **Timestral** (`mistralai/Timestral-28M` / `mistralai/Timestral-209M`, inférence locale PyTorch).
  3. **Mistral Large 4** (`model="mistral-large-4"`).
  4. **Langfuse** (toutes les exécutions d'agent tracées dans Langfuse).
- **Backtest obligatoire** : au moins un backtest rolling-origin strictement sur données non vues (zéro fuite temporelle sur covariables ou normalisation).
- **Safety / HITL** : *"Nothing touches the real world without a human saying yes."*
  Toute prescription reste en `status="pending_approval"` jusqu'à validation humaine explicite (`decide(..., approve=True)`).

## 3. Pièges SDK vérifiés (ne pas réinventer)
- **Mistral SDK (`mistralai==3.11.0`)** :
  - Importer `from mistralai.client import Mistral` (et NON `from mistralai import Mistral`).
  - `mistral-large-4` renvoie une liste `[ThinkChunk(...), TextChunk(...)]` dans `response.choices[0].message.content` → filtrer sur `chunk.type == "text"` avant de parser du JSON.
- **Langfuse SDK (`langfuse==5.3.0`)** : importer `from langfuse import observe, get_client` (et NON `langfuse.decorators`). Appeler `flush_traces()` en fin de script CLI.
- **Timestral (`timestral==1.0.0`)** :
  - `TimestralForecaster.from_pretrained(model_id, device="cpu")`
  - `forecast(context, prediction_length=..., clip_nonnegative=False, symmetric_averaging=False)` pour préserver le support des séries signées/asymétriques (prix spot, déséquilibres, etc.).
- **FastAPI + OpenTelemetry (`fastapi>=0.165` + `langfuse==5.3.0`)** : passer `telemetry={"tracing": False, "logs": False, "metrics": False}` à `FastAPI(...)` pour éviter le conflit `opentelemetry._logs.get_logger`.
- **ClickHouse** : `ReplacingMergeTree(version)` + `FINAL` pour les changements d'état HITL (éviter `ALTER TABLE ... UPDATE`).

## 4. Règles de collaboration pour les agents
- **Réponses assertives**, **code complet à copier-coller**, **honnêteté intellectuelle stricte** (distinguer ce qui est exécuté/vérifié de ce qui est inféré).
- Toujours cadrer l'architecture ou le sous-projet cible avant de générer beaucoup de code.
- **Paseo multi-agents** :
  - **Antigravity (`agy`)** : architecture, data/ClickHouse SQL, modélisation Timestral/covariables, backtests quantitatifs, tests.
  - **Mistral Vibe (`vibe` / `mistral-large-4-0`)** : scripts d'ingestion, prompts de prescription, UI/dashboard rapide.
  - Utiliser un **worktree séparé** si deux agents modifient le même sous-projet en parallèle.
