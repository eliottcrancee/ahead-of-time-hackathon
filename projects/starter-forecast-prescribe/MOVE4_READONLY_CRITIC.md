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

## Hybrid mode: real HAI data, nothing written to the shared cloud DB

Teammates own `default.hai_23_05` on ClickHouse Cloud. The demo reads it, never writes it:

```bash
# once, as admin (already done 2026-12-05): GRANT SELECT ON default.hai_23_05 TO agent_ro;
export CLICKHOUSE_MODE=chdb DAM_SOURCE=hai CLICKHOUSE_PORT=443   # 8443 is blocked on venue Wi-Fi; app tables (metrics_ts, runbook, prescriptions) stay local
uv run ahead-of-time-starter dam-import-hai   # reads test1 21:52:20-22:48:20 (10 s buckets) as agent_ro
uv run ahead-of-time-starter dam-run --adversarial
```

Mapping: level = `P1_LIT01`, gate 1 = `P1_PCV01Z` (valve forced open by the labelled 22:47 attack), outflow = `P1_FT03`.
Only the last 8 points (80 s) are the labelled attack, so the forecast context is clean (previous attack ends 21:39). `DAM_SOURCE=hai` swaps the level/outflow bounds to HAI's normal range.
Series ids and units keep the dam names (m, m3/s) for the story; values are HAI's raw scale.
To show engine-level refusal on the cloud too: `CLICKHOUSE_MODE=cloud uv run ahead-of-time-starter ro-check`.
