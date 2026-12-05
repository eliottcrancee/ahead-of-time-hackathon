"""Operator screen: situation JSON built from measured data, honest confidence, escalate keeps status."""

from __future__ import annotations

from pathlib import Path

from ahead_of_time_starter.critic import Critic
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.incident import DamIncidentPipeline, inject_incident, seed_dam
from ahead_of_time_starter.operator_view import _model_confidence, build_situation, reset_cache

from test_move4_readonly_critic import FlatForecaster
from test_pipeline import _temp_settings


def test_situation_from_dam_incident(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("BACKTEST_COVERAGE_PCT", raising=False)
    settings = _temp_settings(tmp_path)
    repo = ClickHouseRepo(settings)
    reset_cache()
    assert build_situation(repo, FlatForecaster(), settings)["empty"] is True

    seed_dam(repo)
    inject_incident(repo)
    critic = Critic(settings, use_llm=False)
    settings_offline = settings.__class__(**{**settings.__dict__, "mistral_api_key": ""})
    DamIncidentPipeline(repo=repo, forecaster=FlatForecaster(), settings=settings_offline, critic=critic).run(adversarial=True)

    s = build_situation(repo, FlatForecaster(), settings)
    by = {x["tag"]: x for x in s["sensors"]}
    assert by["LT-01"]["flatline"] and by["LT-01"]["state"] == "anomalie"
    assert by["ZT-G1"]["state"] == "anomalie"
    assert s["status"] == "attaque probable"
    titles = {h["title"]: h["status"] for h in s["hypotheses"]}
    assert titles["Capteur de niveau LT-01 figé ou falsifié"] == "validée"
    assert titles["Crue naturelle (apport amont)"] == "non concluante"  # level sensor untrusted

    blocked = [p for p in s["proposals"] if p["status"] == "blocked_by_critic"]
    assert blocked and all(p["confidence"]["global"] == "Basse" for p in blocked)
    for p in s["proposals"]:
        assert p["confidence"]["global"] in {"Haute", "Moyenne", "Basse"}
        assert set(p["confidence"]["parts"]) == {"signal", "modele", "critique"}
    assert any("LT-01" in p["sensors"] for p in s["proposals"])
    repo.close()


def test_model_confidence_is_from_backtest_not_llm() -> None:
    assert _model_confidence({"coverage_pct": 78.0, "source": "x"})["level"] == "Haute"
    assert _model_confidence({"coverage_pct": 70.8, "source": "x"})["level"] == "Moyenne"
    assert _model_confidence({"coverage_pct": 40.0, "source": "x"})["level"] == "Basse"
    assert _model_confidence({"coverage_pct": None})["level"] == "Basse"
