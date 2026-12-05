"""Live operator data from the upstream ClickHouse Cloud tables (Eliott's pipeline), read as agent_ro.

Tables (see /mnt/project-files/plans/contrat-donnees-ux.md):
  predictions(run_ts, target_ts, sensor, model_id, q01..q99)   Timestral-28M, one run every 10 s
  observations(ts, label, split, <86 HAI sensors as columns>)  1 Hz
  prescriptions(alert_id, version, verdict, confidence, reasoning, ..., langfuse_trace_id)  ReplacingMergeTree
  alerts(...)  only test rows so far: NOT shown as real alerts.

Alerts here are DERIVED from predictions x observations (measure outside q10-q90), and say so.
Returns None when the live tables are unreachable or empty, so the caller falls back to fixtures.
"""

from __future__ import annotations

import os
import re
from datetime import timedelta
from typing import Any

from ahead_of_time_starter.config import Settings, get_settings

# Display slots of the synoptic: level, gate, flow (first sensor found in predictions wins).
SLOTS: list[list[tuple[str, str, str]]] = [
    [("P1_LIT01", "Niveau réservoir (LIT01)", "")],
    [("P1_PCV01Z", "Position vanne PCV01", "%"), ("P1_LCV01Z", "Position vanne LCV01", "%"), ("P1_FCV01Z", "Position vanne FCV01", "%")],
    [("P1_FT03", "Débit (FT03)", ""), ("P1_FT01", "Débit (FT01)", ""), ("P3_FIT01", "Débit (FIT01)", "")],
]
HISTORY_S = 120
_IDENT = re.compile(r"^[A-Za-z0-9_]+$")


def _client(settings: Settings) -> Any:
    import clickhouse_connect

    user = settings.agent_clickhouse_user or settings.clickhouse_user
    password = settings.agent_clickhouse_password or settings.clickhouse_password
    if not (settings.clickhouse_host and user):
        return None
    return clickhouse_connect.get_client(
        host=settings.clickhouse_host,
        port=int(os.getenv("CLICKHOUSE_PORT", "443")),
        username=user,
        password=password,
        database=settings.clickhouse_database,
        secure=settings.clickhouse_secure,
        connect_timeout=5,
        send_receive_timeout=15,
        settings={"readonly": 2},
    )


def _rows(c: Any, sql: str, params: dict[str, Any] | None = None) -> list[tuple]:
    return c.query(sql, parameters=params or {}).result_rows


def _pick_sensors(available: set[str]) -> list[tuple[str, str, str]]:
    picked = []
    for slot in SLOTS:
        hit = next((s for s in slot if s[0] in available), None)
        if hit:
            picked.append(hit)
    for name in sorted(available):  # fill up to 3 if a slot is missing
        if len(picked) >= 3:
            break
        if name not in {p[0] for p in picked}:
            picked.append((name, name, ""))
    return picked[:3]


def fetch_live(settings: Settings | None = None) -> dict[str, Any] | None:
    settings = settings or get_settings()
    try:
        c = _client(settings)
        if c is None:
            return None
        obs_max = _rows(c, "SELECT max(ts) FROM observations")[0][0]
        # Latest run with the most targets already observed (targets are +10..+60 s ahead).
        run = _rows(
            c,
            "SELECT run_ts FROM predictions GROUP BY run_ts HAVING min(target_ts) <= {m:DateTime} "
            "ORDER BY countIf(target_ts <= {m:DateTime}) DESC, run_ts DESC LIMIT 1",
            {"m": obs_max},
        )
        if not run:
            return None
        run_ts = run[0][0]
        available = {r[0] for r in _rows(c, "SELECT DISTINCT sensor FROM predictions WHERE run_ts = {r:DateTime}", {"r": run_ts})}
        sensors = [s for s in _pick_sensors(available) if _IDENT.match(s[0])]
        if not sensors:
            return None
        model_id = _rows(c, "SELECT any(model_id) FROM predictions WHERE run_ts = {r:DateTime}", {"r": run_ts})[0][0]

        cols = ", ".join(s[0] for s in sensors)
        start = run_ts - timedelta(seconds=HISTORY_S)
        obs = _rows(
            c,
            f"SELECT ts, label, {cols} FROM observations WHERE ts > {{a:DateTime}} AND ts <= {{b:DateTime}} ORDER BY ts",
            {"a": start, "b": min(obs_max, run_ts + timedelta(seconds=70))},
        )
        by_ts = {r[0]: r for r in obs}

        out_sensors, coverage_hits, coverage_n = [], 0, 0
        for i, (name, label, unit) in enumerate(sensors):
            preds = _rows(
                c,
                "SELECT target_ts, q01, q10, q50, q90, q99 FROM predictions WHERE run_ts = {r:DateTime} AND sensor = {s:String} ORDER BY target_ts",
                {"r": run_ts, "s": name},
            )
            hist = [(r[0], float(r[2 + i])) for r in obs if r[0] <= run_ts]
            win = [(p, float(by_ts[p[0]][2 + i])) for p in preds if p[0] in by_ts]
            if len(hist) < 5 or not win:
                return None
            observed = [v for _, v in win]
            q01 = [p[1] for p, _ in win]
            q10 = [p[2] for p, _ in win]
            q50 = [p[3] for p, _ in win]
            q90 = [p[4] for p, _ in win]
            q99 = [p[5] for p, _ in win]
            outside = sum(1 for o, lo, hi in zip(observed, q10, q90) if o < lo or o > hi)
            extreme = any(o < lo or o > hi for o, lo, hi in zip(observed, q01, q99))
            worst = max([((lo - o) if o < lo else (o - hi)) / max(hi - lo, 1e-9) for o, lo, hi in zip(observed, q10, q90) if o < lo or o > hi] or [0.0])
            first = next((i2 for i2, (o, lo, hi) in enumerate(zip(observed, q10, q90)) if o < lo or o > hi), None)
            spread = max(observed) - min(observed)
            anomalous = outside >= max(1, len(observed) // 2)
            state = "anomalie" if anomalous else ("suspect" if outside else "normal")
            ts_win = [str(p[0])[:19] for p, _ in win]
            out_sensors.append(
                {
                    "tag": name, "series": name, "label": label, "unit": unit,
                    "history": [round(v, 4) for _, v in hist][-60:], "ts_history": [str(t)[:19] for t, _ in hist][-60:],
                    "observed": [round(v, 4) for v in observed], "ts_window": ts_win,
                    "q10": q10, "q50": q50, "q90": q90, "q01": q01, "q99": q99,
                    "points_outside": outside, "window": len(observed), "worst_band_widths": round(worst, 1),
                    "flatline": len(observed) >= 4 and spread == 0.0, "spread": round(spread, 4),
                    "latest": round(observed[-1], 3), "state": state, "extreme": extreme,
                    "first_out_ts": ts_win[first] if first is not None else None, "model_id": model_id,
                }
            )

        # Live coverage of the q10-q90 band over the recent runs (all predicted sensors we show).
        names = [s[0] for s in sensors]
        rec = _rows(
            c,
            "SELECT sensor, target_ts, q10, q90 FROM predictions WHERE run_ts >= {r:DateTime} - INTERVAL 1 HOUR AND target_ts <= {m:DateTime} AND sensor IN {n:Array(String)}",
            {"r": run_ts, "m": obs_max, "n": names},
        )
        if rec:
            tmin = min(r[1] for r in rec)
            obs_all = {r[0]: r for r in _rows(c, f"SELECT ts, label, {cols} FROM observations WHERE ts >= {{a:DateTime}} AND ts <= {{b:DateTime}}", {"a": tmin, "b": min(obs_max, run_ts + timedelta(seconds=70))})}
            idx = {n: 2 + k for k, n in enumerate(names)}
            for sensor, t, lo, hi in rec:
                row = obs_all.get(t)
                if row is not None:
                    coverage_n += 1
                    coverage_hits += int(lo <= row[idx[sensor]] <= hi)
        backtest = (
            {"coverage_pct": round(100 * coverage_hits / coverage_n, 1), "source": f"prévisions live vs mesures, {coverage_n} points, dernière heure"}
            if coverage_n
            else {"coverage_pct": None, "source": "pas encore de mesures pour les prévisions live"}
        )
        upstream_alerts = _rows(c, "SELECT count() FROM alerts")[0][0]
        rx_rows = _rows(
            c,
            "SELECT alert_id, created_ts, verdict, confidence, reasoning, projected_impact, recommended_action, safety_guardrails, status, reviewer, langfuse_trace_id, estimated_cost_usd FROM prescriptions FINAL ORDER BY created_ts DESC LIMIT 20",
        )
        c.close()
        return {
            "run_ts": str(run_ts)[:19],
            "model_id": model_id,
            "sensors": out_sensors,
            "backtest": backtest,
            "upstream_alerts": int(upstream_alerts),
            "prescriptions": [
                dict(zip(["alert_id", "created_ts", "verdict", "confidence", "reasoning", "projected_impact", "recommended_action",
                          "safety_guardrails", "status", "reviewer", "langfuse_trace_id", "estimated_cost_usd"], r))
                for r in rx_rows
            ],
        }
    except Exception as exc:  # unreachable, reset or schema change: caller falls back to fixtures
        if os.getenv("OPERATOR_LIVE_DEBUG"):
            raise
        _last_error["msg"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return None


_last_error: dict[str, str] = {}


def live_situation(settings: Settings | None = None, fetch: Any = fetch_live) -> dict[str, Any] | None:
    """Situation JSON in the same shape as operator_view.build_situation, from upstream live data."""
    settings = settings or get_settings()
    data = fetch(settings)
    if not data:
        return None
    sensors = data["sensors"]
    alerts, hyps = [], []
    for s in sensors:
        if s["state"] != "anomalie" and not s["extreme"]:
            continue  # ISA-18.2: no nuisance alarm for a single point just outside q10-q90
        sev = "critique" if s["extreme"] else "attention"  # P1 only beyond q01-q99
        hyps.append({
            "title": f"{s['label']} : la mesure sort de la prévision",
            "status": "validée" if s["state"] == "anomalie" else "non concluante",
            "evidence": f"{s['points_outside']}/{s['window']} prévisions Timestral (run {data['run_ts']}) ne contiennent pas la mesure"
                        + (", dont au moins une hors q01–q99." if s["extreme"] else "."),
            "sensors": [s["tag"]],
        })
        alerts.append({
            "id": f"AL-{s['tag']}", "tag": s["tag"], "label": s["label"], "unit": s["unit"], "severity": sev,
            "title": f"{s['label']} hors de la prévision",
            "explain": "Alerte calculée à l'écran à partir des tables predictions et observations (mesure hors bande q10–q90). "
                       "La table alerts de l'upstream ne contient que des lignes de test : elle n'est pas affichée.",
            "since": s["first_out_ts"], "observed": s["latest"],
            "predicted": {"q10": s["q10"][-1], "q50": s["q50"][-1], "q90": s["q90"][-1]},
            "points_outside": s["points_outside"], "window": s["window"],
            "hypotheses": [len(hyps) - 1], "proposals": [],
        })
    hyps.append({
        "title": "Attaque ou événement extérieur (météo) ?",
        "status": "non concluante",
        "evidence": "À trancher par l'agent Mistral de l'upstream : " + (
            f"{len(data['prescriptions'])} prescription(s) disponible(s)." if data["prescriptions"] else "aucune prescription upstream pour l'instant."),
        "sensors": [s["tag"] for s in sensors],
    })
    proposals = []
    base = settings.langfuse_base_url.rstrip("/")
    for r in data["prescriptions"]:
        tag = next((a["tag"] for a in alerts), sensors[0]["tag"])
        pid = f"up-{r['alert_id']}"
        proposals.append({
            "id": pid, "created_at": str(r["created_ts"])[:19], "status": "pending_approval" if r["status"] == "PENDING_HUMAN_APPROVAL" else str(r["status"]).lower(),
            "action_type": r["recommended_action"], "target": f"verdict {r['verdict']}", "rationale": r["reasoning"],
            "expected_impact": r["projected_impact"], "risk_level": "n/a", "rollback": r["safety_guardrails"], "setpoint": "",
            "decided_by": r["reviewer"], "decision_note": "", "sensors": [tag], "readonly": True,
            "critic": {"verdict": "", "reasons": [], "range_ok": None, "runbook_conformity": None, "evidence_grounded": None, "reversible": None, "llm_judge": None},
            "confidence": {"global": "Basse", "weakest": "critique", "parts": {
                "critique": {"level": "Basse", "rank": 0, "why": "pas encore de critique sur les prescriptions upstream"}}},
            "trace_url": f"{base}/trace/{r['langfuse_trace_id']}" if r["langfuse_trace_id"] else "", "trace_id": r["langfuse_trace_id"],
        })
        for a in alerts:
            if a["tag"] == tag:
                a["proposals"].append(pid)
    n_anom = sum(1 for s in sensors if s["state"] == "anomalie")
    return {
        "empty": False,
        "source": "upstream",
        "source_detail": f"ClickHouse Cloud (agent_ro, lecture seule) · run {data['run_ts']} · {data['upstream_alerts']} alerte(s) de test upstream ignorée(s)",
        "site": "HAI 23.05 · centrale hydro (prévisions live)",
        "status": "anomalie détectée" if n_anom else ("suspect" if alerts else "normal"),
        "window_hours": 0,
        "sensors": sensors,
        "hypotheses": hyps,
        "alerts": alerts,
        "backtest": data["backtest"],
        "proposals": proposals,
        "model_id": data["model_id"],
        "mistral_model": settings.mistral_model,
        "clickhouse_mode": "cloud (upstream)",
    }
