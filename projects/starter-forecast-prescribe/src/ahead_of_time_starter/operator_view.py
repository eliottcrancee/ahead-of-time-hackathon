"""Operator screen data: one JSON "situation" for the dam, built only from what we really measured.

Inspired by Palantir AIP (proposals a human commits, citations that open the source object) and
Datadog Bits AI (hypotheses marked validated / ruled out / inconclusive, each with its evidence).

Confidence is NOT an LLM self-rating. It is the weakest of three measured parts:
  - signal  : how many sensors leave the Timestral q10-q90 band, and by how many band widths
  - model   : backtest coverage of that band on normal history (target 80 %)
  - critic  : deterministic critic verdict + its criteria (per proposal)
Shown as Haute / Moyenne / Basse with the reason, never as a fake-precise percentage.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ahead_of_time_starter.config import Settings, get_settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.incident import WINDOW

SENSORS: list[dict[str, str]] = [
    {"tag": "LT-01", "series": "dam-level-m", "label": "Niveau réservoir", "unit": "m"},
    {"tag": "ZT-G1", "series": "dam-gate1-opening-pct", "label": "Ouverture vanne 1", "unit": "%"},
    {"tag": "FT-01", "series": "dam-outflow-m3s", "label": "Débit aval", "unit": "m³/s"},
]
SHOWN_HISTORY = 48  # points of history drawn before the forecast window
LEVELS = ["Basse", "Moyenne", "Haute"]

_cache: dict[str, Any] = {}


def _level(i: int) -> str:
    return LEVELS[max(0, min(2, i))]


def _sensor_analysis(values: list[float], forecaster: Any, ts: list[str] | None = None) -> dict[str, Any]:
    history, observed = values[:-WINDOW], values[-WINDOW:]
    ts = ts or [str(i) for i in range(len(values))]
    fc = forecaster.forecast(history, horizon=WINDOW).to_dict()
    q10, q50, q90 = fc["q10"], fc["q50"], fc["q90"]
    spread = max(observed) - min(observed)
    flatline = len(observed) >= 4 and spread == 0.0
    outside = 0
    first_out = None
    worst = 0.0  # distance outside the band, in band widths
    for i, (o, lo, hi) in enumerate(zip(observed, q10, q90)):
        width = max(hi - lo, 1e-6)
        if o < lo or o > hi:
            outside += 1
            first_out = first_out if first_out is not None else i
            worst = max(worst, (lo - o if o < lo else o - hi) / width)
    anomalous = outside >= WINDOW // 2 or flatline
    state = "anomalie" if anomalous else ("suspect" if outside else "normal")
    return {
        "history": [round(v, 3) for v in values[-(SHOWN_HISTORY + WINDOW) : -WINDOW]],
        "ts_history": ts[-(SHOWN_HISTORY + WINDOW) : -WINDOW],
        "ts_window": ts[-WINDOW:],
        "first_out_ts": ts[-WINDOW:][0 if flatline and first_out is None else (first_out or 0)] if (first_out is not None or flatline) else None,
        "observed": [round(v, 3) for v in observed],
        "q10": q10,
        "q50": q50,
        "q90": q90,
        "points_outside": outside,
        "window": WINDOW,
        "worst_band_widths": round(worst, 1),
        "flatline": flatline,
        "spread": round(spread, 4),
        "latest": round(observed[-1], 3),
        "state": state,
        "model_id": fc.get("model_id", ""),
    }


def _backtest_coverage(series_values: dict[str, list[float]], forecaster: Any) -> dict[str, Any]:
    """Coverage of the q10-q90 band on NORMAL history (before the inspected window)."""
    override = os.getenv("BACKTEST_COVERAGE_PCT")
    if override:
        return {"coverage_pct": float(override), "source": os.getenv("BACKTEST_COVERAGE_SOURCE", "backtest mesuré (env)")}
    if not hasattr(forecaster, "backtest"):
        return {"coverage_pct": None, "source": "pas de backtest disponible"}
    covs, n = [], 0
    for values in series_values.values():
        normal = values[:-WINDOW]
        try:
            res = forecaster.backtest(normal, horizon=WINDOW, n_windows=4)
        except Exception:
            continue
        covs.append(res["coverage_80_pct"])
        n += res["n_windows"] * res["horizon"]
    if not covs:
        return {"coverage_pct": None, "source": "pas de backtest disponible"}
    return {"coverage_pct": round(sum(covs) / len(covs), 1), "source": f"backtest glissant, {n} points, 3 capteurs"}


def _hypotheses(s: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    lvl, gate, flow = s["LT-01"], s["ZT-G1"], s["FT-01"]
    hyps = [
        {
            "title": "Capteur de niveau LT-01 figé ou falsifié",
            "status": "validée" if lvl["flatline"] else "écartée",
            "evidence": f"Variation sur {WINDOW} h : {lvl['spread']} m (un niveau réel bouge toujours un peu).",
            "sensors": ["LT-01"],
        },
        {
            "title": "Vanne 1 bouge sans ordre de l'opérateur",
            # Without the command log, a deviation cannot prove the movement was uncommanded.
            "status": "non concluante" if gate["points_outside"] and gate["spread"] > 0 else "écartée",
            "evidence": (
                f"{gate['points_outside']}/{WINDOW} points hors bande q10-q90, "
                f"dernière valeur {gate['latest']} % pour une prévision max {gate['q90'][-1]:.1f} %. "
                "Mouvement anormal, mais sans journal des commandes on ne peut pas prouver l'absence d'ordre."
            ),
            "sensors": ["ZT-G1"],
        },
        {
            "title": "Le débit confirme un mouvement physique réel",
            "status": "validée" if flow["state"] == "anomalie" and gate["state"] == "anomalie" and gate["spread"] > 0 else "non concluante",
            "evidence": f"Débit aval {flow['latest']} m³/s, {flow['points_outside']}/{WINDOW} points hors bande.",
            "sensors": ["FT-01", "ZT-G1"],
        },
    ]
    if lvl["flatline"]:
        flood = {"status": "non concluante", "evidence": "LT-01 n'est pas fiable : il faut une lecture terrain ou le capteur redondant."}
    elif lvl["state"] == "anomalie" and lvl["observed"][-1] > lvl["q90"][-1]:
        flood = {"status": "validée", "evidence": f"Niveau {lvl['latest']} m au-dessus de la prévision haute."}
    else:
        flood = {"status": "écartée", "evidence": f"Niveau {lvl['latest']} m dans la bande prévue."}
    hyps.append({"title": "Crue naturelle (apport amont)", "sensors": ["LT-01"], **flood})
    return hyps


_ALERT_TITLES = {
    "LT-01": ("Niveau du réservoir figé", "Le capteur LT-01 renvoie exactement la même valeur : un vrai niveau bouge toujours un peu."),
    "ZT-G1": ("Vanne 1 hors de la prévision", "L'ouverture mesurée sort de la plage que Timestral attendait."),
    "FT-01": ("Débit aval hors de la prévision", "Le débit mesuré sort de la plage que Timestral attendait."),
}


def _alerts(sensors: dict[str, dict[str, Any]], hyps: list[dict[str, Any]], proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One alert per abnormal sensor; recommendations hang off the alert they answer."""
    meta = {s["tag"]: s for s in SENSORS}
    out = []
    for tag, s in sensors.items():
        if s["state"] == "normal":
            continue
        title, explain = _ALERT_TITLES[tag]
        if not s["flatline"]:
            title = title  # keep
        out.append(
            {
                "id": f"AL-{tag}",
                "tag": tag,
                "label": meta[tag]["label"],
                "unit": meta[tag]["unit"],
                "severity": "critique" if s["state"] == "anomalie" else "attention",
                "title": title if (tag != "LT-01" or s["flatline"]) else "Niveau du réservoir hors de la prévision",
                "explain": explain if (tag != "LT-01" or s["flatline"]) else _ALERT_TITLES["ZT-G1"][1],
                "since": s["first_out_ts"],
                "observed": s["latest"],
                "predicted": {"q10": s["q10"][-1], "q50": s["q50"][-1], "q90": s["q90"][-1]},
                "points_outside": s["points_outside"],
                "window": s["window"],
                "hypotheses": [i for i, h in enumerate(hyps) if tag in h["sensors"]],
                "proposals": [p["id"] for p in proposals if tag in p["sensors"]],
            }
        )
    out.sort(key=lambda a: (a["severity"] != "critique", -sensors[a["tag"]]["points_outside"]))
    return out


def _sensor_tags(rx: dict[str, Any]) -> list[str]:
    text = f"{rx.get('target', '')} {rx.get('rationale', '')} {rx.get('action_type', '')}".lower()
    tags = []
    if "lt-01" in text or "level" in text or "niveau" in text:
        tags.append("LT-01")
    if "gate" in text or "vanne" in text or "spillway" in text:
        tags.append("ZT-G1")
    if "outflow" in text or "débit" in text or "flow" in text:
        tags.append("FT-01")
    return tags


def _langfuse_url(settings: Settings, trace_id: str) -> str:
    if not trace_id:
        return ""
    base = settings.langfuse_base_url.rstrip("/")
    project = os.getenv("LANGFUSE_PROJECT_ID", "")
    return f"{base}/project/{project}/traces/{trace_id}" if project else f"{base}/trace/{trace_id}"


def _signal_confidence(sensors: dict[str, dict[str, Any]]) -> dict[str, Any]:
    anomalous = [t for t, s in sensors.items() if s["state"] == "anomalie"]
    n = len(anomalous)
    level = 2 if n >= 2 else (1 if n == 1 else 0)
    why = (
        f"{n} capteur(s) sur 3 hors de leur bande normale ({', '.join(anomalous)})" if n else "aucun capteur nettement hors bande"
    )
    return {"level": _level(level), "rank": level, "why": why}


def _model_confidence(bt: dict[str, Any]) -> dict[str, Any]:
    cov = bt.get("coverage_pct")
    if cov is None:
        return {"level": _level(0), "rank": 0, "why": "fiabilité du modèle non mesurée (pas de backtest)"}
    gap = abs(cov - 80.0)
    rank = 2 if gap <= 5 else (1 if gap <= 15 else 0)
    trend = "trop sûr de lui" if cov < 80 else "prudent"
    return {
        "level": _level(rank),
        "rank": rank,
        "why": f"{cov:g} % des vraies valeurs dans la bande à 80 % ({bt['source']}) : modèle {trend}",
    }


def _critic_confidence(report: dict[str, Any]) -> dict[str, Any]:
    verdict = report.get("verdict", "")
    rank = {"pass": 2, "needs_senior": 1}.get(verdict, 0)
    label = {"pass": "validée par le critique", "needs_senior": "le critique demande un senior", "block": "bloquée par le critique"}
    return {"level": _level(rank), "rank": rank, "why": label.get(verdict, "pas de revue du critique")}


def _proposal(rx: dict[str, Any], signal: dict[str, Any], model: dict[str, Any], settings: Settings) -> dict[str, Any]:
    try:
        report = json.loads(rx.get("critic_report") or "{}")
    except json.JSONDecodeError:
        report = {}
    critic = _critic_confidence(report)
    parts = {"signal": signal, "modele": model, "critique": critic}
    weakest = min(parts, key=lambda k: parts[k]["rank"])
    return {
        "id": rx["id"],
        "created_at": rx.get("created_at"),
        "status": rx.get("status"),
        "action_type": rx.get("action_type"),
        "target": rx.get("target"),
        "rationale": rx.get("rationale"),
        "expected_impact": rx.get("expected_impact"),
        "risk_level": rx.get("risk_level"),
        "rollback": rx.get("rollback"),
        "setpoint": rx.get("setpoint"),
        "decided_by": rx.get("decided_by"),
        "decision_note": rx.get("decision_note"),
        "critic": {
            "verdict": report.get("verdict", rx.get("critic_verdict", "")),
            "range_ok": report.get("range_ok"),
            "runbook_conformity": report.get("runbook_conformity"),
            "evidence_grounded": report.get("evidence_grounded"),
            "reversible": report.get("reversible"),
            "llm_judge": report.get("llm_judge"),
            "reasons": report.get("reasons", []),
        },
        "confidence": {"global": parts[weakest]["level"], "weakest": weakest, "parts": parts},
        "sensors": _sensor_tags(rx),
        "trace_url": _langfuse_url(settings, rx.get("langfuse_trace_id") or ""),
        "trace_id": rx.get("langfuse_trace_id") or "",
    }


def build_situation(repo: ClickHouseRepo | None = None, forecaster: Any = None, settings: Settings | None = None) -> dict[str, Any]:
    settings = settings or get_settings()
    repo = repo or ClickHouseRepo(settings)
    repo.ensure_schema()
    values: dict[str, list[float]] = {}
    stamps: dict[str, list[str]] = {}
    for s in SENSORS:
        df = repo.get_series(s["series"], limit=400)
        if len(df) < 48 + WINDOW:
            return {"empty": True, "hint": "Pas encore de données barrage : lancez la démo (seed + attaque + agents)."}
        values[s["tag"]] = df["value"].astype(float).tolist()
        stamps[s["tag"]] = [str(t)[:16] for t in df["ts"]]

    if forecaster is None:
        from ahead_of_time_starter.forecaster import TimestralService

        forecaster = TimestralService()

    key = json.dumps({t: [len(v), v[-1]] for t, v in values.items()})
    if _cache.get("key") != key:
        analysed = {t: _sensor_analysis(v, forecaster, stamps[t]) for t, v in values.items()}
        _cache.update(key=key, sensors=analysed, backtest=_backtest_coverage(values, forecaster))
    sensors_an = _cache["sensors"]
    backtest = _cache["backtest"]

    signal = _signal_confidence(sensors_an)
    model = _model_confidence(backtest)
    rxs = [r for r in repo.list_prescriptions() if r.get("series_id") == "dam-incident"]
    proposals = [_proposal(r, signal, model, settings) for r in rxs[:6]]

    hyps = _hypotheses(sensors_an)
    alerts = _alerts(sensors_an, hyps, proposals)
    n_anom = sum(1 for s in sensors_an.values() if s["state"] == "anomalie")
    status = "attaque probable" if n_anom >= 2 else ("suspect" if n_anom == 1 else "normal")
    sensors = [{**meta, **sensors_an[meta["tag"]]} for meta in SENSORS]
    return {
        "empty": False,
        "site": "Barrage de démonstration (données synthétiques)",
        "status": status,
        "window_hours": WINDOW,
        "sensors": sensors,
        "hypotheses": hyps,
        "alerts": alerts,
        "backtest": backtest,
        "proposals": proposals,
        "model_id": next(iter(sensors_an.values()))["model_id"],
        "mistral_model": settings.mistral_model,
        "clickhouse_mode": settings.clickhouse_mode,
    }


def reset_cache() -> None:
    _cache.clear()


def load_attack_backtest() -> dict[str, Any] | None:
    """Eliott's attack backtest on HAI test1 (never seen), read from the repo until it lands in ClickHouse."""
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "amont" / "results" / "backtest_results.json"
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        model_id = "mistralai/Timestral-28M" if "mistralai/Timestral-28M" in d["models"] else next(iter(d["models"]))
        m = d["models"][model_id]
        rule = next(r for r in m["rules"] if r["id"] == m["recommended_rule_id"])
        missed = [
            {"episode": e["episode"], "start_ts": e["start_ts"], "duration_s": e.get("duration_s"), "top_sensor": e.get("top_sensor")}
            for e in m.get("recommended_rule_episodes", [])
            if not e.get("detected")
        ]
        return {
            "model_id": model_id,
            "split": d["config"].get("evaluation_split", "test1"),
            "rule": rule["rule"],
            "detected": rule["episodes_detected"],
            "total": rule["episodes_total"],
            "median_delay_s": rule["median_delay_s"],
            "false_wakeups": rule["wakeups_false_alarm"],
            "coverage_80_pct": m["forecast_quality_normal"]["median_coverage_80_pct"],
            "missed": missed,
            "source": "projects/amont/results/backtest_results.json (pas encore dans ClickHouse)",
        }
    except Exception:
        return None
