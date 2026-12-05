# Backtest Timestral → Langfuse

Publie dans Langfuse le backtest déjà calculé par `projects/amont/backtest_timestral.py`
(fichier `projects/amont/results/backtest_results.json`). Rien n'est recalculé.

```bash
uv run projects/backtest-langfuse/publish_backtest.py --dry-run   # aperçu
uv run projects/backtest-langfuse/publish_backtest.py             # publication
```

Ce qui est créé :

- Dataset `dam-backtest-hai-test1` : 13 items, un par attaque HAI 23.05 `test1` (fenêtre + label).
- Run `dam-backtest-hai-test1-timestral-28m` (règle `+2.0σ`) et `dam-backtest-hai-test1-timestral-209m` (règle `+2.5σ`),
  chacun à la règle recommandée pour ce modèle dans le JSON.
  - Scores par attaque : `detected` (0/1), `detection_delay_s`, `peak_excess_sigma`.
  - Scores du run : `precision`, `recall`, `event_f1`, `false_alarms`, `false_alarms_per_hour`, `median_delay_s`, `live_latency_ms`.

Relançable sans risque : items upsertés par id fixe, run existant ignoré (`--force` publie un nouveau run horodaté).
Aucune suppression ni modification de l'existant.

Dans l'UI Langfuse : projet → **Datasets** → `dam-backtest-hai-test1` → onglet **Runs / Experiments**.
