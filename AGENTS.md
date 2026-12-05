# AGENTS.md — Orchestrateur Hackathon *Ahead of Time* (Mistral × ClickHouse)

Contexte partagé pour **Antigravity (`agy`)**, **Mistral Vibe (`vibe`)**, et l'orchestration via **Paseo**.
Lire aussi `PROFILE.md` s'il est présent en local pour adapter le niveau technique et le style de réponse.

## 1. Architecture du Workspace (Orchestrateur + Sous-projets)
Ce repo racine est l'**orchestrateur** (documentation, contexte, datasets, coordination multi-agents). **Ne pas mettre de code applicatif Python à la racine.**

```text
Hackhathon Mistral/
├── AGENTS.md                        # Règles partagées Antigravity / Vibe / Paseo
├── PROFILE.md                       # Profil & équipe (gitignored, local)
├── HACKATHON_GUIDE.md               # Horaires, barème 100 pts & règles officielles
├── BUILT-BEFORE.md                  # Ce qui a été préparé avant l'événement
├── prep/                            # Scripts Hub'Eau, séries légères et tests préparés la veille
├── docs/                            # Slides officielles, specs, notes
├── datasets/                        # Fichiers CSV / Parquet locaux (gitignored)
└── projects/
    └── amont/                       # Projet actif (ClickHouse Cloud HAI 23.05 + Timestral + Mistral Large 4 + Langfuse)
```

Tout nouveau service ou module reste dans `projects/<nom-du-projet>/` avec son propre `pyproject.toml` et `.venv` géré via `uv`.

## 2. Règles non négociables du hackathon
- **Date & lieu** : Samedi 5 décembre 2026, Paris (18 rue de Paradis) — Thème : **"Forecast, then prescribe."**
- **Deadlines** : **12h30** enregistrement équipe · **16h00 hard stop** (soumettre repo + courte vidéo + lien Langfuse).
- **Stack imposée** :
  1. **ClickHouse Cloud** (`hai_23_05` : 1 180 800 lignes × 86 capteurs à 1 Hz, port **`443`** car le Wi-Fi bloque `8443`).
  2. **Timestral** (`mistralai/Timestral-28M`, `-123M` ou `-209M`, inférence locale PyTorch CPU ; la taille se choisit par backtest, cf. `docs/STACK-ET-PROJET.md` §6). Tous les forecasts et scores d'anomalie doivent venir de Timestral.
  3. **Mistral Large 4** (`model="mistral-large-4"`, ou plus petit modèle Mistral pour sous-agents).
  4. **Langfuse** (100% des runs d'agents tracés, au moins 1 eval scoré, coût par run).
- **Backtest obligatoire** : au moins un backtest rolling-origin strictement sur données non vues (zéro fuite temporelle sur covariables ou normalisation).
- **Safety / HITL** : *"Nothing touches the real world unsupervised."* Toute prescription reste en attente de validation humaine explicite.

## 3. Pièges SDK & infra vérifiés (ne pas réinventer)
- **Wi-Fi école & ClickHouse Cloud** : le port `8443` est bloqué par le Wi-Fi → utiliser **`CLICKHOUSE_PORT=443`** (`secure=True`).
- **Mistral SDK (`mistralai==3.11.0`)** :
  - Importer `from mistralai.client import Mistral` (et NON `from mistralai import Mistral`).
  - `mistral-large-4` renvoie une liste `[ThinkChunk(...), TextChunk(...)]` dans `response.choices[0].message.content` → filtrer sur `chunk.type == "text"` avant de parser du JSON.
- **Langfuse SDK (`langfuse==5.3.0`)** : importer `from langfuse import observe, get_client` (et NON `langfuse.decorators`). Appeler `get_client().flush()` en fin de script CLI.
- **Timestral (`timestral==1.0.0`)** :
  - `TimestralForecaster.from_pretrained(model_id, device="cpu")`
  - `forecast(context, prediction_length=..., clip_nonnegative=False, symmetric_averaging=False)` pour préserver le support des séries signées/asymétriques et éviter la 2e passe miroir.
- **FastAPI + OpenTelemetry (`fastapi>=0.165` + `langfuse==5.3.0`)** : passer `telemetry={"tracing": False, "logs": False, "metrics": False}` à `FastAPI(...)` pour éviter le conflit `opentelemetry._logs.get_logger`.
- **ClickHouse** : `ReplacingMergeTree(version)` + `FINAL` pour les changements d'état HITL (éviter `ALTER TABLE ... UPDATE`).

## 4. Règles de collaboration pour les agents
- **Réponses assertives**, **code complet à copier-coller**, **honnêteté intellectuelle stricte** (distinguer ce qui est exécuté/vérifié de ce qui est inféré).
- Toujours cadrer l'architecture ou le sous-projet cible avant de générer beaucoup de code.
- Utiliser un **worktree séparé** dans Paseo si deux agents modifient le même sous-projet en parallèle.
