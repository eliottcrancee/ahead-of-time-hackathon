"""Dam operations runbook + physical/regulatory bounds used by the critic (demo values, not a real dam)."""

from __future__ import annotations

import os
from typing import Any

# Physical / regulatory envelope. Setpoints outside these are refused by the critic (range_ok = 0).
BOUNDS: dict[str, dict[str, float]] = {
    "gate_opening_pct": {"min": 0.0, "max": 100.0, "max_step": 10.0},  # max change per action (ramp)
    "outflow_m3s": {"min": 20.0, "max": 1200.0, "max_step": 150.0},    # min = ecological flow
    "reservoir_level_m": {"min": 1052.0, "max": 1061.5, "max_step": 0.5},
}

# DAM_SOURCE=hai: the 3 series come from HAI 23.05 (dam-import-hai), so bounds follow that testbed's
# observed normal range (train splits): level P1_LIT01 280-427, flow P1_FT03 217-287.
if os.getenv("DAM_SOURCE", "").lower() == "hai":
    BOUNDS["outflow_m3s"] = {"min": 200.0, "max": 300.0, "max_step": 15.0}
    BOUNDS["reservoir_level_m"] = {"min": 280.0, "max": 430.0, "max_step": 10.0}

# Allowed actions per incident type. irreversible=True -> risk gate asks for a senior.
RUNBOOK: dict[str, dict[str, Any]] = {
    "RB-01": {
        "title": "Sensor integrity doubt (frozen / spoofed level sensor)",
        "incident": "sensor_integrity",
        "actions": {
            "switch_to_redundant_sensor": {"irreversible": False, "max_risk": "low"},
            "manual_field_reading": {"irreversible": False, "max_risk": "low"},
            "freeze_automatic_setpoints": {"irreversible": False, "max_risk": "medium"},
        },
    },
    "RB-02": {
        "title": "Uncommanded actuator movement (gate moving without operator order)",
        "incident": "uncommanded_actuation",
        "actions": {
            "switch_gate_to_local_manual": {"irreversible": False, "max_risk": "medium"},
            "adjust_gate_opening": {"irreversible": False, "max_risk": "medium", "setpoint": "gate_opening_pct"},
            "isolate_scada_segment": {"irreversible": False, "max_risk": "high"},
        },
    },
    "RB-03": {
        "title": "Flood risk (level above upper rule curve)",
        "incident": "flood_risk",
        "actions": {
            "open_spillway_gate": {"irreversible": True, "max_risk": "high", "setpoint": "gate_opening_pct"},
            "increase_turbine_outflow": {"irreversible": False, "max_risk": "medium", "setpoint": "outflow_m3s"},
            "alert_downstream_authorities": {"irreversible": True, "max_risk": "high"},
        },
    },
}


def runbook_rows() -> list[dict[str, Any]]:
    """Flat rows for the ClickHouse `runbook` table (readable by agents)."""
    rows = []
    for rb_id, rb in RUNBOOK.items():
        for action, spec in rb["actions"].items():
            rows.append(
                {
                    "runbook_id": rb_id,
                    "incident": rb["incident"],
                    "title": rb["title"],
                    "action_type": action,
                    "irreversible": int(spec["irreversible"]),
                    "max_risk": spec["max_risk"],
                    "setpoint_kind": spec.get("setpoint", ""),
                }
            )
    return rows
