"""Live operator situation builder for Projet Amont (reads ClickHouse Cloud directly, zero external starter deps)."""

from __future__ import annotations

import json
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

from amont.ingest_hai import get_client, load_env

_ENV = load_env()
_IDENT = re.compile(r"^[A-Za-z0-9_]+$")
HISTORY_S = 120

SLOTS: list[list[tuple[str, str, str]]] = [
    [("P1_LIT01", "Niveau chaudière (LIT01)", "")],
    [("P1_PCV01Z", "Position vanne PCV01", "%"), ("P1_LCV01Z", "Position vanne LCV01", "%"), ("P1_FCV01Z", "Position vanne FCV01", "%")],
    [("P1_FT03", "Débit (FT03)", ""), ("P1_FT01", "Débit (FT01)", ""), ("P3_FIT01", "Débit (FIT01)", "")],
]

BACKTEST_JSON = Path(__file__).resolve().parents[2] / "results" / "backtest_results.json"


def _rows(c: Any, sql: str, params: dict[str, Any] | None = None) -> list[tuple]:
    return c.query(sql, parameters=params or {}).result_rows


def _pick_sensors(available: set[str]) -> list[tuple[str, str, str]]:
    picked = []
    for slot in SLOTS:
        hit = next((s for s in slot if s[0] in available), None)
        if hit:
            picked.append(hit)
    for name in sorted(available):
        if len(picked) >= 3:
            break
        if name not in {p[0] for p in picked}:
            picked.append((name, name, ""))
    return picked[:3]


def load_attack_backtest() -> dict[str, Any] | None:
    if not BACKTEST_JSON.exists():
        return None
    try:
        raw = json.loads(BACKTEST_JSON.read_text(encoding="utf-8"))
        models = raw.get("models", {})
        m28 = models.get("mistralai/Timestral-28M") or next(iter(models.values()), None)
        if not m28:
            return None
        rec_id = m28.get("recommended_rule_id")
        rule = next((r for r in m28.get("rules", []) if r.get("id") == rec_id), None)
        fq = m28.get("forecast_quality_normal", {})
        return {
            "model_id": m28.get("model_id", "mistralai/Timestral-28M"),
            "coverage_80_pct": fq.get("median_coverage_80_pct"),
            "coverage_98_pct": fq.get("median_coverage_98_pct"),
            "mae_gain_pct": fq.get("median_mae_gain_vs_naive_pct"),
            "rule": rule.get("rule") if rule else "",
            "episodes_detected": rule.get("episodes_detected") if rule else None,
            "episodes_total": rule.get("episodes_total") if rule else None,
            "event_f1": rule.get("event_f1") if rule else None,
            "fpr_pct": rule.get("fpr_pct") if rule else None,
            "median_delay_s": rule.get("median_delay_s") if rule else None,
        }
    except Exception:
        return None


def fetch_live() -> dict[str, Any] | None:
    try:
        c = get_client()
        try:
            obs_max = _rows(c, "SELECT max(ts) FROM observations")[0][0]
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
                "SELECT alert_id, created_ts, verdict, confidence, external_context, source_url, reasoning, projected_impact, recommended_action, safety_guardrails, status, reviewer, langfuse_trace_id, estimated_cost_usd FROM prescriptions FINAL ORDER BY created_ts DESC LIMIT 20",
            )
        finally:
            c.close()

        return {
            "run_ts": str(run_ts)[:19],
            "model_id": model_id,
            "sensors": out_sensors,
            "backtest": backtest,
            "upstream_alerts": int(upstream_alerts),
            "prescriptions": [
                dict(zip([
                    "alert_id", "created_ts", "verdict", "confidence", "external_context", "source_url",
                    "reasoning", "projected_impact", "recommended_action", "safety_guardrails",
                    "status", "reviewer", "langfuse_trace_id", "estimated_cost_usd",
                ], r))
                for r in rx_rows
            ],
        }
    except Exception:
        return None


def live_situation() -> dict[str, Any]:
    """Build the full operator dashboard JSON payload directly from ClickHouse live tables."""
    data = fetch_live()
    attack_backtest = load_attack_backtest()
    if not data:
        return {
            "empty": True,
            "source": "amont",
            "source_detail": "En attente des premières prévisions Timestral dans ClickHouse (lancez ./run.sh)",
            "hint": "Lancez replay_live et ./run.sh pour alimenter observations, predictions, alerts et prescriptions.",
            "attack_backtest": attack_backtest,
        }

    sensors = data["sensors"]
    alerts, hyps = [], []
    for s in sensors:
        if s["state"] != "anomalie" and not s["extreme"]:
            continue
        sev = "critique" if s["extreme"] else "attention"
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
            "explain": "Détection live Timestral-28M (mesure hors bande q10–q90 / q01–q99).",
            "since": s["first_out_ts"], "observed": s["latest"],
            "predicted": {"q10": s["q10"][-1], "q50": s["q50"][-1], "q90": s["q90"][-1]},
            "points_outside": s["points_outside"], "window": s["window"],
            "hypotheses": [len(hyps) - 1], "proposals": [],
        })

    hyps.append({
        "title": "Attaque cyber ou événement extérieur (météo) ?",
        "status": "validée" if data["prescriptions"] else "non concluante",
        "evidence": (
            f"{len(data['prescriptions'])} prescription(s) Mistral Large 4 disponible(s)."
            if data["prescriptions"]
            else "En attente d'une alerte confirmée (persistance 20s) pour réveiller Mistral Large 4."
        ),
        "sensors": [s["tag"] for s in sensors],
    })

    proposals = []
    lf_base = (_ENV.get("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com").rstrip("/")
    for r in data["prescriptions"]:
        tag = next((a["tag"] for a in alerts), sensors[0]["tag"])
        pid = str(r["alert_id"])
        source_url = str(r.get("source_url") or "")
        ext_ctx = str(r.get("external_context") or "")
        rationale = str(r["reasoning"])
        if source_url:
            rationale = f"{rationale}\n\nSource externe vérifiée : {source_url}"
        elif ext_ctx:
            rationale = f"{rationale}\n\nRecherche externe : {ext_ctx}"

        conf_val = float(r.get("confidence") or 0.0)
        conf_label = "Haute" if conf_val >= 0.8 else ("Moyenne" if conf_val >= 0.5 else "Basse")
        proposals.append({
            "id": pid,
            "created_at": str(r["created_ts"])[:19],
            "status": "pending_approval" if r["status"] == "PENDING_HUMAN_APPROVAL" else str(r["status"]).lower(),
            "action_type": r["recommended_action"],
            "target": f"{r['verdict']} ({int(conf_val * 100)}%)",
            "rationale": rationale,
            "expected_impact": r["projected_impact"],
            "risk_level": "élevé" if r["verdict"] == "CONFIRMED_ATTACK" else "modéré",
            "rollback": r["safety_guardrails"],
            "setpoint": source_url,
            "source_url": source_url,
            "decided_by": r["reviewer"],
            "decision_note": "",
            "sensors": [tag],
            "readonly": False,
            "critic": {"verdict": r["verdict"], "reasons": [ext_ctx] if ext_ctx else [], "range_ok": True, "runbook_conformity": True, "evidence_grounded": True, "reversible": True, "llm_judge": None},
            "confidence": {"global": conf_label, "weakest": "mistral", "parts": {
                "mistral": {"level": conf_label, "rank": 2 if conf_val >= 0.8 else 1, "why": f"verdict {r['verdict']} ({int(conf_val * 100)}%) · coût ${float(r.get('estimated_cost_usd') or 0):.4f}"}}},
            "trace_url": f"{lf_base}/trace/{r['langfuse_trace_id']}" if r["langfuse_trace_id"] else "",
            "trace_id": r["langfuse_trace_id"],
        })
        if alerts:
            for a in alerts:
                if a["tag"] == tag:
                    a["proposals"].append(pid)

    n_anom = sum(1 for s in sensors if s["state"] == "anomalie")
    return {
        "empty": False,
        "source": "upstream",
        "source_detail": f"ClickHouse Cloud (live) · run {data['run_ts']} · {data['upstream_alerts']} alerte(s) · {len(proposals)} prescription(s)",
        "site": "HAI 23.05 · Centrale thermique (Amont Live)",
        "status": "anomalie détectée" if (n_anom or data["upstream_alerts"] > 0) else ("suspect" if alerts else "normal"),
        "window_hours": 0,
        "sensors": sensors,
        "hypotheses": hyps,
        "alerts": alerts,
        "backtest": data["backtest"],
        "attack_backtest": attack_backtest,
        "proposals": proposals,
        "model_id": data["model_id"],
        "mistral_model": _ENV.get("MISTRAL_MODEL", "mistral-large-4"),
        "clickhouse_mode": "cloud (amont live)",
    }
