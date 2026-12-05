-- Demo move 4: read-only identity for every agent (run once as admin on ClickHouse Cloud).
-- Replace `default` with your database if different, and set a real password.

-- readonly = 2 (not 1): agents may set per-query settings such as log_comment (move 3: trace_id
-- on every query) but can never write. Limits below are pinned so agents cannot raise them.
CREATE SETTINGS PROFILE IF NOT EXISTS agent_profile SETTINGS
    readonly = 2,
    max_execution_time = 10 MAX 10,
    max_result_rows = 200000 MAX 200000,
    max_memory_usage = 2000000000 MAX 2000000000;

CREATE USER IF NOT EXISTS agent_ro IDENTIFIED BY 'CHANGE_ME' SETTINGS PROFILE 'agent_profile';

GRANT SELECT ON default.metrics_ts TO agent_ro;
GRANT SELECT ON default.runbook TO agent_ro;
-- No grant on prescriptions: the approval queue is written by the app user only.

-- Agents query in bursts (ClickHouse Agents blog, 09/06): cap them.
CREATE QUOTA IF NOT EXISTS agent_burst FOR INTERVAL 1 minute MAX queries = 120 TO agent_ro;

-- Checks
-- SHOW GRANTS FOR agent_ro;
-- As agent_ro: DROP TABLE default.prescriptions;   -- expect Code 164 READONLY / 497 ACCESS_DENIED
