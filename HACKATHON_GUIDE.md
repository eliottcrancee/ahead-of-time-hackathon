# Guide Complet — Hackathon Mistral × ClickHouse : *Ahead of Time*

**Date :** Samedi 5 décembre 2026 — Paris (en présentiel)  
**Thème :** **"Forecast, then prescribe."**  
**Poste :** MacBook Apple M5 Pro · 24 Go RAM · Python 3.13 (`uv`) · Paseo · VS Code · `vibe 3.2.1` · `agy`

---

## 1. Planning du jour J (5 déc. 2026)

| Horaire | Étape | Objectif |
|---|---|---|
| **09:00** | Accueil, petit-déj & networking | Récupérer accès ClickHouse Cloud, crédits Mistral API, clés Langfuse, datasets officiels |
| **09:45** | Opening & Team Matching | Pitcher un angle fort (ex: énergie/dispatch/imbalance si dataset compatible) & verrouiller l'équipe |
| **10:30** | Technical Kickoff & Start | Créer `projects/<hackathon-app>/` (ou copier `projects/starter-forecast-prescribe/`), brancher `.env`, ingérer le dataset |
| **13:00** | Déjeuner | Jalon : **ClickHouse + Timestral + première trace Langfuse fonctionnels** |
| **15:30** | Freeze core | Backtest unseen-data chiffré (avec vs sans covariables) + prescriptions Mistral Large 4 + UI HITL |
| **17:30** | Finalist Demos | Démo 3 min : problème → SQL ClickHouse → quantiles Timestral (`q10–q90`) → prescription Mistral Large 4 → clic humain → trace Langfuse |
| **18:30** | Award Ceremony | — |

---

## 2. Les 3 Règles Impératives du Jury

1. **Stack officielle utilisée de bout en bout :**
   - **ClickHouse** (séries temporelles, features/agrégats SQL, état HITL).
   - **Timestral** (`mistralai/Timestral-28M` pour itérer vite, `mistralai/Timestral-209M` pour la précision max ; 21 quantiles, jusqu'à 32 768 pas de contexte, covariables passées & futures connues).
   - **Mistral Large 4** (`mistral-large-4`) pour le raisonnement décisionnel et la génération de prescriptions structurées.
   - **Langfuse** : chaque exécution d'agent doit être tracée dans Langfuse.
2. **Au moins un backtest sur données non vues :**
   - Rolling-origin hors échantillon : MAE, RMSE, MAPE, Pinball Loss / couverture 80% (`[q10, q90]`).
3. **Human-in-the-Loop (HITL) :**
   - *"Nothing touches the real world without a human saying yes."*
   - Persister en `pending_approval` avant toute action externe.

---

## 3. Structure Orchestrateur & Sous-projets

```text
Hackhathon Mistral/
├── AGENTS.md                          # Règles partagées Antigravity / Vibe / Paseo
├── PROFILE.md                         # Profil & préférences d'Eliott
├── HACKATHON_GUIDE.md                 # Ce guide
├── docs/                              # Specs, schémas, notes du jour J
├── datasets/                          # Fichiers CSV/Parquet bruts (gitignored)
└── projects/
    └── starter-forecast-prescribe/    # Starter kit Python/uv prêt et testé
```

Lancer le starter kit de référence :
```bash
cd projects/starter-forecast-prescribe
cp .env.example .env
uv run pytest -v
uv run ahead-of-time-starter serve --port 8000
```

---

## 4. Pistes à fort levier (surtout avec ton background TSF Énergie)

1. **Prescriptions pilotées par la queue de distribution (`q90` / `q10`), pas juste `q50` :**
   - *Ex. asymétrie de coût* : si `q50` reste dans les clous mais que `q90` dépasse un seuil critique (prix négatif/spike, congestion, saturation thermique), l'agent recommande une couverture / pré-positionnement préventif chiffré.
2. **Démonstration d'ablation dans le backtest :**
   - Comparer `Timestral` univarié vs `Timestral + known_covariates` (calendrier, météo prévue, charge planifiée) sur fenêtres non vues : preuve quantitative immédiate pour le jury.
3. **Boucle HITL + Langfuse live en démo :**
   - Cliquer sur **Approve & Execute** dans l'UI, montrer le changement d'état `FINAL` dans ClickHouse, puis basculer sur l'arbre de trace Langfuse complet.
