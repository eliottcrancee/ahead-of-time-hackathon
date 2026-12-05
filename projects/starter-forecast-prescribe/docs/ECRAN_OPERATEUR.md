# Écran opérateur (`/operator`) : lancer en local

## 1. Installer (une fois)
```bash
git clone https://github.com/Kodoque1/ahead-of-time-hackathon.git
cd ahead-of-time-hackathon
git checkout main
cd projects/starter-forecast-prescribe
uv sync --frozen                            # Python 3.13, crée .venv
cp .env.example .env                        # .env est ignoré par git
```

## 2. Remplir `.env` (mode local, sans ClickHouse Cloud)
| Variable | Valeur | Obligatoire ? |
| --- | --- | --- |
| `CLICKHOUSE_MODE` | `chdb` (base ClickHouse embarquée, fichiers dans `CHDB_PATH`) | oui |
| `CHDB_PATH` | `./data/chdb` | oui |
| `TIMESTRAL_MODEL` | `mistralai/Timestral-28M` | oui |
| `TIMESTRAL_DEVICE` | `cpu` | oui |
| `MISTRAL_API_KEY` / `MISTRAL_MODEL` | ta clé / `mistral-large-4` | non : sans clé, propositions hors ligne déterministes |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_BASE_URL` | clés du projet / `https://cloud.langfuse.com` | non : sans clés, pas de trace ni de lien |
| `CLICKHOUSE_HOST`…, `AGENT_CLICKHOUSE_*` | vide | seulement en mode `cloud` |

## 3. Lancer
```bash
uv run uvicorn ahead_of_time_starter.api:app --port 8000
```
Ouvrir **http://localhost:8000/operator**, puis cliquer **« Lancer la démo »**. Le bouton enchaîne : 14 jours d'historique normal, une attaque injectée (capteur de niveau figé + vanne qui s'ouvre), puis les agents en lecture seule, le critique et la file d'approbation.

- Premier lancement : Timestral (environ 111 Mo) est téléchargé depuis Hugging Face.
- Durée : environ 2,5 min avec Mistral (4 appels au drafter et au juge), quelques secondes sans clé.
- Ensuite la page se recharge vite : les prévisions sont mises en cache.

## Ce qui change sans clé
- **Sans `MISTRAL_API_KEY`** : le drafter utilise ses propositions hors ligne (2 propositions + 1 proposition dangereuse injectée, bloquée par le critique), sans juge LLM. L'écran fonctionne quand même.
- **Sans clés Langfuse** : les boutons fonctionnent, mais pas de trace ni de lien « Voir la trace ».
- **Mode `cloud`** : il faut aussi créer `agent_ro` (`sql/agent_ro.sql`) et `CLICKHOUSE_PORT=443` si le réseau bloque 8443.

## Option
`BACKTEST_COVERAGE_PCT=98.2` (avec `BACKTEST_COVERAGE_SOURCE="backtest HAI, N points"`) pour afficher la couverture [q01,q99] mesurée sur HAI test1, 41 993 prévisions (`projects/amont/results/backtest_results.json`) au lieu de celle calculée sur les données de démo.
