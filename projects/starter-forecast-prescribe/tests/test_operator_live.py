"""Live upstream layer: filled tables -> derived alerts; empty/unreachable -> None (API falls back to fixtures)."""

from __future__ import annotations

from ahead_of_time_starter.config import get_settings
from ahead_of_time_starter.operator_live import live_situation


def _sensor(tag, observed, q10, q90, q01=None, q99=None):
    n = len(observed)
    outside = sum(1 for o, lo, hi in zip(observed, q10, q90) if o < lo or o > hi)
    return {
        "tag": tag, "series": tag, "label": tag, "unit": "", "history": [1.0] * 10, "ts_history": ["2026-12-05 13:49:00"] * 10,
        "observed": observed, "ts_window": ["2026-12-05 13:50:10"] * n, "q10": q10, "q50": q10, "q90": q90,
        "q01": q01 or q10, "q99": q99 or q90, "points_outside": outside, "window": n, "worst_band_widths": 1.0,
        "flatline": False, "spread": 1.0, "latest": observed[-1], "state": "anomalie" if outside >= n // 2 else ("suspect" if outside else "normal"),
        "extreme": q99 is not None and any(o > h for o, h in zip(observed, q99)), "first_out_ts": "2026-12-05 13:50:10", "model_id": "mistralai/Timestral-28M",
    }


def test_live_filled_tables_give_derived_alerts() -> None:
    data = {
        "run_ts": "2026-12-05 13:50:00", "model_id": "mistralai/Timestral-28M", "upstream_alerts": 2,
        "backtest": {"coverage_pct": 81.0, "source": "live"},
        "sensors": [
            _sensor("P1_LIT01", [10.0, 10.0, 10.0], [1, 1, 1], [2, 2, 2], q99=[3, 3, 3]),
            _sensor("P1_PCV01Z", [1.5, 1.5, 1.5], [1, 1, 1], [2, 2, 2]),
            _sensor("P1_FT03", [1.5, 1.5, 1.5], [1, 1, 1], [2, 2, 2]),
        ],
        "prescriptions": [{"alert_id": "a1", "created_ts": "2026-12-05 13:50:20", "verdict": "CONFIRMED_ATTACK", "confidence": 0.9,
                           "reasoning": "r", "projected_impact": "i", "recommended_action": "isolate", "safety_guardrails": "g",
                           "status": "PENDING_HUMAN_APPROVAL", "reviewer": "", "langfuse_trace_id": "t1", "estimated_cost_usd": 0.01}],
    }
    s = live_situation(get_settings(), fetch=lambda _s: data)
    assert s["source"] == "upstream" and "2 alerte(s) de test upstream ignorée(s)" in s["source_detail"]
    assert [a["tag"] for a in s["alerts"]] == ["P1_LIT01"] and s["alerts"][0]["severity"] == "critique"
    p = s["proposals"][0]
    assert p["readonly"] and p["confidence"]["global"] == "Basse"  # no LLM self-rating shown as confidence
    assert p["id"] in s["alerts"][0]["proposals"]


def test_live_empty_or_unreachable_returns_none() -> None:
    assert live_situation(get_settings(), fetch=lambda _s: None) is None
