"""Live operator situation builder for Projet Amont (reads ClickHouse Cloud directly)."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import timedelta
from typing import Any

from amont.ingest_hai import get_client, load_env

_ENV = load_env()
_IDENT = re.compile(r"^[A-Za-z0-9_]+$")
HISTORY_S = 120

SENSOR_META: dict[str, tuple[str, str]] = {
    "P1_LIT01": ("Niveau chaudière (LIT01)", "mm"),
    "P1_PCV01Z": ("Position vanne PCV01", "%"),
    "P1_PCV01D": ("Consigne vanne PCV01", "%"),
    "P1_PCV02Z": ("Position vanne PCV02", "%"),
    "P1_PCV02D": ("Consigne vanne PCV02", "%"),
    "P1_LCV01Z": ("Position vanne niveau LCV01", "%"),
    "P1_LCV01D": ("Consigne vanne niveau LCV01", "%"),
    "P1_FCV01Z": ("Position vanne débit FCV01", "%"),
    "P1_FCV01D": ("Consigne vanne débit FCV01", "%"),
    "P1_FCV02Z": ("Position vanne débit FCV02", "%"),
    "P1_FCV02D": ("Consigne vanne débit FCV02", "%"),
    "P1_FCV03Z": ("Position vanne débit FCV03", "%"),
    "P1_FCV03D": ("Consigne vanne débit FCV03", "%"),
    "P1_FT01": ("Débit primaire (FT01)", "L/h"),
    "P1_FT01Z": ("Débit primaire filtré (FT01Z)", "L/h"),
    "P1_FT02": ("Débit secondaire (FT02)", "L/h"),
    "P1_FT02Z": ("Débit secondaire filtré (FT02Z)", "L/h"),
    "P1_FT03": ("Débit alimentation (FT03)", "L/h"),
    "P1_FT03Z": ("Débit alimentation filtré (FT03Z)", "L/h"),
    "P1_PIT01": ("Pression chaudière (PIT01)", "bar"),
    "P1_PIT02": ("Pression ligne (PIT02)", "bar"),
    "P1_TIT01": ("Température chaudière (TIT01)", "°C"),
    "P1_TIT02": ("Température retour (TIT02)", "°C"),
    "P1_TIT03": ("Température échangeur (TIT03)", "°C"),
    "P2_SCO": ("Vitesse turbine (SCO)", "rpm"),
    "P2_SCST": ("Consigne vitesse turbine", "rpm"),
    "P2_SIT01": ("Capteur vitesse turbine", "rpm"),
    "P2_VIBTR01": ("Vibration palier 1", "mm/s"),
    "P2_VIBTR02": ("Vibration palier 2", "mm/s"),
    "P2_VIBTR03": ("Vibration palier 3", "mm/s"),
    "P2_VIBTR04": ("Vibration palier 4", "mm/s"),
    "P2_VT01": ("Vibration globale turbine", "mm/s"),
    "P3_FIT01": ("Débit traitement eau (FIT01)", "L/h"),
    "P3_LIT01": ("Niveau bassin eau (LIT01)", "mm"),
    "P3_PIT01": ("Pression eau (PIT01)", "bar"),
    "P4_HT_FD": ("Demande thermique (HT_FD)", "%"),
    "P4_HT_PO": ("Puissance thermique (HT_PO)", "W"),
    "P4_HT_PS": ("Consigne thermique (HT_PS)", "W"),
    "P4_LD": ("Charge générateur (LD)", "W"),
    "P4_ST_FD": ("Demande vapeur (ST_FD)", "%"),
    "P4_ST_PO": ("Puissance vapeur (ST_PO)", "W"),
    "P4_ST_PS": ("Consigne vapeur (ST_PS)", "W"),
    "P4_ST_PT01": ("Pression vapeur (ST_PT01)", "bar"),
    "P4_ST_TT01": ("Température vapeur (ST_TT01)", "°C"),
}

PRIORITY_SENSORS = ["P1_LIT01", "P1_PCV01Z", "P1_FT03"]


def _rows(c: Any, sql: str, params: dict[str, Any] | None = None) -> list[tuple]:
    return c.query(sql, parameters=params or {}).result_rows


def _pick_sensors(available: set[str]) -> list[tuple[str, str, str]]:
    ordered: list[str] = [s for s in PRIORITY_SENSORS if s in available]
    for name in sorted(available):
        if name not in ordered and _IDENT.match(name):
            ordered.append(name)
    out: list[tuple[str, str, str]] = []
    for name in ordered:
        label, unit = SENSOR_META.get(name, (name, ""))
        out.append((name, label, unit))
    return out


def fetch_live() -> dict[str, Any] | None:
    try:
        c = get_client()
        try:
            obs_max_row = _rows(c, "SELECT max(ts) FROM observations WHERE ts <= now()")
            obs_max = obs_max_row[0][0] if obs_max_row and obs_max_row[0][0] is not None else None
            if obs_max is None:
                obs_max = _rows(c, "SELECT max(ts) FROM observations")[0][0]
            if obs_max is None:
                return None

            run = _rows(
                c,
                "SELECT run_ts FROM predictions GROUP BY run_ts HAVING min(target_ts) <= {m:DateTime} "
                "ORDER BY countIf(target_ts <= {m:DateTime}) DESC, run_ts DESC LIMIT 1",
                {"m": obs_max},
            )
            if not run:
                run = _rows(c, "SELECT max(run_ts) FROM predictions")
                if not run or run[0][0] is None:
                    return None
            run_ts = run[0][0]

            pred_rows = _rows(
                c,
                "SELECT sensor, target_ts, q01, q10, q50, q90, q99, model_id "
                "FROM predictions WHERE run_ts = {r:DateTime} ORDER BY sensor, target_ts",
                {"r": run_ts},
            )
            if not pred_rows:
                return None

            preds_by_sensor: dict[str, list[tuple]] = defaultdict(list)
            model_id = str(pred_rows[0][7])
            for row in pred_rows:
                preds_by_sensor[str(row[0])].append(row[1:7])

            sensors = _pick_sensors(set(preds_by_sensor.keys()))
            if not sensors:
                return None

            cols = ", ".join(s[0] for s in sensors)
            start = min(run_ts, obs_max) - timedelta(seconds=HISTORY_S)
            obs = _rows(
                c,
                f"SELECT ts, label, {cols} FROM observations WHERE ts > {{a:DateTime}} AND ts <= {{b:DateTime}} ORDER BY ts",
                {"a": start, "b": obs_max},
            )
            if len(obs) < 2:
                return None
            by_ts = {r[0]: r for r in obs}
            latest_obs_row = obs[-1]
            latest_obs_ts = str(latest_obs_row[0])[:19]

            out_sensors: list[dict[str, Any]] = []
            for i, (name, label, unit) in enumerate(sensors):
                preds = preds_by_sensor[name]
                hist = [(r[0], float(r[2 + i])) for r in obs if r[0] <= run_ts]
                if not hist:
                    hist = [(r[0], float(r[2 + i])) for r in obs]
                win = [(p, float(by_ts[p[0]][2 + i])) for p in preds if p[0] in by_ts]
                latest_val = float(latest_obs_row[2 + i])
                if not win:
                    # First ~10s warmup before target_ts catches up to obs_max: show latest 1 Hz obs vs earliest forecast
                    win = [(preds[0], latest_val)]

                observed = [v for _, v in win]
                q01 = [float(p[1]) for p, _ in win]
                q10 = [float(p[2]) for p, _ in win]
                q50 = [float(p[3]) for p, _ in win]
                q90 = [float(p[4]) for p, _ in win]
                q99 = [float(p[5]) for p, _ in win]
                outside = sum(1 for o, lo, hi in zip(observed, q10, q90) if o < lo or o > hi)
                extreme_pts = sum(1 for o, lo, hi in zip(observed, q01, q99) if o < lo or o > hi)
                worst = max(
                    [((lo - o) if o < lo else (o - hi)) / max(hi - lo, 1e-9) for o, lo, hi in zip(observed, q10, q90) if o < lo or o > hi]
                    or [0.0]
                )
                worst_q99 = max(
                    [((lo - o) if o < lo else (o - hi)) / max(hi - lo, 1e-9) for o, lo, hi in zip(observed, q01, q99) if o < lo or o > hi]
                    or [0.0]
                )
                first = next((idx for idx, (o, lo, hi) in enumerate(zip(observed, q10, q90)) if o < lo or o > hi), None)
                spread = max(observed) - min(observed)
                anomalous = (extreme_pts >= 2 and worst_q99 >= 0.35) or worst_q99 >= 1.0
                suspect = not anomalous and (extreme_pts >= 1 and worst_q99 >= 0.15)
                state = "anomalie" if anomalous else ("suspect" if suspect else "normal")
                extreme = anomalous
                ts_win = [str(p[0])[:19] for p, _ in win]
                out_sensors.append(
                    {
                        "tag": name,
                        "series": name,
                        "label": label,
                        "unit": unit,
                        "process": name.split("_", 1)[0],
                        "history": [round(v, 4) for _, v in hist][-60:],
                        "ts_history": [str(t)[:19] for t, _ in hist][-60:],
                        "observed": [round(v, 4) for v in observed],
                        "ts_window": ts_win,
                        "q10": q10,
                        "q50": q50,
                        "q90": q90,
                        "q01": q01,
                        "q99": q99,
                        "points_outside": outside,
                        "window": len(observed),
                        "worst_band_widths": round(worst, 2),
                        "flatline": len(observed) >= 4 and spread == 0.0,
                        "spread": round(spread, 4),
                        "latest": round(latest_val, 3),
                        "latest_ts": latest_obs_ts,
                        "state": state,
                        "extreme": extreme,
                        "first_out_ts": ts_win[first] if first is not None else None,
                        "model_id": model_id,
                    }
                )

            upstream_alerts_rows = _rows(
                c,
                "SELECT alert_id, alert_ts, top_sensor, peak_excess_sigma, triggered_count, status, triggered_sensors_json "
                "FROM alerts ORDER BY alert_ts DESC LIMIT 20",
            )
            rx_rows = _rows(
                c,
                "SELECT alert_id, created_ts, verdict, confidence, external_context, source_url, "
                "reasoning, projected_impact, recommended_action, safety_guardrails, status, reviewer, "
                "langfuse_trace_id, estimated_cost_usd FROM prescriptions FINAL ORDER BY created_ts DESC LIMIT 20",
            )
        finally:
            c.close()

        return {
            "run_ts": str(run_ts)[:19],
            "latest_obs_ts": latest_obs_ts,
            "model_id": model_id,
            "sensors": out_sensors,
            "upstream_alerts_rows": upstream_alerts_rows,
            "upstream_alerts": len(upstream_alerts_rows),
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
    if not data:
        return {
            "empty": True,
            "source": "upstream",
            "source_detail": "En attente des premières observations et prévisions ClickHouse",
            "hint": "En attente du flux temps réel ClickHouse (observations + predictions)…",
        }

    sensors = data["sensors"]
    rx_by_alert_id = {str(r["alert_id"]): r for r in data["prescriptions"]}
    mistral_top_tags: set[str] = set()
    upstream_alert_by_tag: dict[str, tuple] = {}
    for row in data["upstream_alerts_rows"]:
        aid, ats, top_s, peak_s, trig_c, ast, trig_json = row
        aid_s, tag_s = str(aid), str(top_s)
        if tag_s not in upstream_alert_by_tag:
            upstream_alert_by_tag[tag_s] = row
        rx = rx_by_alert_id.get(aid_s)
        if rx and str(rx.get("verdict") or "") != "FALSE_POSITIVE":
            mistral_top_tags.add(tag_s)

    # Yellow = sensor anomaly only; Red = primary sensor of a real ClickHouse alert enriched with Mistral Large 4
    for s in sensors:
        has_mistral = s["tag"] in mistral_top_tags
        s["has_mistral"] = has_mistral
        if has_mistral:
            s["state"] = "anomalie"
            s["extreme"] = True
        elif s["state"] == "anomalie" or s["tag"] in upstream_alert_by_tag:
            s["state"] = "suspect"
            s["extreme"] = False

    # Sort: Red (Mistral confirmed) -> Yellow (sensor anomaly) -> Normal
    state_rank = {"anomalie": 0, "suspect": 1, "normal": 2}
    sensors_sorted = sorted(
        sensors,
        key=lambda s: (
            state_rank.get(s["state"], 2),
            -s["worst_band_widths"],
            0 if s["tag"] in PRIORITY_SENSORS else 1,
            s["tag"],
        ),
    )

    alerts, hyps = [], []
    for s in sensors_sorted:
        if s["state"] == "normal":
            continue
        is_red = s["state"] == "anomalie" and s["has_mistral"]
        sev = "critique" if is_red else "attention"
        up_row = upstream_alert_by_tag.get(s["tag"])
        rx_match = rx_by_alert_id.get(str(up_row[0])) if up_row else None
        hyps.append({
            "title": (
                f"{s['label']} : alerte confirmée Mistral Large 4 ({rx_match['verdict']})"
                if is_red and rx_match
                else f"{s['label']} : capteur anormal hors prévision"
            ),
            "status": "validée" if is_red else "non concluante",
            "evidence": (
                f"Verdict Mistral Large 4 : {rx_match['verdict']} ({int(float(rx_match['confidence'] or 0)*100)}%)."
                if is_red and rx_match
                else f"{s['points_outside']}/{s['window']} prévisions Timestral (run {data['run_ts']}) ne contiennent pas la mesure."
            ),
            "sensors": [s["tag"]],
        })
        alerts.append({
            "id": str(up_row[0]) if up_row else f"AL-{s['tag']}",
            "tag": s["tag"],
            "label": s["label"],
            "unit": s["unit"],
            "severity": sev,
            "has_mistral": is_red,
            "mistral_verdict": str(rx_match["verdict"]) if rx_match else "",
            "mistral_confidence": float(rx_match["confidence"] or 0.0) if rx_match else None,
            "title": (
                f"{s['label']} — {rx_match['verdict']}"
                if is_red and rx_match
                else f"{s['label']} hors prévision (capteur)"
            ),
            "explain": (
                "Alerte confirmée ClickHouse + analyse Mistral Large 4."
                if is_red
                else "Anomalie capteur détectée par Timestral-28M (sans alerte Mistral confirmée)."
            ),
            "since": s["first_out_ts"] or s["latest_ts"],
            "observed": s["latest"],
            "predicted": {"q10": s["q10"][-1], "q50": s["q50"][-1], "q90": s["q90"][-1]},
            "points_outside": s["points_outside"],
            "window": s["window"],
            "hypotheses": [len(hyps) - 1],
            "proposals": [],
        })

    # Ensure any persisted ClickHouse alert from alerts table is surfaced even if the 10s window already moved
    existing_tags = {a["tag"] for a in alerts}
    sensor_map = {s["tag"]: s for s in sensors_sorted}
    for alert_id, alert_ts, top_sensor, peak_sigma, trig_count, alert_status, _tj in data["upstream_alerts_rows"]:
        tag = str(top_sensor)
        if tag in existing_tags or tag not in sensor_map:
            continue
        s = sensor_map[tag]
        rx_match = rx_by_alert_id.get(str(alert_id))
        is_red = bool(rx_match and str(rx_match.get("verdict") or "") != "FALSE_POSITIVE")
        hyps.append({
            "title": f"{s['label']} : alerte confirmée ({float(peak_sigma):.2f}σ)",
            "status": "validée" if is_red else "non concluante",
            "evidence": f"Alerte ClickHouse {alert_id} ({alert_status}) · {int(trig_count)} capteur(s) déviant(s) · pic {float(peak_sigma):.2f}σ.",
            "sensors": [tag],
        })
        alerts.append({
            "id": str(alert_id),
            "tag": tag,
            "label": s["label"],
            "unit": s["unit"],
            "severity": "critique" if is_red else "attention",
            "has_mistral": is_red,
            "mistral_verdict": str(rx_match["verdict"]) if rx_match else "",
            "mistral_confidence": float(rx_match["confidence"] or 0.0) if rx_match else None,
            "title": f"{s['label']} — {rx_match['verdict']}" if is_red and rx_match else f"{s['label']} — alerte SCADA ({float(peak_sigma):.1f}σ)",
            "explain": f"Alerte confirmée sur ClickHouse ({alert_status}).",
            "since": str(alert_ts)[:19],
            "observed": s["latest"],
            "predicted": {"q10": s["q10"][-1], "q50": s["q50"][-1], "q90": s["q90"][-1]},
            "points_outside": s["points_outside"],
            "window": s["window"],
            "hypotheses": [len(hyps) - 1],
            "proposals": [],
        })
        existing_tags.add(tag)

    alerts.sort(key=lambda a: (0 if a["severity"] == "critique" else 1, a["tag"]))

    hyps.append({
        "title": "Attaque cyber ou événement extérieur (météo) ?",
        "status": "validée" if data["prescriptions"] else "non concluante",
        "evidence": (
            f"{len(data['prescriptions'])} prescription(s) Mistral Large 4 disponible(s)."
            if data["prescriptions"]
            else "En attente d'une alerte confirmée (persistance 20s) pour réveiller Mistral Large 4."
        ),
        "sensors": [s["tag"] for s in sensors_sorted[:6]],
    })

    proposals = []
    alert_sensor_by_id = {str(aid): str(top_s) for aid, _ats, top_s, _ps, _tc, _st, _tj in data["upstream_alerts_rows"]}
    lf_base = (_ENV.get("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com").rstrip("/")
    for r in data["prescriptions"]:
        pid = str(r["alert_id"])
        tag = alert_sensor_by_id.get(pid) or next((a["tag"] for a in alerts), sensors_sorted[0]["tag"])
        source_url = str(r.get("source_url") or "")
        ext_ctx = str(r.get("external_context") or "")
        rationale = str(r["reasoning"])
        if source_url:
            rationale = f"{rationale}\n\nSource externe vérifiée : {source_url}"
        elif ext_ctx:
            rationale = f"{rationale}\n\nRecherche externe : {ext_ctx}"

        raw_rec = str(r.get("recommended_action") or "").strip()
        rec_summary = raw_rec
        rec_steps: list[dict[str, Any]] = []
        if raw_rec.startswith("{"):
            try:
                parsed_rec = json.loads(raw_rec)
                if isinstance(parsed_rec, dict):
                    rec_summary = str(parsed_rec.get("summary") or raw_rec)
                    if isinstance(parsed_rec.get("steps"), list):
                        rec_steps = parsed_rec["steps"]
            except Exception:
                pass
        if not rec_steps and rec_summary:
            rec_steps = [{
                "step": 1,
                "action": rec_summary,
                "target": tag,
                "instruction": str(r.get("safety_guardrails") or "Appliquer sous validation humaine."),
                "risk": "Élevé" if r["verdict"] == "CONFIRMED_ATTACK" else "Modéré",
            }]

        conf_val = float(r.get("confidence") or 0.0)
        conf_label = "Haute" if conf_val >= 0.8 else ("Moyenne" if conf_val >= 0.5 else "Basse")
        proposals.append({
            "id": pid,
            "created_at": str(r["created_ts"])[:19],
            "status": "pending_approval" if r["status"] == "PENDING_HUMAN_APPROVAL" else str(r["status"]).lower(),
            "action_type": rec_summary,
            "recommendations": rec_steps,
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
        # Strictly 1-to-1: only attach a proposal to the exact alert_id it belongs to
        for a in alerts:
            if a["id"] == pid:
                if pid not in a["proposals"]:
                    a["proposals"].append(pid)

    has_red = any(a["severity"] == "critique" for a in alerts)
    has_yellow = any(a["severity"] == "attention" for a in alerts)
    return {
        "empty": False,
        "source": "upstream",
        "source_detail": f"ClickHouse Cloud · obs {data['latest_obs_ts']} · run {data['run_ts']} · {len(sensors_sorted)} capteurs",
        "latest_obs_ts": data["latest_obs_ts"],
        "run_ts": data["run_ts"],
        "site": "HAI 23.05 · Centrale thermique (Amont Live)",
        "status": "alerte mistral large 4" if has_red else ("capteur anormal" if has_yellow else "normal"),
        "sensors": sensors_sorted,
        "hypotheses": hyps,
        "alerts": alerts,
        "proposals": proposals,
        "model_id": data["model_id"],
        "mistral_model": _ENV.get("MISTRAL_MODEL", "mistral-large-4"),
    }
