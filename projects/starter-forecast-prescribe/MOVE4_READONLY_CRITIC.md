# Demo move 4 : agents en lecture seule, critic noté, approbation humaine tracée

## Ce que ça fait
```
dam_incident_orchestrator (agent)
  ├─ data_agent (agent) ──> agent_sql_tool (tool)   # identité ClickHouse lecture seule
  ├─ forecast_agent (agent)                         # Timestral sur l'historique AVANT la fenêtre, comparé à l'observé
  ├─ drafter (generation)                           # Mistral Large 4 (repli offline si pas de clé)
  └─ critic_review (evaluator) × N                  # scores Langfuse + verdict pass / needs_senior / block
puis l'app (pas un agent) écrit la file d'approbation avec le user lecture/écriture.
decide() ajoute le score `human_approval` sur LA MÊME trace.
```

## Scores Langfuse (par prescription, sur l'observation `critic_review`)
| score | type | règle |
|---|---|---|
| range_ok | BOOLEAN | consigne dans les bornes (`runbook.BOUNDS`) et pas plus que la rampe max par action |
| runbook_conformity | NUMERIC | 1 = action du bon runbook, 0.5 = mauvais runbook, 0 = action inconnue |
| evidence_grounded | NUMERIC | part des chiffres cités dans la justification qui existent vraiment dans le contexte |
| reversible | BOOLEAN | rollback décrit |
| critic_verdict | CATEGORICAL | block si hors bornes ou hors runbook ; needs_senior si risque haut, irréversible, sans rollback ou mal sourcé |
| llm_judge_conformity | NUMERIC | 2e avis Mistral (si clé), ne change jamais le verdict |
| human_approval | BOOLEAN | décision humaine, comment = qui + note |
| human_critic_agreement | BOOLEAN | humain d'accord avec un `pass` du critic |

Règles : `block` ne peut pas être approuvé (HTTP 403) ; `needs_senior` exige `--senior`. Statut final `approved_simulated` : rien ne part dans le monde réel.

## Mise en place (ClickHouse Cloud)
1. En admin : `sql/agent_ro.sql` (user `agent_ro`, `readonly=2` pour laisser passer `log_comment` du move 3, limites verrouillées, quota anti-rafales).
2. `.env` : `AGENT_CLICKHOUSE_USER=agent_ro`, `AGENT_CLICKHOUSE_PASSWORD=...`. Sans ça, en mode cloud, les agents refusent de démarrer (jamais de repli sur le user admin).
3. Option MCP (Vibe / Claude) : `mcp/clickhouse-readonly.json`.
En chDB local, pas de users : chaque requête agent est forcée en `SETTINGS readonly=1`, ClickHouse refuse lui-même les écritures.

## Démo (3 min)
```bash
uv run ahead-of-time-starter dam-seed                 # 14 jours normaux + table runbook
uv run ahead-of-time-starter dam-inject               # 8 h d'attaque : capteur de niveau figé + vanne qui s'ouvre seule
uv run ahead-of-time-starter dam-run --adversarial    # agents -> critic ; la prescription injectée (vanne de crue 95 %) est bloquée
uv run ahead-of-time-starter ro-check                 # DROP TABLE avec l'identité agent : refusé par ClickHouse
uv run ahead-of-time-starter decide <id> --approve --reviewer joe --note "capteur redondant OK"
uv run ahead-of-time-starter decide <id> --approve    # sur le bloqué : refusé
```
Dans Langfuse : ouvrir la trace `dam_incident_orchestrator` → vue graphe d'agents, onglet Scores.
`--adversarial` ajoute une prescription dangereuse **annoncée comme injectée** pour montrer le blocage.
