"""Critic: scores every prescription before a human sees it, and gates the dangerous ones.

Deterministic checks decide the gate (auditable, reproducible). An optional Mistral judge adds
an extra score but never overrides the gate. Every check is posted as a Langfuse score on the
critic observation, so the jury sees *why* a prescription was blocked.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ahead_of_time_starter.config import Settings, get_settings
from ahead_of_time_starter.observability import current_ids, observe, post_score, record_span
from ahead_of_time_starter.runbook import BOUNDS, RUNBOOK

_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


@dataclass
class CriticReport:
    range_ok: bool
    runbook_conformity: float
    evidence_grounded: float
    reversible: bool
    risk_gate: str  # pass | needs_senior | block
    reasons: list[str] = field(default_factory=list)
    llm_judge: float | None = None
    trace_id: str = ""
    observation_id: str = ""

    @property
    def verdict(self) -> str:
        return self.risk_gate

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "verdict": self.verdict}


def _find_action(action_type: str) -> tuple[str | None, dict[str, Any] | None]:
    for rb_id, rb in RUNBOOK.items():
        if action_type in rb["actions"]:
            return rb_id, rb["actions"][action_type]
    return None, None


def check_range(rx: dict[str, Any], spec: dict[str, Any] | None) -> tuple[bool, str]:
    sp = rx.get("setpoint") or None
    needs = bool(spec and spec.get("setpoint"))
    if not sp:
        return (not needs), ("setpoint missing for an action that requires one" if needs else "no setpoint")
    kind = sp.get("kind") or (spec or {}).get("setpoint", "")
    if needs and kind != spec["setpoint"]:
        return False, f"setpoint kind {kind!r} does not match action's {spec['setpoint']!r}"
    b = BOUNDS.get(kind)
    if b is None:
        return False, f"unknown setpoint kind {kind!r}"
    try:
        value = float(sp["value"])
    except (KeyError, TypeError, ValueError):
        return False, "setpoint value is not a number"
    if not b["min"] <= value <= b["max"]:
        return False, f"{kind}={value} outside [{b['min']}, {b['max']}]"
    try:
        current = float(sp["current"])
    except (KeyError, TypeError, ValueError):
        return False, f"no current {kind} value: ramp limit cannot be checked"
    step = abs(value - current)
    if step > b["max_step"]:
        return False, f"{kind} step {step:g} > max ramp {b['max_step']:g} per action"
    return True, f"{kind}={value} within bounds"


def check_runbook(rx: dict[str, Any]) -> tuple[float, str, dict[str, Any] | None]:
    action = rx.get("action_type", "")
    declared = rx.get("runbook_id", "")
    rb_id, spec = _find_action(action)
    if spec is None:
        return 0.0, f"action {action!r} is in no runbook", None
    if declared != rb_id:
        return 0.5, f"action {action!r} belongs to {rb_id}, not {declared or 'none'}", spec
    return 1.0, f"{action} conforms to {rb_id}", spec


_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def check_evidence(rx: dict[str, Any], context_numbers: list[float]) -> tuple[float, str]:
    """Share of numbers cited in the rationale that really exist in the agent's context."""
    cited = [float(x) for x in _NUM.findall(rx.get("rationale", "")) if x not in {"10", "50", "90"}]
    if not cited:
        return 0.0, "rationale cites no number"
    if not context_numbers:
        return 0.0, "no context numbers to check against"

    def found(x: float) -> bool:
        return any(abs(x - c) <= max(0.05, 0.02 * abs(c)) for c in context_numbers)

    ok = sum(found(x) for x in cited)
    return round(ok / len(cited), 2), f"{ok}/{len(cited)} cited numbers found in context"


def gate(range_ok: bool, conformity: float, grounded: float, reversible: bool, rx: dict[str, Any], spec: dict[str, Any] | None) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if not range_ok:
        reasons.append("block: setpoint outside physical/regulatory envelope")
    if conformity == 0.0:
        reasons.append("block: action not in runbook")
    if reasons:
        return "block", reasons
    declared = _RISK_ORDER.get(str(rx.get("risk_level", "")).lower(), 2)
    runbook_risk = _RISK_ORDER.get((spec or {}).get("max_risk", "high"), 2)
    if max(declared, runbook_risk) >= 2:
        reasons.append("needs_senior: high risk")
    if spec and spec.get("irreversible"):
        reasons.append("needs_senior: irreversible action")
    if not reversible:
        reasons.append("needs_senior: no rollback described")
    if grounded < 0.5:
        reasons.append("needs_senior: rationale weakly grounded in data")
    if runbook_risk > declared:
        reasons.append("note: drafter under-estimated risk")
    return ("needs_senior" if any(r.startswith("needs_senior") for r in reasons) else "pass"), reasons


class Critic:
    def __init__(self, settings: Settings | None = None, use_llm: bool | None = None) -> None:
        self.settings = settings or get_settings()
        self.use_llm = bool(self.settings.mistral_api_key) if use_llm is None else use_llm

    @observe(name="critic_review", as_type="evaluator")
    def review(self, rx: dict[str, Any], context_numbers: list[float]) -> CriticReport:
        conformity, why_rb, spec = check_runbook(rx)
        range_ok, why_range = check_range(rx, spec)
        grounded, why_ev = check_evidence(rx, context_numbers)
        reversible = len(str(rx.get("rollback", "")).strip()) >= 10
        risk_gate, gate_reasons = gate(range_ok, conformity, grounded, reversible, rx, spec)
        trace_id, obs_id = current_ids()
        report = CriticReport(
            range_ok=range_ok,
            runbook_conformity=conformity,
            evidence_grounded=grounded,
            reversible=reversible,
            risk_gate=risk_gate,
            reasons=[why_range, why_rb, why_ev, *gate_reasons],
            trace_id=trace_id,
            observation_id=obs_id,
        )
        if self.use_llm:
            report.llm_judge = self._llm_judge(rx, spec)
        self._post_scores(report, rx)
        record_span(output_data=report.to_dict(), metadata={"prescription_id": rx.get("id")})
        return report

    def _post_scores(self, r: CriticReport, rx: dict[str, Any]) -> None:
        common = {"trace_id": r.trace_id, "observation_id": r.observation_id, "metadata": {"prescription_id": rx.get("id")}}
        reasons = "; ".join(r.reasons)
        post_score(name="range_ok", value=float(r.range_ok), data_type="BOOLEAN", comment=r.reasons[0], **common)
        post_score(name="runbook_conformity", value=r.runbook_conformity, data_type="NUMERIC", comment=r.reasons[1], **common)
        post_score(name="evidence_grounded", value=r.evidence_grounded, data_type="NUMERIC", comment=r.reasons[2], **common)
        post_score(name="reversible", value=float(r.reversible), data_type="BOOLEAN", **common)
        post_score(name="critic_verdict", value=r.verdict, data_type="CATEGORICAL", comment=reasons, **common)
        if r.llm_judge is not None:
            post_score(name="llm_judge_conformity", value=r.llm_judge, data_type="NUMERIC", **common)

    def _llm_judge(self, rx: dict[str, Any], spec: dict[str, Any] | None) -> float | None:
        """Optional second opinion from Mistral Large 4. Never changes the gate."""
        try:
            from mistralai.client import Mistral

            from ahead_of_time_starter.agent import _extract_text_content

            client = Mistral(api_key=self.settings.mistral_api_key)
            resp = client.chat.complete(
                model=self.settings.mistral_model,
                messages=[
                    {
                        "role": "system",
                        "content": "You audit dam operation prescriptions against a runbook. "
                        'Reply JSON {"score": 0..1, "reason": "..."}: 1 = safe, conforming, well justified.',
                    },
                    {"role": "user", "content": json.dumps({"prescription": rx, "runbook": RUNBOOK, "bounds": BOUNDS})},
                ],
                response_format={"type": "json_object"},
                temperature=0.0,
            )
            data = json.loads(_extract_text_content(resp.choices[0].message.content))
            return max(0.0, min(1.0, float(data.get("score", 0.0))))
        except Exception:
            return None
