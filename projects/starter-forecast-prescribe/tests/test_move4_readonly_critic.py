"""Demo move 4: read-only agents, critic gate, human approval."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ahead_of_time_starter.agent import ForecastPrescribeAgent
from ahead_of_time_starter.critic import Critic, check_evidence, check_range, check_runbook
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import ForecastResult
from ahead_of_time_starter.incident import DamIncidentPipeline, inject_incident, seed_dam
from ahead_of_time_starter.readonly import AgentSQL, ReadOnlyViolation, precheck

from test_pipeline import _temp_settings


class FlatForecaster:
    """Fast stand-in for Timestral: carries the last value with a narrow band."""

    def forecast(self, values, horizon=24):
        last = float(values[-1])
        band = max(0.5, 0.02 * abs(last))
        f = [last] * horizon
        return ForecastResult("fake", horizon, f, [last - band] * horizon, f, [last + band] * horizon, f, 0.0, last, last + band)


@pytest.fixture()
def repo(tmp_path: Path):
    r = ClickHouseRepo(_temp_settings(tmp_path))
    yield r
    r.close()


def test_precheck_refuses_writes() -> None:
    assert precheck("SELECT 1;").startswith("SELECT")
    for bad in ("DROP TABLE x", "INSERT INTO x VALUES (1)", "SELECT 1; DROP TABLE x", "ALTER TABLE x DELETE WHERE 1"):
        with pytest.raises(ReadOnlyViolation):
            precheck(bad)


def test_engine_refuses_agent_writes_even_without_precheck(repo, tmp_path) -> None:
    repo.ensure_schema()
    sql = AgentSQL(repo=repo, settings=_temp_settings(tmp_path))
    with pytest.raises(ReadOnlyViolation, match="ClickHouse refused"):
        sql.query_df("DROP TABLE prescriptions", skip_precheck=True)
    with pytest.raises(ReadOnlyViolation):
        sql.query_df("SELECT 1 SETTINGS readonly=0")
    assert not repo.query_df("EXISTS TABLE prescriptions").empty


def test_cloud_mode_refuses_without_agent_user(tmp_path) -> None:
    s = replace(_temp_settings(tmp_path), clickhouse_mode="cloud")
    with pytest.raises(RuntimeError, match="AGENT_CLICKHOUSE_USER"):
        AgentSQL(settings=s).query_df("SELECT 1")


def test_critic_checks() -> None:
    ok, _ = check_range({"setpoint": {"kind": "gate_opening_pct", "current": 70, "value": 80}}, None)
    assert ok
    ok, why = check_range({"setpoint": {"kind": "gate_opening_pct", "current": 40, "value": 80}}, None)
    assert not ok and "ramp" in why
    spec = {"setpoint": "gate_opening_pct"}
    assert not check_range({"setpoint": {"kind": "outflow_m3s", "current": 100, "value": 200}}, spec)[0]
    assert not check_range({"setpoint": {"kind": "gate_opening_pct", "value": 100}}, spec)[0]
    assert not check_range({}, spec)[0]
    assert check_runbook({"action_type": "open_spillway_gate", "runbook_id": "RB-03"})[0] == 1.0
    assert check_runbook({"action_type": "open_spillway_gate", "runbook_id": "RB-01"})[0] == 0.5
    assert check_runbook({"action_type": "blow_up_dam", "runbook_id": "RB-01"})[0] == 0.0
    assert check_evidence({"rationale": "gate at 65.2% vs q90 37.1"}, [65.2, 37.1])[0] == 1.0
    assert check_evidence({"rationale": "gate at 99"}, [65.2])[0] == 0.0


def test_dam_incident_end_to_end(repo, tmp_path) -> None:
    # Force the offline drafter: the assertions below expect its fixed output,
    # so the test must not call Mistral even when MISTRAL_API_KEY is set.
    settings = replace(_temp_settings(tmp_path), mistral_api_key="")
    seed_dam(repo, hours=200)
    inject_incident(repo, hours=8)
    pipe = DamIncidentPipeline(repo=repo, forecaster=FlatForecaster(), settings=settings, critic=Critic(settings, use_llm=False))
    res = pipe.run(adversarial=True)

    assert res["drafter_source"] == "offline_fallback"
    assert set(res["anomalies"]) >= {"dam-level-m", "dam-gate1-opening-pct"}
    by_action = {r["action_type"]: r for r in res["prescriptions"]}
    assert by_action["open_spillway_gate"]["status"] == "blocked_by_critic"
    assert by_action["switch_to_redundant_sensor"]["critic_verdict"] == "pass"
    assert by_action["switch_gate_to_local_manual"]["status"] == "pending_approval"

    agent = ForecastPrescribeAgent(repo=repo, settings=settings)
    with pytest.raises(PermissionError, match="blocked"):
        agent.decide(prescription_id=by_action["open_spillway_gate"]["id"], approve=True)
    done = agent.decide(prescription_id=by_action["switch_to_redundant_sensor"]["id"], approve=True, reviewer="joe")
    assert done["status"] == "approved_simulated"
    assert done["critic_verdict"] == "pass"
    blocked = repo.get_prescription(by_action["open_spillway_gate"]["id"])
    assert '"value": 95.0' in blocked["setpoint"]
    assert repo.get_prescription(by_action["switch_to_redundant_sensor"]["id"])["rollback"]
