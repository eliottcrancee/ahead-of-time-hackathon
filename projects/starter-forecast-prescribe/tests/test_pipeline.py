"""Smoke and integration tests for the Forecast-then-Prescribe starter stack."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from ahead_of_time_starter.agent import ForecastPrescribeAgent, _extract_text_content
from ahead_of_time_starter.api import app
from ahead_of_time_starter.config import Settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService


def _temp_settings(tmp_path: Path) -> Settings:
    return Settings(
        mistral_api_key=os.getenv("MISTRAL_API_KEY", ""),
        mistral_model="mistral-large-4",
        timestral_model="mistralai/Timestral-28M",
        timestral_device="cpu",
        clickhouse_mode="chdb",
        chdb_path=tmp_path / "chdb",
        clickhouse_host="",
        clickhouse_port=8443,
        clickhouse_user="default",
        clickhouse_password="",
        clickhouse_database="default",
        clickhouse_secure=True,
        langfuse_public_key="",
        langfuse_secret_key="",
        langfuse_base_url="https://cloud.langfuse.com",
    )


def test_clickhouse_seed_and_hitl_queue(tmp_path: Path) -> None:
    repo = ClickHouseRepo(_temp_settings(tmp_path))
    try:
        seeded = repo.seed_demo_data(hours=160, force=True)
        assert seeded["inserted"] == 480
        series = repo.list_series()
        assert len(series) == 3

        rec = {
            "id": "rx-test001",
            "created_at": "2026-12-04 22:00:00",
            "series_id": "dc-paris-gpu-temp",
            "action_type": "pre_cool_rack",
            "target": "rack-paris-04",
            "rationale": "q90 exceeds 78C in next 12h",
            "expected_impact": "Avoid thermal throttling",
            "risk_level": "medium",
            "status": "pending_approval",
            "decided_by": "",
            "decided_at": None,
            "decision_note": "",
        }
        repo.save_prescription(rec)
        agent = ForecastPrescribeAgent(repo=repo, settings=_temp_settings(tmp_path))
        decided = agent.decide(prescription_id="rx-test001", approve=True, reviewer="eliott")
        assert decided["status"] == "executed"
        assert decided["decided_by"] == "eliott"
    finally:
        repo.close()


def test_timestral_forecast_and_backtest(tmp_path: Path) -> None:
    repo = ClickHouseRepo(_temp_settings(tmp_path))
    try:
        repo.seed_demo_data(hours=160, force=True)
        df = repo.get_series("dc-paris-gpu-temp")
        svc = TimestralService(model_id="mistralai/Timestral-28M", device="cpu")
        fc = svc.forecast(df["value"].tolist(), horizon=12)
        assert len(fc.q10) == 12
        assert len(fc.q50) == 12
        assert len(fc.q90) == 12
        assert all(a <= b <= c for a, b, c in zip(fc.q10, fc.q50, fc.q90))

        bt = svc.backtest(df["value"].tolist(), horizon=12, n_windows=2)
        assert bt["n_windows"] == 2
        assert bt["mae"] >= 0
        assert 0.0 <= bt["coverage_80_pct"] <= 100.0

        nominal_anom = svc.score_anomaly(df["value"].tolist(), eval_tail=3)
        assert nominal_anom["regime"] in {"nominal", "warning"}

        repo.inject_incident("dc-paris-gpu-temp", steps=3, sigma_mult=5.0)
        df_inc = repo.get_series("dc-paris-gpu-temp")
        inc_anom = svc.score_anomaly(df_inc["value"].tolist(), eval_tail=3)
        assert inc_anom["regime"] == "out_of_distribution"
        assert inc_anom["outside_q95_steps"] >= 2
    finally:
        repo.close()


def test_extract_text_content_handles_thinking_chunks() -> None:
    class DummyThink:
        type = "thinking"
        thinking = "internal reasoning"

    class DummyText:
        type = "text"
        text = '{"situation_summary": "ok", "prescriptions": []}'

    assert _extract_text_content([DummyThink(), DummyText()]) == '{"situation_summary": "ok", "prescriptions": []}'
    assert _extract_text_content("plain json") == "plain json"


def test_fastapi_health_and_dashboard() -> None:
    client = TestClient(app)
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    dash = client.get("/")
    assert dash.status_code == 200
    assert "POC Simple" in dash.text

    cockpit = client.get("/cockpit")
    assert cockpit.status_code == 200
    assert "POC Multi-Agent" in cockpit.text

    poc_ch = client.post("/api/poc/clickhouse")
    assert poc_ch.status_code == 200
    assert len(poc_ch.json()["rows"]) == 3

    poc_ts = client.post("/api/poc/timestral")
    assert poc_ts.status_code == 200
    assert "with_known_covariates" in poc_ts.json()
    assert len(poc_ts.json()["with_known_covariates"]["q50"]) == 6

    poc_lf = client.get("/api/poc/langfuse")
    assert poc_lf.status_code == 200
    assert "what_it_captures" in poc_lf.json()

    forecasts = client.get("/api/forecasts")
    assert forecasts.status_code == 200
