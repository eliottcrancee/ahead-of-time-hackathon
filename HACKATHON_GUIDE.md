# Guide — Hackathon Mistral × ClickHouse : *Ahead of Time*

**Date :** Samedi 5 décembre 2026 — Albert School / Eugenia School, 18 rue de Paradis, Paris  
**Projet :** `projects/amont/` — Dataset **`HAI 23.05`** (1 407 301 lignes, 86 capteurs P1/P2/P3/P4 à 1 Hz, 52 attaques labellisées) et débits Hub'Eau du Rhône autour de Génissiat (`prep/hubeau/`)

---

## 1. Horaires officiels (extraits des slides)

| Horaire | Étape | Notes critiques |
|---|---|---|
| **10:00–16:00** | Hack time | — |
| **12:30** | Déjeuner & **Team Registration** | Enregistrer le nom d'équipe + les 4 membres pour avoir le numéro d'équipe |
| **15:45** | Gel du code (décision d'équipe) | Vidéo et slides préparées en parallèle avant |
| **16:00** | **HARD STOP — Soumission** | **Repo GitHub + courte vidéo de démo + lien projet Langfuse** |
| **17:00** | Round 1 | Démos de **5 min** en salles parallèles |
| **19:30** | Finalistes | Final round à 20:00 |
| **20:30–21:00** | Awards | Top 3 : $1 000 ClickHouse Cloud chacun (+ tickets Fulham vs Tottenham pour les 1ers) |

---

## 2. Barème officiel sur 100 pts (*« Evidence beats polish »*)

- **25 pts — Forecast & prescription quality** : backtest *held-out* sur données jamais vues, décisions validables par un expert, honnêteté sur les erreurs.
- **25 pts — Multi-agent design** : rôles clairs (`Data` → `Forecast` → `Critic` → `Drafter`) + agents qui s'arrêtent et demandent avant toute action risquée.
- **20 pts — Observability & evaluation (Langfuse)** : 100% des runs tracés + **au moins 1 eval scoré** + **coût par run**.
- **15 pts — ClickHouse at scale** : le SQL fait le lourd, beaucoup de séries, tous les forecasts persistés (horodatage + taille du modèle).
- **15 pts — Decision & impact** : action réaliste d'opérateur avec l'intervalle d'incertitude affiché juste à côté (`q50` vs `q90`).

---

## 3. Commandes utiles (`projects/amont`)

```bash
cd projects/amont
uv sync
uv run python -m amont.ingest_hai
uv run python demo_timestral.py
```

*(Attention Wi-Fi école : utiliser `CLICKHOUSE_PORT=443`, le port `8443` est bloqué.)*
