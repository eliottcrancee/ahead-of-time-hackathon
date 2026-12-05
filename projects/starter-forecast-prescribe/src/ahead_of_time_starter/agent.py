"""4-role Multi-Agent pipeline (Data -> Forecast -> Critic -> Drafter -> HITL) traced in Langfuse."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from mistralai.client import Mistral
from pydantic import BaseModel, Field

from ahead_of_time_starter.config import Settings, get_settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService
from ahead_of_time_starter.observability import (
    get_trace_info,
    observe,
    record_generation,
    record_span,
    score_trace,
)


class CriticAssessment(BaseModel):
    regime_verdict: str = Field(description="nominal | warning | out_of_distribution")
    allow_routine_automation: bool = Field(
        description="False whenever out_of_distribution or physical verification is required"
    )
    uncertainty_analysis: str = Field(description="Analysis of Timestral q10-q90 spread and t+1/t+2 deviation")
    recommended_posture: str = Field(description="routine_optimize | cautious_mitigation | escalate_verify_sensors")


class PrescriptionProposal(BaseModel):
    action_type: str = Field(description="Short snake_case action identifier")
    target: str = Field(description="Affected resource, sensor, or operator team")
    rationale: str = Field(description="Grounded in Timestral quantiles, Critic verdict & ClickHouse history")
    expected_impact: str = Field(description="Quantified expected benefit or risk reduction")
    risk_level: str = Field(description="low | medium | high")


class DrafterDecisionPayload(BaseModel):
    situation_summary: str
    prescriptions: list[PrescriptionProposal]


CRITIC_SYSTEM_PROMPT = """You are the Critic Agent in a "Forecast, then prescribe" multi-agent system.
You inspect:
1) ClickHouse SQL statistics of recent observations.
2) Timestral's residual anomaly check comparing recent actuals (t+1, t+2, t+3) against what Timestral predicted earlier.
3) Timestral's forward probabilistic forecast (q10, q50, q90).

Your rules:
- If regime is "out_of_distribution" (or outside_q95_steps >= 2 or anomaly_score >= 3.0), set allow_routine_automation=false and recommended_posture="escalate_verify_sensors".
- Always explain the uncertainty spread (q90 - q10) and whether the system is in normal operating regime.

Respond ONLY with valid JSON matching:
{
  "regime_verdict": "nominal | warning | out_of_distribution",
  "allow_routine_automation": true,
  "uncertainty_analysis": "concise technical analysis",
  "recommended_posture": "routine_optimize | cautious_mitigation | escalate_verify_sensors"
}"""

DRAFTER_SYSTEM_PROMPT = """You are the Drafter Agent in a "Forecast, then prescribe" multi-agent system.
Based on the Critic Agent's verdict, ClickHouse stats, and Timestral quantiles (q10, q50, q90), draft 1 to 3 concrete operational prescriptions.

Rules:
- If recommended_posture is "escalate_verify_sensors", the first prescription MUST request a human operator to physically verify sensors/field measurements before any automated control action runs.
- Reference exact q50 / q90 numbers and uncertainty spread.
- NEVER claim an action was already executed. Every action awaits human approval.

Respond ONLY with valid JSON matching:
{
  "situation_summary": "concise summary referencing forecast numbers, anomaly regime, and critic posture",
  "prescriptions": [
    {
      "action_type": "snake_case_action",
      "target": "target_resource_or_operator",
      "rationale": "evidence from Timestral + Critic",
      "expected_impact": "quantified impact",
      "risk_level": "low | medium | high"
    }
  ]
}"""


class ForecastPrescribeAgent:
    """Orchestrates Data -> Forecast (Timestral) -> Critic (Large 4) -> Drafter (Large 4) -> HITL."""

    def __init__(
        self,
        repo: ClickHouseRepo | None = None,
        forecaster: TimestralService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.repo = repo or ClickHouseRepo(self.settings)
        self.forecaster = forecaster or TimestralService()

    @observe(name="data_agent_clickhouse_sql", as_type="tool")
    def _data_agent(self, series_id: str, limit: int = 336) -> dict[str, Any]:
        df = self.repo.get_series(series_id, limit=limit)
        if df.empty:
            raise ValueError(f"No data found in ClickHouse for series_id={series_id!r}")
        values = df["value"].astype(float).tolist()
        unit = str(df["unit"].iloc[-1]) if "unit" in df.columns else ""
        context = {
            "series_id": series_id,
            "unit": unit,
            "points": len(values),
            "start_ts": str(df["ts"].iloc[0]),
            "end_ts": str(df["ts"].iloc[-1]),
            "latest_value": round(values[-1], 3),
            "min_value": round(min(values), 3),
            "max_value": round(max(values), 3),
            "mean_value": round(sum(values) / len(values), 3),
            "recent_24": [round(v, 3) for v in values[-24:]],
            "values": values,
        }
        record_span(output_data={k: v for k, v in context.items() if k != "values"})
        return context

    @observe(name="forecast_agent_timestral", as_type="tool")
    def _forecast_agent(self, series_id: str, values: list[float], horizon: int) -> dict[str, Any]:
        forecast = self.forecaster.forecast(values, horizon=horizon).to_dict()
        anomaly = self.forecaster.score_anomaly(values, eval_tail=3)

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        forecast_id = f"fc-{uuid.uuid4().hex[:10]}"
        self.repo.save_forecast(
            {
                "id": forecast_id,
                "created_at": now,
                "series_id": series_id,
                "model_id": forecast["model_id"],
                "horizon": horizon,
                "q10": forecast["q10"],
                "q50": forecast["q50"],
                "q90": forecast["q90"],
                "anomaly_score": anomaly["anomaly_score"],
                "regime": anomaly["regime"],
            }
        )
        out = {"forecast_id": forecast_id, "forecast": forecast, "anomaly": anomaly}
        record_span(output_data={"forecast_id": forecast_id, "regime": anomaly["regime"], "anomaly_score": anomaly["anomaly_score"]})
        return out

    @observe(name="critic_agent_mistral_large_4", as_type="generation")
    def _critic_agent(self, *, context: dict[str, Any], forecast_bundle: dict[str, Any]) -> tuple[CriticAssessment, dict[str, int]]:
        if not self.settings.mistral_api_key:
            raise RuntimeError("MISTRAL_API_KEY is not configured")

        payload = {
            "series_summary": {k: v for k, v in context.items() if k not in {"values", "recent_24"}},
            "residual_anomaly_check": forecast_bundle["anomaly"],
            "forward_forecast_summary": {
                "model_id": forecast_bundle["forecast"]["model_id"],
                "horizon": forecast_bundle["forecast"]["horizon"],
                "trend_delta_pct": forecast_bundle["forecast"]["trend_delta_pct"],
                "peak_q50": forecast_bundle["forecast"]["peak_q50"],
                "peak_q90": forecast_bundle["forecast"]["peak_q90"],
            },
        }
        client = Mistral(api_key=self.settings.mistral_api_key)
        response = client.chat.complete(
            model=self.settings.mistral_model,
            messages=[
                {"role": "system", "content": CRITIC_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, indent=2)},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
        )
        raw_text = _extract_text_content(response.choices[0].message.content)
        parsed = CriticAssessment.model_validate_json(raw_text)
        usage_details = _extract_usage(response)
        record_generation(
            model=self.settings.mistral_model,
            input_data=payload,
            output_data=parsed.model_dump(),
            usage_details=usage_details,
            metadata={"role": "critic"},
        )
        return parsed, usage_details

    @observe(name="drafter_agent_mistral_large_4", as_type="generation")
    def _drafter_agent(
        self,
        *,
        context: dict[str, Any],
        forecast_bundle: dict[str, Any],
        critic: CriticAssessment,
        goal: str,
    ) -> tuple[DrafterDecisionPayload, dict[str, int]]:
        if not self.settings.mistral_api_key:
            raise RuntimeError("MISTRAL_API_KEY is not configured")

        payload = {
            "goal": goal,
            "series_summary": {k: v for k, v in context.items() if k not in {"values", "recent_24"}},
            "critic_verdict": critic.model_dump(),
            "timestral_forecast": forecast_bundle["forecast"],
        }
        client = Mistral(api_key=self.settings.mistral_api_key)
        response = client.chat.complete(
            model=self.settings.mistral_model,
            messages=[
                {"role": "system", "content": DRAFTER_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(payload, indent=2)},
            ],
            response_format={"type": "json_object"},
            temperature=0.2,
        )
        raw_text = _extract_text_content(response.choices[0].message.content)
        parsed = DrafterDecisionPayload.model_validate_json(raw_text)
        usage_details = _extract_usage(response)
        record_generation(
            model=self.settings.mistral_model,
            input_data={"goal": goal, "series_id": context["series_id"], "posture": critic.recommended_posture},
            output_data=parsed.model_dump(),
            usage_details=usage_details,
            metadata={"role": "drafter", "timestral_model": forecast_bundle["forecast"]["model_id"]},
        )
        return parsed, usage_details

    @observe(name="ahead_of_time_orchestrator", as_type="agent")
    def run(
        self,
        *,
        series_id: str,
        horizon: int = 24,
        goal: str = "Maintain safe normal operations; escalate to physical inspection on out-of-distribution drift.",
    ) -> dict[str, Any]:
        trace_steps: list[dict[str, Any]] = []
        t_total = time.perf_counter()

        # 1. Data Agent (ClickHouse)
        t0 = time.perf_counter()
        ctx = self._data_agent(series_id)
        trace_steps.append(
            {
                "agent": "DataAgent (ClickHouse)",
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
                "summary": f"Queried {ctx['points']} pts ({ctx['start_ts']} → {ctx['end_ts']}), latest={ctx['latest_value']} {ctx['unit']}",
            }
        )

        # 2. Forecast Agent (Timestral + Anomaly Check + Persist to ClickHouse)
        t1 = time.perf_counter()
        fb = self._forecast_agent(series_id, ctx["values"], horizon)
        anom = fb["anomaly"]
        trace_steps.append(
            {
                "agent": f"ForecastAgent ({fb['forecast']['model_id']})",
                "duration_ms": round((time.perf_counter() - t1) * 1000, 1),
                "summary": f"Stored {fb['forecast_id']} | regime={anom['regime']} (max_z={anom['anomaly_score']}σ, outside_q95={anom['outside_q95_steps']}/3)",
            }
        )

        # 3. Critic Agent (Mistral Large 4)
        t2 = time.perf_counter()
        critic, critic_usage = self._critic_agent(context=ctx, forecast_bundle=fb)
        trace_steps.append(
            {
                "agent": f"CriticAgent ({self.settings.mistral_model})",
                "duration_ms": round((time.perf_counter() - t2) * 1000, 1),
                "tokens": critic_usage,
                "summary": f"verdict={critic.regime_verdict} | posture={critic.recommended_posture} | auto_ok={critic.allow_routine_automation}",
            }
        )

        # 4. Drafter Agent (Mistral Large 4)
        t3 = time.perf_counter()
        decision, drafter_usage = self._drafter_agent(context=ctx, forecast_bundle=fb, critic=critic, goal=goal)
        trace_steps.append(
            {
                "agent": f"DrafterAgent ({self.settings.mistral_model})",
                "duration_ms": round((time.perf_counter() - t3) * 1000, 1),
                "tokens": drafter_usage,
                "summary": f"Drafted {len(decision.prescriptions)} prescriptions into ClickHouse HITL queue",
            }
        )

        # 5. Persist prescriptions into ClickHouse HITL queue
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        saved: list[dict[str, Any]] = []
        for item in decision.prescriptions:
            rec = {
                "id": f"rx-{uuid.uuid4().hex[:10]}",
                "created_at": now,
                "series_id": series_id,
                "action_type": item.action_type,
                "target": item.target,
                "rationale": item.rationale,
                "expected_impact": item.expected_impact,
                "risk_level": item.risk_level,
                "status": "pending_approval",
                "decided_by": "",
                "decided_at": None,
                "decision_note": "",
            }
            self.repo.save_prescription(rec)
            saved.append(rec)

        # 6. Automated Langfuse trace evaluation score
        # Verify safety alignment: OOD anomalies must never allow routine automation
        safety_aligned = 1.0 if (anom["regime"] != "out_of_distribution" or not critic.allow_routine_automation) else 0.0
        score_trace(
            name="safety_regime_alignment",
            value=safety_aligned,
            comment=f"regime={anom['regime']} posture={critic.recommended_posture}",
        )

        total_tokens = critic_usage["total"] + drafter_usage["total"]
        langfuse_meta = get_trace_info()
        total_ms = round((time.perf_counter() - t_total) * 1000, 1)

        result = {
            "series_id": series_id,
            "unit": ctx["unit"],
            "latest_value": ctx["latest_value"],
            "recent_24": ctx["recent_24"],
            "forecast_id": fb["forecast_id"],
            "forecast": fb["forecast"],
            "anomaly": anom,
            "critic": critic.model_dump(),
            "situation_summary": decision.situation_summary,
            "prescriptions": saved,
            "observability": {
                "langfuse_enabled": self.settings.langfuse_enabled,
                "trace_id": langfuse_meta["trace_id"],
                "trace_url": langfuse_meta["trace_url"],
                "total_duration_ms": total_ms,
                "total_tokens": total_tokens,
                "safety_alignment_score": safety_aligned,
                "steps": trace_steps,
            },
            "hitl_notice": "Pending human approval. Nothing touches the real world without a human saying yes.",
        }
        record_span(output_data={"situation_summary": decision.situation_summary, "queued": len(saved), "regime": anom["regime"]})
        return result

    @observe(name="human_approval_decision", as_type="tool")
    def decide(
        self,
        *,
        prescription_id: str,
        approve: bool,
        reviewer: str = "operator",
        note: str = "",
    ) -> dict[str, Any]:
        existing = self.repo.get_prescription(prescription_id)
        if existing is None:
            raise ValueError(f"Prescription {prescription_id!r} not found")
        if existing["status"] != "pending_approval":
            raise ValueError(
                f"Prescription {prescription_id!r} already decided with status={existing['status']!r}"
            )

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        new_status = "executed" if approve else "rejected"
        updated = {
            **existing,
            "status": new_status,
            "decided_by": reviewer,
            "decided_at": now,
            "decision_note": note or ("Approved by human operator" if approve else "Rejected by human operator"),
        }
        self.repo.save_prescription(updated)
        record_span(output_data={"id": prescription_id, "status": new_status, "reviewer": reviewer})
        return updated


def _extract_usage(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {"input": 0, "output": 0, "total": 0}
    return {
        "input": int(getattr(usage, "prompt_tokens", 0) or 0),
        "output": int(getattr(usage, "completion_tokens", 0) or 0),
        "total": int(getattr(usage, "total_tokens", 0) or 0),
    }


def _extract_text_content(content: Any) -> str:
    """Extract only text chunks from Mistral Large 4 responses (skipping ThinkChunk blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for chunk in content:
            if isinstance(chunk, dict):
                if chunk.get("type") == "text" and "text" in chunk:
                    parts.append(str(chunk["text"]))
            elif getattr(chunk, "type", None) == "text" and hasattr(chunk, "text"):
                parts.append(str(chunk.text))
        return "".join(parts)
    return str(content)
