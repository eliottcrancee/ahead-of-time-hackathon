"""Hybrid mode: HAI window read from the cloud as agent_ro, written to local chDB only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from ahead_of_time_starter import incident
from ahead_of_time_starter.db import ClickHouseRepo

from test_pipeline import _temp_settings


class FakeClient:
    def __init__(self, df: pd.DataFrame, seen: dict) -> None:
        self.df, self.seen = df, seen

    def query_df(self, sql: str) -> pd.DataFrame:
        self.seen["sql"] = sql
        return self.df

    def close(self) -> None:
        self.seen["closed"] = True


def test_import_hai_reads_as_agent_and_writes_locally(tmp_path: Path, monkeypatch) -> None:
    import clickhouse_connect

    t = pd.date_range("2022-08-12 22:01:00", periods=20, freq="10s")
    df = pd.DataFrame(
        {"t": t, "dam-level-m": 340.0, "dam-gate1-opening-pct": 27.0, "dam-outflow-m3s": 240.0, "attack": [0] * 12 + [1] * 8}
    )
    seen: dict = {}

    def fake_get_client(**kw):
        seen["user"] = kw["username"]
        return FakeClient(df, seen)

    monkeypatch.setattr(clickhouse_connect, "get_client", fake_get_client)
    settings = replace(_temp_settings(tmp_path), clickhouse_host="h", agent_clickhouse_user="agent_ro")
    repo = ClickHouseRepo(settings)
    try:
        out = incident.import_hai(repo, settings, points=20)
        assert seen["user"] == "agent_ro" and seen["closed"]
        assert "default.hai_23_05" in seen["sql"] and "split = 'test1'" in seen["sql"]
        assert out["inserted"] == 60 and out["last_window_attack_buckets"] == 8
        n = repo.query_df("SELECT count() AS n FROM metrics_ts").iloc[0]["n"]
        assert int(n) == 60
        assert int(repo.query_df("SELECT count() AS n FROM runbook").iloc[0]["n"]) > 0
    finally:
        repo.close()


def test_import_hai_refuses_cloud_mode(tmp_path: Path) -> None:
    settings = replace(_temp_settings(tmp_path), clickhouse_mode="cloud", clickhouse_host="h", agent_clickhouse_user="a")
    repo = ClickHouseRepo(settings)
    with pytest.raises(RuntimeError, match="locally only"):
        incident.import_hai(repo, settings)
