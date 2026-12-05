"""Forecast-then-Prescribe agent powered by Mistral Large 4, Timestral, ClickHouse, and Langfuse."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from mistralai.client import Mistral
from pydantic import BaseModel, Field

from ahead_of_time_starter.config import Settings, get_settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService
from ahead_of_time_starter.observability import observe, post_score, record_generation, record_span


class PrescriptionProposal(BaseModel):
    action_type: str = Field(description="Short snake_case action identifier, e.g. scale_cooling")
    target: str = Field(description="Affected system, node, SKU, or queue")
    rationale: str = Field(description="Evidence grounded in Timestral forecast quantiles & history")
    expected_impact: str = Field(description="Quantified expected benefit or risk mitigation")
    risk_level: str = Field(description="low | medium | high")


class AgentDecisionPayload(BaseModel):
    situation_summary: str
    prescriptions: list[PrescriptionProposal]


SYSTEM_PROMPT = """You are an operational "Forecast, then prescribe" decision agent.
You receive:
1) ClickHouse SQL summary statistics of a real-time time series.
2) Zero-shot probabilistic forecasts from Mistral Timestral (q10, q50 median, q90).

Your job:
- Analyze the trajectory AND uncertainty spread (q90 - q10).
- Propose 1 to 3 concrete, high-leverage operational prescriptions.
- NEVER claim an action was already executed: every action requires human approval before execution.

Respond ONLY with valid JSON matching:
{
  "situation_summary": "concise summary referencing forecast numbers and uncertainty",
  "prescriptions": [
    {
      "action_type": "snake_case_action",
      "target": "target_resource_or_team",
      "rationale": "why this is needed based on q50/q90 forecast",
      "expected_impact": "quantified expected outcome",
      "risk_level": "low | medium | high"
    }
  ]
}"""


class ForecastPrescribeAgent:
    """Orchestrates ClickHouse retrieval -> Timestral forecast -> Mistral Large 4 -> HITL queue."""

    def __init__(
        self,
        repo: ClickHouseRepo | None = None,
        forecaster: TimestralService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.repo = repo or ClickHouseRepo(self.settings)
        self.forecaster = forecaster or TimestralService()

    @observe(name="fetch_series_from_clickhouse", as_type="tool")
    def _fetch_context(self, series_id: str, limit: int = 336) -> dict[str, Any]:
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
            "recent_12": [round(v, 3) for v in values[-12:]],
            "values": values,
        }
        record_span(output_data={k: v for k, v in context.items() if k != "values"})
        return context

    @observe(name="prescribe_with_mistral_large_4", as_type="generation")
    def _generate_prescriptions(
        self,
        *,
        context: dict[str, Any],
        forecast: dict[str, Any],
        goal: str,
    ) -> AgentDecisionPayload:
        if not self.settings.mistral_api_key:
            raise RuntimeError("MISTRAL_API_KEY is not configured")

        user_prompt = json.dumps(
            {
                "goal": goal,
                "series_summary": {k: v for k, v in context.items() if k != "values"},
                "timestral_forecast": forecast,
            },
            indent=2,
        )

        client = Mistral(api_key=self.settings.mistral_api_key)
        response = client.chat.complete(
            model=self.settings.mistral_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.2,
        )

        raw = response.choices[0].message.content
        raw_text = _extract_text_content(raw)

        parsed = AgentDecisionPayload.model_validate_json(raw_text)

        usage = getattr(response, "usage", None)
        usage_details = None
        if usage is not None:
            usage_details = {
                "input": int(getattr(usage, "prompt_tokens", 0) or 0),
                "output": int(getattr(usage, "completion_tokens", 0) or 0),
                "total": int(getattr(usage, "total_tokens", 0) or 0),
            }

        record_generation(
            model=self.settings.mistral_model,
            input_data={"goal": goal, "series_id": context["series_id"]},
            output_data=parsed.model_dump(),
            usage_details=usage_details,
            metadata={"timestral_model": forecast["model_id"], "horizon": forecast["horizon"]},
        )
        return parsed

    @observe(name="forecast_then_prescribe_agent", as_type="agent")
    def run(
        self,
        *,
        series_id: str,
        horizon: int = 24,
        goal: str = "Prevent SLA breaches, thermal spikes, or capacity overload while minimizing cost.",
    ) -> dict[str, Any]:
        ctx = self._fetch_context(series_id)
        forecast = self.forecaster.forecast(ctx["values"], horizon=horizon).to_dict()
        decision = self._generate_prescriptions(context=ctx, forecast=forecast, goal=goal)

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

        result = {
            "series_id": series_id,
            "unit": ctx["unit"],
            "latest_value": ctx["latest_value"],
            "recent_12": ctx["recent_12"],
            "forecast": forecast,
            "situation_summary": decision.situation_summary,
            "prescriptions": saved,
            "hitl_notice": "Pending human approval. Nothing touches the real world without a human saying yes.",
        }
        record_span(output_data={"situation_summary": decision.situation_summary, "queued": len(saved)})
        return result

    @observe(name="human_approval_decision", as_type="tool")
    def decide(
        self,
        *,
        prescription_id: str,
        approve: bool,
        reviewer: str = "operator",
        note: str = "",
        senior: bool = False,
    ) -> dict[str, Any]:
        existing = self.repo.get_prescription(prescription_id)
        if existing is None:
            raise ValueError(f"Prescription {prescription_id!r} not found")
        verdict = existing.get("critic_verdict") or ""
        if approve and verdict == "block":
            raise PermissionError(f"Prescription {prescription_id!r} was blocked by the critic and cannot be approved")
        if existing["status"] != "pending_approval":
            raise ValueError(
                f"Prescription {prescription_id!r} already decided with status={existing['status']!r}"
            )

        if approve and verdict == "needs_senior" and not senior:
            raise PermissionError(f"Prescription {prescription_id!r} needs a senior operator's approval")

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        # Nothing touches the real world: approval is recorded, execution is simulated.
        # In production this is where the real webhook / actuator runs AFTER human confirmation.
        new_status = "approved_simulated" if approve else "rejected"
        updated = {
            **existing,
            "status": new_status,
            "decided_by": reviewer,
            "decided_at": now,
            "decision_note": note or ("Approved by human operator" if approve else "Rejected by human operator"),
        }
        self.repo.save_prescription(updated)
        # The human decision lands on the SAME Langfuse trace as the agents and the critic.
        trace_id = existing.get("langfuse_trace_id") or ""
        obs_id = existing.get("critic_observation_id") or ""
        post_score(
            name="human_approval",
            value=1.0 if approve else 0.0,
            data_type="BOOLEAN",
            trace_id=trace_id,
            observation_id=obs_id,
            comment=f"{reviewer}{' (senior)' if senior else ''}: {updated['decision_note']}",
            metadata={"prescription_id": prescription_id, "reviewer": reviewer, "senior": senior},
        )
        if verdict == "pass":
            post_score(
                name="human_critic_agreement",
                value=1.0 if approve else 0.0,
                data_type="BOOLEAN",
                trace_id=trace_id,
                observation_id=obs_id,
            )
        record_span(output_data={"id": prescription_id, "status": new_status, "reviewer": reviewer, "trace_id": trace_id})
        return updated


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

