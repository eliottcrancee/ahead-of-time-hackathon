"""Unified ClickHouse data layer supporting embedded chDB and ClickHouse Cloud."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import chdb
import clickhouse_connect
import pandas as pd

from ahead_of_time_starter.config import Settings, get_settings


class ClickHouseRepo:
    """Abstraction over local chDB (file-backed) and ClickHouse Cloud."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._chdb_conn: Any = None
        self._cloud_client: Any = None

    @property
    def mode(self) -> str:
        return self.settings.clickhouse_mode

    def _get_chdb(self) -> Any:
        if self._chdb_conn is None:
            path = Path(self.settings.chdb_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._chdb_conn = chdb.connect(str(path))
        return self._chdb_conn

    def _get_cloud(self) -> Any:
        if self._cloud_client is None:
            self._cloud_client = clickhouse_connect.get_client(
                host=self.settings.clickhouse_host,
                port=self.settings.clickhouse_port,
                username=self.settings.clickhouse_user,
                password=self.settings.clickhouse_password,
                database=self.settings.clickhouse_database,
                secure=self.settings.clickhouse_secure,
            )
        return self._cloud_client

    def execute(self, sql: str) -> None:
        if self.mode == "cloud":
            self._get_cloud().command(sql)
            return
        cur = self._get_chdb().cursor()
        try:
            cur.execute(sql)
        finally:
            cur.close()

    def query_df(self, sql: str) -> pd.DataFrame:
        if self.mode == "cloud":
            return self._get_cloud().query_df(sql)
        df = self._get_chdb().query(sql, "DataFrame")
        if df is None:
            return pd.DataFrame()
        return df

    def close(self) -> None:
        if self._chdb_conn is not None:
            self._chdb_conn.close()
            self._chdb_conn = None
        if self._cloud_client is not None:
            self._cloud_client.close()
            self._cloud_client = None

    def ensure_schema(self) -> None:
        """Create time-series and HITL prescription tables idempotently."""
        self.execute(
            """
            CREATE TABLE IF NOT EXISTS metrics_ts (
                series_id String,
                ts DateTime,
                value Float64,
                covariate_load Float64,
                is_weekend UInt8,
                unit String
            ) ENGINE = MergeTree()
            ORDER BY (series_id, ts)
            """
        )
        self.execute(
            """
            CREATE TABLE IF NOT EXISTS prescriptions (
                id String,
                version UInt64,
                created_at DateTime,
                series_id String,
                action_type String,
                target String,
                rationale String,
                expected_impact String,
                risk_level String,
                status String,
                decided_by String,
                decided_at Nullable(DateTime),
                decision_note String
            ) ENGINE = ReplacingMergeTree(version)
            ORDER BY id
            """
        )
        # Demo move 4: link each prescription to its Langfuse trace + critic verdict.
        for col, typ in _EXTRA_RX_COLUMNS.items():
            self.execute(f"ALTER TABLE prescriptions ADD COLUMN IF NOT EXISTS {col} {typ}")
        self.execute(
            """
            CREATE TABLE IF NOT EXISTS runbook (
                runbook_id String,
                incident String,
                title String,
                action_type String,
                irreversible UInt8,
                max_risk String,
                setpoint_kind String
            ) ENGINE = MergeTree()
            ORDER BY (runbook_id, action_type)
            """
        )

    def insert_metrics_df(self, df: pd.DataFrame) -> int:
        if df.empty:
            return 0
        self.ensure_schema()
        if self.mode == "cloud":
            self._get_cloud().insert_df("metrics_ts", df)
            return len(df)

        values_sql = ", ".join(
            f"({_sql_str(row['series_id'])}, parseDateTimeBestEffort({_sql_str(str(row['ts']))}), "
            f"{float(row['value'])}, {float(row['covariate_load'])}, {int(row['is_weekend'])}, "
            f"{_sql_str(row['unit'])})"
            for _, row in df.iterrows()
        )
        self.execute(
            "INSERT INTO metrics_ts (series_id, ts, value, covariate_load, is_weekend, unit) VALUES "
            + values_sql
        )
        return len(df)

    def seed_demo_data(self, hours: int = 336, force: bool = False) -> dict[str, int]:
        """Populate 3 realistic hourly series (14 days default) for instant demo/backtest."""
        self.ensure_schema()
        existing = self.query_df("SELECT count() AS n FROM metrics_ts")
        if not force and not existing.empty and int(existing.iloc[0]["n"]) > 0:
            return {"inserted": 0, "existing": int(existing.iloc[0]["n"])}

        if force:
            self.execute("TRUNCATE TABLE IF EXISTS metrics_ts")

        start = datetime(2026, 11, 21, 0, 0, 0, tzinfo=timezone.utc)
        rows: list[dict[str, Any]] = []

        configs = [
            ("dc-paris-gpu-temp", 61.0, 7.5, 0.03, "C"),
            ("grid-eu-demand-mw", 420.0, 65.0, 0.15, "MW"),
            ("api-checkout-p95-ms", 145.0, 38.0, 0.08, "ms"),
        ]

        for series_id, base, amp, trend, unit in configs:
            for h in range(hours):
                ts = start + timedelta(hours=h)
                hour_of_day = ts.hour
                is_weekend = 1 if ts.weekday() >= 5 else 0
                daily_wave = math.sin((hour_of_day - 6) * math.pi / 12.0)
                load = max(0.1, 0.55 + 0.35 * daily_wave - 0.15 * is_weekend)
                # Inject an accelerating ramp in the last 18 hours so agents have real urgency
                ramp = (max(0, h - (hours - 18)) * 0.9) if series_id != "grid-eu-demand-mw" else (max(0, h - (hours - 18)) * 4.5)
                noise = 0.8 * math.sin(h * 1.7) + 0.4 * math.cos(h * 2.9)
                val = base + amp * daily_wave + trend * h + ramp + noise - (amp * 0.2 * is_weekend)
                rows.append(
                    {
                        "series_id": series_id,
                        "ts": ts.strftime("%Y-%m-%d %H:%M:%S"),
                        "value": round(val, 3),
                        "covariate_load": round(load, 4),
                        "is_weekend": is_weekend,
                        "unit": unit,
                    }
                )

        df = pd.DataFrame(rows)
        inserted = self.insert_metrics_df(df)
        return {"inserted": inserted, "existing": inserted}

    def list_series(self) -> list[dict[str, Any]]:
        self.ensure_schema()
        df = self.query_df(
            """
            SELECT
                series_id,
                any(unit) AS unit,
                count() AS points,
                min(ts) AS start_ts,
                max(ts) AS end_ts,
                round(avg(value), 2) AS avg_value,
                round(argMax(value, ts), 2) AS latest_value
            FROM metrics_ts
            GROUP BY series_id
            ORDER BY series_id
            """
        )
        return df.to_dict(orient="records") if not df.empty else []

    def get_series(self, series_id: str, limit: int = 2048) -> pd.DataFrame:
        self.ensure_schema()
        safe_id = _sql_str(series_id)
        return self.query_df(
            f"""
            SELECT ts, value, covariate_load, is_weekend, unit
            FROM (
                SELECT ts, value, covariate_load, is_weekend, unit
                FROM metrics_ts
                WHERE series_id = {safe_id}
                ORDER BY ts DESC
                LIMIT {int(limit)}
            )
            ORDER BY ts ASC
            """
        )

    def save_prescription(self, record: dict[str, Any]) -> None:
        self.ensure_schema()
        version = int(datetime.now(timezone.utc).timestamp() * 1_000_000)
        decided_at_sql = (
            f"parseDateTimeBestEffort({_sql_str(record['decided_at'])})"
            if record.get("decided_at")
            else "NULL"
        )
        self.execute(
            f"""
            INSERT INTO prescriptions (
                id, version, created_at, series_id, action_type, target,
                rationale, expected_impact, risk_level, status,
                decided_by, decided_at, decision_note,
                langfuse_trace_id, critic_observation_id, critic_verdict, critic_report,
                setpoint, rollback
            ) VALUES (
                {_sql_str(record['id'])},
                {version},
                parseDateTimeBestEffort({_sql_str(record['created_at'])}),
                {_sql_str(record['series_id'])},
                {_sql_str(record['action_type'])},
                {_sql_str(record['target'])},
                {_sql_str(record['rationale'])},
                {_sql_str(record['expected_impact'])},
                {_sql_str(record['risk_level'])},
                {_sql_str(record['status'])},
                {_sql_str(record.get('decided_by', ''))},
                {decided_at_sql},
                {_sql_str(record.get('decision_note', ''))},
                {_sql_str(record.get('langfuse_trace_id', ''))},
                {_sql_str(record.get('critic_observation_id', ''))},
                {_sql_str(record.get('critic_verdict', ''))},
                {_sql_str(record.get('critic_report', ''))},
                {_sql_str(record.get('setpoint', '') or '')},
                {_sql_str(record.get('rollback', '') or '')}
            )
            """
        )

    def get_prescription(self, prescription_id: str) -> dict[str, Any] | None:
        self.ensure_schema()
        df = self.query_df(
            f"""
            SELECT id, created_at, series_id, action_type, target, rationale,
                   expected_impact, risk_level, status, decided_by, decided_at, decision_note,
                   langfuse_trace_id, critic_observation_id, critic_verdict, critic_report,
                   setpoint, rollback
            FROM prescriptions FINAL
            WHERE id = {_sql_str(prescription_id)}
            LIMIT 1
            """
        )
        if df.empty:
            return None
        row = df.iloc[0].to_dict()
        for k in ("created_at", "decided_at"):
            if row.get(k) is not None and not pd.isna(row[k]):
                row[k] = str(row[k])
            else:
                row[k] = None
        return row

    def list_prescriptions(self, status: str | None = None) -> list[dict[str, Any]]:
        self.ensure_schema()
        where = f"WHERE status = {_sql_str(status)}" if status else ""
        df = self.query_df(
            f"""
            SELECT id, created_at, series_id, action_type, target, rationale,
                   expected_impact, risk_level, status, decided_by, decided_at, decision_note,
                   langfuse_trace_id, critic_observation_id, critic_verdict, critic_report,
                   setpoint, rollback
            FROM prescriptions FINAL
            {where}
            ORDER BY created_at DESC
            LIMIT 100
            """
        )
        if df.empty:
            return []
        records = df.to_dict(orient="records")
        for rec in records:
            for k in ("created_at", "decided_at"):
                if rec.get(k) is not None and not pd.isna(rec[k]):
                    rec[k] = str(rec[k])
                else:
                    rec[k] = None
        return records


    def seed_runbook(self) -> int:
        from ahead_of_time_starter.runbook import runbook_rows

        self.ensure_schema()
        self.execute("TRUNCATE TABLE IF EXISTS runbook")
        rows = runbook_rows()
        values = ", ".join(
            "(" + ", ".join(_sql_str(r[k]) if isinstance(r[k], str) else str(r[k]) for k in
                            ("runbook_id", "incident", "title", "action_type", "irreversible", "max_risk", "setpoint_kind")) + ")"
            for r in rows
        )
        self.execute(
            "INSERT INTO runbook (runbook_id, incident, title, action_type, irreversible, max_risk, setpoint_kind) VALUES "
            + values
        )
        return len(rows)


_EXTRA_RX_COLUMNS = {
    "langfuse_trace_id": "String DEFAULT ''",
    "critic_observation_id": "String DEFAULT ''",
    "critic_verdict": "String DEFAULT ''",
    "critic_report": "String DEFAULT ''",
    "setpoint": "String DEFAULT ''",
    "rollback": "String DEFAULT ''",
}


def _sql_str(val: str) -> str:
    escaped = str(val).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"
