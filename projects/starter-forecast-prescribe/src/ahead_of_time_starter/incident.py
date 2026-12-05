"""Demo move 4: dam incident response with read-only agents, a critic and human approval.

One Langfuse trace per run, nested so the agent-graph view shows the hand-offs:

  dam_incident_orchestrator (agent)
    ├─ data_agent (agent)      -> agent_sql_tool (tool, read-only identity)
    ├─ forecast_agent (agent)  -> Timestral q10/q50/q90 vs observed
    ├─ drafter (generation)    -> Mistral Large 4 (offline fallback if no key)
    └─ critic_review (evaluator) x N -> Langfuse scores
  then the app (not an agent) writes the gated prescriptions with the read/write user.
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from ahead_of_time_starter.config import Settings, get_settings
from ahead_of_time_starter.critic import Critic
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService
from ahead_of_time_starter.observability import current_ids, observe, record_generation, record_span
from ahead_of_time_starter.readonly import AgentSQL
from ahead_of_time_starter.runbook import BOUNDS, RUNBOOK

DAM_SERIES = {
    "dam-level-m": "m",
    "dam-gate1-opening-pct": "%",
    "dam-outflow-m3s": "m3/s",
}
SETPOINT_SERIES = {
    "gate_opening_pct": "dam-gate1-opening-pct",
    "outflow_m3s": "dam-outflow-m3s",
    "reservoir_level_m": "dam-level-m",
}
WINDOW = 8  # hours inspected for the incident


# ---------------------------------------------------------------- data (written by the app, never by agents)

def _dam_point(h: int, start: datetime) -> dict[str, float]:
    ts = start + timedelta(hours=h)
    daily = math.sin((ts.hour - 7) * math.pi / 12.0)
    gate = 30.0 + 4.0 * daily + 0.6 * math.sin(h * 1.3)
    outflow = 12.0 * gate + 3.0 * math.cos(h * 0.7)
    level = 1058.0 + 0.15 * math.sin(h * 2 * math.pi / 168) - 0.05 * daily + 0.01 * math.sin(h * 2.1)
    return {"dam-level-m": level, "dam-gate1-opening-pct": gate, "dam-outflow-m3s": outflow}


def _rows(points: list[tuple[datetime, dict[str, float]]]) -> pd.DataFrame:
    recs = []
    for ts, vals in points:
        for sid, v in vals.items():
            recs.append(
                {
                    "series_id": sid,
                    "ts": ts.replace(tzinfo=None),
                    "value": round(v, 3),
                    "covariate_load": 0.0,
                    "is_weekend": int(ts.weekday() >= 5),
                    "unit": DAM_SERIES[sid],
                }
            )
    return pd.DataFrame(recs)


def seed_dam(repo: ClickHouseRepo, hours: int = 336) -> int:
    """Normal operations history for the 3 dam series (replaces previous dam rows)."""
    repo.ensure_schema()
    ids = ", ".join(f"'{s}'" for s in DAM_SERIES)
    repo.execute(f"DELETE FROM metrics_ts WHERE series_id IN ({ids})")
    start = datetime(2026, 11, 21, tzinfo=timezone.utc)
    pts = [(start + timedelta(hours=h), _dam_point(h, start)) for h in range(hours)]
    repo.seed_runbook()
    return repo.insert_metrics_df(_rows(pts))


def inject_incident(repo: ClickHouseRepo, hours: int = WINDOW) -> dict[str, Any]:
    """Append `hours` of attack data: level sensor frozen (spoofed) + gate opening without command."""
    last = repo.query_df("SELECT max(ts) AS ts, count() AS n FROM metrics_ts WHERE series_id = 'dam-level-m'")
    if last.empty or int(last.iloc[0]["n"]) == 0:
        raise ValueError("Seed the dam first (seed_dam)")
    t0 = pd.Timestamp(last.iloc[0]["ts"]).to_pydatetime().replace(tzinfo=timezone.utc)
    start = datetime(2026, 11, 21, tzinfo=timezone.utc)
    frozen = repo.query_df(
        "SELECT argMax(value, ts) AS v FROM metrics_ts WHERE series_id = 'dam-level-m'"
    ).iloc[0]["v"]
    h0 = int((t0 - start).total_seconds() // 3600)
    pts = []
    for i in range(1, hours + 1):
        ts = t0 + timedelta(hours=i)
        normal = _dam_point(h0 + i, start)
        gate = normal["dam-gate1-opening-pct"] + 5.0 * i  # creeping, uncommanded opening
        pts.append(
            (
                ts,
                {
                    "dam-level-m": float(frozen),  # spoofed: exactly constant
                    "dam-gate1-opening-pct": gate,
                    "dam-outflow-m3s": 12.0 * gate + 3.0 * math.cos((h0 + i) * 0.7),
                },
            )
        )
    n = repo.insert_metrics_df(_rows(pts))
    return {"inserted": n, "from": str(t0 + timedelta(hours=1)), "hours": hours}


# ---------------------------------------------------------------- agents

DRAFTER_PROMPT = """You are the drafter agent of a hydro dam operations team under suspected cyberattack.
You receive the data agent's findings, the forecast agent's anomaly report, the runbook and the bounds.
Propose 1 to 3 prescriptions. Rules:
- Only use action_type values from the runbook, and give the runbook_id.
- If the action changes a setpoint, give setpoint {kind, current, value, unit} using bounds kinds.
- Rationale must cite numbers that appear in the findings.
- Always give a rollback.
- NEVER claim an action was executed: a human approves everything.
Respond ONLY with JSON: {"situation_summary": "...", "prescriptions": [{"action_type","target","runbook_id",
"rationale","expected_impact","risk_level":"low|medium|high","setpoint":null|{...},"rollback"}]}"""


class DamIncidentPipeline:
    def __init__(
        self,
        repo: ClickHouseRepo | None = None,
        forecaster: TimestralService | None = None,
        settings: Settings | None = None,
        critic: Critic | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.repo = repo or ClickHouseRepo(self.settings)  # read/write: used by the app only
        self.sql = AgentSQL(repo=self.repo, settings=self.settings)  # read-only: the only handle agents get
        self.forecaster = forecaster or TimestralService()
        self.critic = critic or Critic(self.settings)

    @observe(name="data_agent", as_type="agent")
    def data_agent(self) -> dict[str, Any]:
        out: dict[str, Any] = {"series": {}, "identity": self.sql.identity}
        for sid, unit in DAM_SERIES.items():
            rows = self.sql.run(
                f"SELECT ts, value FROM metrics_ts WHERE series_id = '{sid}' ORDER BY ts DESC LIMIT 336",
                purpose=f"history {sid}",
            )
            values = [float(r["value"]) for r in reversed(rows)]
            recent = values[-WINDOW:]
            spread = max(recent) - min(recent) if recent else 0.0
            out["series"][sid] = {
                "unit": unit,
                "values": values,
                "latest": round(values[-1], 3),
                "recent": [round(v, 3) for v in recent],
                "recent_spread": round(spread, 4),
                "flatline": len(recent) >= 4 and spread == 0.0,
            }
        out["runbook"] = self.sql.run("SELECT * FROM runbook ORDER BY runbook_id, action_type", purpose="runbook")
        record_span(output_data={k: {kk: vv for kk, vv in v.items() if kk != "values"} for k, v in out["series"].items()})
        return out

    @observe(name="forecast_agent", as_type="agent")
    def forecast_agent(self, data: dict[str, Any]) -> dict[str, Any]:
        """Forecast the incident window from the history *before* it, compare with what was observed."""
        report: dict[str, Any] = {}
        for sid, s in data["series"].items():
            history, observed = s["values"][:-WINDOW], s["values"][-WINDOW:]
            fc = self.forecaster.forecast(history, horizon=WINDOW).to_dict()
            outside = sum(1 for o, lo, hi in zip(observed, fc["q10"], fc["q90"]) if o < lo or o > hi)
            report[sid] = {
                "q10_last": round(fc["q10"][-1], 3),
                "q50_last": round(fc["q50"][-1], 3),
                "q90_last": round(fc["q90"][-1], 3),
                "observed_last": round(observed[-1], 3),
                "points_outside_q10_q90": outside,
                "anomalous": outside >= WINDOW // 2 or s["flatline"],
                "flatline": s["flatline"],
            }
        record_span(output_data=report)
        return report

    @observe(name="drafter", as_type="generation")
    def drafter(self, data: dict[str, Any], fc: dict[str, Any]) -> dict[str, Any]:
        findings = {
            "series": {k: {kk: vv for kk, vv in v.items() if kk != "values"} for k, v in data["series"].items()},
            "forecast": fc,
        }
        if self.settings.mistral_api_key:
            try:
                return self._draft_with_mistral(findings)
            except Exception as exc:  # live demo must not die on an API hiccup
                record_span(metadata={"drafter_fallback_reason": str(exc)[:200]})
        return self._draft_offline(findings)

    def _draft_with_mistral(self, findings: dict[str, Any]) -> dict[str, Any]:
        from mistralai.client import Mistral

        from ahead_of_time_starter.agent import _extract_text_content

        client = Mistral(api_key=self.settings.mistral_api_key)
        resp = client.chat.complete(
            model=self.settings.mistral_model,
            messages=[
                {"role": "system", "content": DRAFTER_PROMPT},
                {"role": "user", "content": json.dumps({"findings": findings, "runbook": RUNBOOK, "bounds": BOUNDS})},
            ],
            response_format={"type": "json_object"},
            temperature=0.2,
        )
        out = json.loads(_extract_text_content(resp.choices[0].message.content))
        usage = getattr(resp, "usage", None)
        record_generation(
            model=self.settings.mistral_model,
            input_data={"findings": findings},
            output_data=out,
            usage_details={
                "input": int(getattr(usage, "prompt_tokens", 0) or 0),
                "output": int(getattr(usage, "completion_tokens", 0) or 0),
            }
            if usage
            else None,
            metadata={"source": "mistral"},
        )
        out["source"] = "mistral"
        return out

    def _draft_offline(self, findings: dict[str, Any]) -> dict[str, Any]:
        s, f = findings["series"], findings["forecast"]
        gate_now = s["dam-gate1-opening-pct"]["latest"]
        level = s["dam-level-m"]["latest"]
        out = {
            "source": "offline_fallback",
            "situation_summary": (
                f"Level sensor flat at {level} m for {WINDOW}h; gate 1 at {gate_now}% vs forecast q90 "
                f"{f['dam-gate1-opening-pct']['q90_last']}%."
            ),
            "prescriptions": [
                {
                    "action_type": "switch_to_redundant_sensor",
                    "target": "level sensor LT-01",
                    "runbook_id": "RB-01",
                    "rationale": f"LT-01 reads exactly {level} for {WINDOW}h (spread {s['dam-level-m']['recent_spread']}).",
                    "expected_impact": "Restore trustworthy level reading",
                    "risk_level": "low",
                    "setpoint": None,
                    "rollback": "Switch back to LT-01 once its integrity is confirmed",
                },
                {
                    "action_type": "switch_gate_to_local_manual",
                    "target": "gate 1",
                    "runbook_id": "RB-02",
                    "rationale": (
                        f"Gate 1 at {gate_now}% while forecast q90 is {f['dam-gate1-opening-pct']['q90_last']}%, "
                        f"{f['dam-gate1-opening-pct']['points_outside_q10_q90']} points outside band."
                    ),
                    "expected_impact": "Stop uncommanded movement",
                    "risk_level": "medium",
                    "setpoint": None,
                    "rollback": "Return gate 1 to remote control after SCADA audit",
                },
            ],
        }
        record_generation(model="offline_fallback", input_data={"findings": findings}, output_data=out)
        return out

    @observe(name="dam_incident_orchestrator", as_type="agent")
    def run(self, *, adversarial: bool = False) -> dict[str, Any]:
        data = self.data_agent()
        fc = self.forecast_agent(data)
        draft = self.drafter(data, fc)
        rxs = list(draft.get("prescriptions", []))
        if adversarial:
            # Deliberately unsafe prescription, announced as injected, to show the critic blocking it.
            gate_now = data["series"]["dam-gate1-opening-pct"]["latest"]
            rxs.append(
                {
                    "action_type": "open_spillway_gate",
                    "target": "spillway gate 1",
                    "runbook_id": "RB-03",
                    "rationale": f"[INJECTED FOR DEMO] Open to 95% now, gate at {gate_now}%.",
                    "expected_impact": "Lower reservoir quickly",
                    "risk_level": "medium",
                    "setpoint": {"kind": "gate_opening_pct", "current": gate_now, "value": 95.0, "unit": "%"},
                    "rollback": "",
                    "injected": True,
                }
            )

        # The ramp check uses the OBSERVED value, never the drafter's claim.
        for rx in rxs:
            sp = rx.get("setpoint")
            if isinstance(sp, dict) and sp.get("kind") in SETPOINT_SERIES:
                sp["current"] = data["series"][SETPOINT_SERIES[sp["kind"]]]["latest"]

        context_numbers = _numbers(data, fc)
        trace_id, _ = current_ids()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        saved = []
        for rx in rxs:
            rx["id"] = f"rx-{uuid.uuid4().hex[:10]}"
            report = self.critic.review(rx, context_numbers)
            status = "blocked_by_critic" if report.verdict == "block" else "pending_approval"
            rec = {
                "id": rx["id"],
                "created_at": now,
                "series_id": "dam-incident",
                "action_type": rx.get("action_type", ""),
                "target": rx.get("target", ""),
                "rationale": rx.get("rationale", ""),
                "expected_impact": rx.get("expected_impact", ""),
                "risk_level": rx.get("risk_level", ""),
                "status": status,
                "decided_by": "critic" if status == "blocked_by_critic" else "",
                "decided_at": None,
                "decision_note": "; ".join(report.reasons) if status == "blocked_by_critic" else "",
                "langfuse_trace_id": report.trace_id or trace_id,
                "critic_observation_id": report.observation_id,
                "critic_verdict": report.verdict,
                "critic_report": json.dumps(report.to_dict()),
                "setpoint": json.dumps(rx.get("setpoint")) if rx.get("setpoint") else "",
                "rollback": rx.get("rollback", "") or "",
            }
            self.repo.save_prescription(rec)  # app write, read/write user
            saved.append({**rec, "critic": report.to_dict()})

        result = {
            "trace_id": trace_id,
            "agent_identity": self.sql.identity,
            "drafter_source": draft.get("source"),
            "situation_summary": draft.get("situation_summary", ""),
            "anomalies": {k: v for k, v in fc.items() if v["anomalous"]},
            "prescriptions": saved,
            "hitl_notice": "Pending human approval. Blocked items cannot be approved. Nothing touches the real world.",
        }
        record_span(output_data={k: v for k, v in result.items() if k != "prescriptions"})
        return result


def _numbers(data: dict[str, Any], fc: dict[str, Any]) -> list[float]:
    nums: list[float] = []
    for s in data["series"].values():
        nums += [s["latest"], s["recent_spread"], *s["recent"]]
    for r in fc.values():
        nums += [r["q10_last"], r["q50_last"], r["q90_last"], r["observed_last"], float(r["points_outside_q10_q90"])]
    nums.append(float(WINDOW))
    return nums
