"""Read-only SQL access for agents.

Agents never get the read/write client. Two layers:
1. Engine-enforced: cloud mode connects as a dedicated read-only user (see sql/agent_ro.sql);
   chDB mode (no users) forces `SETTINGS readonly=1` on every query, so ClickHouse itself refuses writes.
2. A cheap pre-check (single statement, read verbs only) that gives the agent a clear error.
   This pre-check is NOT the security boundary; layer 1 is.
"""

from __future__ import annotations

import re
from typing import Any

import clickhouse_connect
import pandas as pd

from ahead_of_time_starter.config import Settings, get_settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.observability import observe, record_span

_READ_VERBS = ("SELECT", "WITH", "DESCRIBE", "DESC", "SHOW", "EXPLAIN", "EXISTS")


class ReadOnlyViolation(PermissionError):
    """Raised when an agent query is refused (by the pre-check or by ClickHouse)."""


def precheck(sql: str) -> str:
    stripped = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S).strip().rstrip(";").strip()
    if not stripped:
        raise ReadOnlyViolation("empty query")
    if ";" in stripped:
        raise ReadOnlyViolation("multiple statements are not allowed for agents")
    verb = stripped.split(None, 1)[0].upper()
    if verb not in _READ_VERBS:
        raise ReadOnlyViolation(f"agents are read-only: {verb} refused")
    return stripped


class AgentSQL:
    """The only database handle given to agents."""

    def __init__(self, repo: ClickHouseRepo | None = None, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.repo = repo or ClickHouseRepo(self.settings)
        self._cloud: Any = None

    @property
    def identity(self) -> str:
        if self.settings.clickhouse_mode == "cloud":
            return self.settings.agent_clickhouse_user or "<AGENT_CLICKHOUSE_USER unset>"
        return "chdb+readonly=1"

    def _cloud_client(self) -> Any:
        if self._cloud is None:
            if not self.settings.agent_clickhouse_user:
                raise RuntimeError(
                    "AGENT_CLICKHOUSE_USER is not set: refusing to give agents the read/write user"
                )
            self._cloud = clickhouse_connect.get_client(
                host=self.settings.clickhouse_host,
                port=self.settings.clickhouse_port,
                username=self.settings.agent_clickhouse_user,
                password=self.settings.agent_clickhouse_password,
                database=self.settings.clickhouse_database,
                secure=self.settings.clickhouse_secure,
            )
        return self._cloud

    def query_df(self, sql: str, *, settings: dict[str, Any] | None = None, skip_precheck: bool = False) -> pd.DataFrame:
        """Run a read query as the agent identity. `skip_precheck` exists only to demo engine enforcement."""
        body = sql.strip().rstrip(";") if skip_precheck else precheck(sql)
        try:
            if self.settings.clickhouse_mode == "cloud":
                return self._cloud_client().query_df(body, settings=settings or {})
            if re.search(r"\bSETTINGS\b", body, flags=re.I):
                raise ReadOnlyViolation("agents cannot pass SETTINGS in chDB mode")
            extra = "".join(f", {k}={_lit(v)}" for k, v in (settings or {}).items())
            return self.repo.query_df(f"{body} SETTINGS readonly=1{extra}")
        except ReadOnlyViolation:
            raise
        except Exception as exc:  # ClickHouse refusal (code 164 READONLY / 497 ACCESS_DENIED)
            msg = str(exc)
            if "READONLY" in msg or "readonly" in msg or "ACCESS_DENIED" in msg or "Not enough privileges" in msg:
                raise ReadOnlyViolation(f"ClickHouse refused: {msg.splitlines()[0][:200]}") from exc
            raise

    @observe(name="agent_sql_tool", as_type="tool")
    def run(self, sql: str, purpose: str = "") -> list[dict[str, Any]]:
        df = self.query_df(sql)
        rows = df.to_dict(orient="records") if not df.empty else []
        record_span(output_data={"rows": len(rows), "identity": self.identity, "purpose": purpose})
        return rows

    def close(self) -> None:
        if self._cloud is not None:
            self._cloud.close()
            self._cloud = None


def _lit(v: Any) -> str:
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"
