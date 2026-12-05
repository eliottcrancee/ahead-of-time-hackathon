"""FastAPI service + lightweight interactive HITL dashboard for Ahead of Time."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ahead_of_time_starter.agent import ForecastPrescribeAgent
from ahead_of_time_starter.config import get_settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService
from ahead_of_time_starter.observability import flush_traces, langfuse_status, post_score
from ahead_of_time_starter.operator_view import build_situation, load_attack_backtest, reset_cache

app = FastAPI(
    title="Ahead of Time — Forecast, then Prescribe",
    version="0.1.0",
    telemetry={"tracing": False, "logs": False, "metrics": False},
)


class ForecastRequest(BaseModel):
    series_id: str
    horizon: int = Field(default=24, ge=1, le=256)


class BacktestRequest(BaseModel):
    series_id: str
    horizon: int = Field(default=24, ge=4, le=128)
    n_windows: int = Field(default=3, ge=1, le=10)


class PrescribeRequest(BaseModel):
    series_id: str
    horizon: int = Field(default=24, ge=1, le=256)
    goal: str = "Prevent SLA breaches, thermal spikes, or capacity overload while minimizing cost."


class DecisionRequest(BaseModel):
    approve: bool
    reviewer: str = "operator"
    note: str = ""
    senior: bool = False


@app.get("/api/health")
def health() -> dict[str, Any]:
    s = get_settings()
    return {
        "status": "ok",
        "clickhouse_mode": s.clickhouse_mode,
        "timestral_model": s.timestral_model,
        "mistral_model": s.mistral_model,
        "mistral_key_set": bool(s.mistral_api_key),
        "langfuse": langfuse_status(),
    }


@app.post("/api/seed")
def seed(force: bool = False) -> dict[str, Any]:
    repo = ClickHouseRepo()
    return repo.seed_demo_data(force=force)


@app.get("/api/series")
def list_series() -> list[dict[str, Any]]:
    repo = ClickHouseRepo()
    repo.seed_demo_data(force=False)
    return repo.list_series()


@app.post("/api/forecast")
def forecast(req: ForecastRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    df = repo.get_series(req.series_id)
    if df.empty:
        raise HTTPException(status_code=404, detail=f"Series {req.series_id!r} not found")
    svc = TimestralService()
    res = svc.forecast(df["value"].astype(float).tolist(), horizon=req.horizon).to_dict()
    flush_traces()
    return {"series_id": req.series_id, "recent_24": [round(float(x), 3) for x in df["value"].tail(24)], **res}


@app.post("/api/backtest")
def backtest(req: BacktestRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    df = repo.get_series(req.series_id)
    if df.empty:
        raise HTTPException(status_code=404, detail=f"Series {req.series_id!r} not found")
    svc = TimestralService()
    try:
        res = svc.backtest(df["value"].astype(float).tolist(), horizon=req.horizon, n_windows=req.n_windows)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    flush_traces()
    return {"series_id": req.series_id, **res}


@app.post("/api/prescribe")
def prescribe(req: PrescribeRequest) -> dict[str, Any]:
    agent = ForecastPrescribeAgent()
    try:
        res = agent.run(series_id=req.series_id, horizon=req.horizon, goal=req.goal)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        flush_traces()
    return res


@app.get("/api/approvals")
def approvals(status: str | None = None) -> list[dict[str, Any]]:
    repo = ClickHouseRepo()
    return repo.list_prescriptions(status=status)


@app.post("/api/approvals/{prescription_id}/decide")
def decide(prescription_id: str, req: DecisionRequest) -> dict[str, Any]:
    agent = ForecastPrescribeAgent()
    try:
        res = agent.decide(
            prescription_id=prescription_id,
            approve=req.approve,
            reviewer=req.reviewer,
            note=req.note,
            senior=req.senior,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        flush_traces()
    return res


class EscalateRequest(BaseModel):
    reviewer: str = "operator"
    note: str = ""


@app.get("/api/operator/situation")
def operator_situation(source: str = "auto") -> dict[str, Any]:
    """Operator screen JSON. auto = upstream live tables first (operator_live.py), local fixtures as fallback."""
    from ahead_of_time_starter.operator_live import live_situation

    if source in ("auto", "upstream"):
        live = live_situation()
        if live is not None:
            live["attack_backtest"] = load_attack_backtest()
            return live
    sit = build_situation()
    sit["source"] = "fixtures"
    sit["attack_backtest"] = load_attack_backtest()
    sit["source_detail"] = (
        "données locales de démo (barrage simulé)"
        + (" · upstream indisponible ou vide" if source in ("auto", "upstream") else "")
    )
    return sit


@app.post("/api/operator/demo")
def operator_demo(adversarial: bool = True) -> dict[str, Any]:
    """Demo bootstrap: normal dam history -> injected attack -> read-only agents -> critic -> HITL queue."""
    from ahead_of_time_starter.incident import DamIncidentPipeline, inject_incident, seed_dam

    repo = ClickHouseRepo()
    seed_dam(repo)
    inject_incident(repo)
    reset_cache()
    try:
        res = DamIncidentPipeline(repo=repo).run(adversarial=adversarial)
    finally:
        flush_traces()
    return {"trace_id": res["trace_id"], "queued": len(res["prescriptions"]), "drafter_source": res["drafter_source"]}


@app.post("/api/approvals/{prescription_id}/escalate")
def escalate(prescription_id: str, req: EscalateRequest) -> dict[str, Any]:
    """Escalate to a senior: status stays pending, the escalation lands on the same Langfuse trace."""
    repo = ClickHouseRepo()
    rx = repo.get_prescription(prescription_id)
    if rx is None:
        raise HTTPException(status_code=404, detail=f"Prescription {prescription_id!r} not found")
    post_score(
        name="human_escalation",
        value=1.0,
        data_type="BOOLEAN",
        trace_id=rx.get("langfuse_trace_id") or "",
        observation_id=rx.get("critic_observation_id") or "",
        comment=f"{req.reviewer}: {req.note or 'escalated to senior operator'}",
    )
    flush_traces()
    return {"id": prescription_id, "status": rx["status"], "escalated": True}


@app.get("/operator", response_class=HTMLResponse)
def operator_screen() -> str:
    return (Path(__file__).parent / "operator.html").read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
def dashboard() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Ahead of Time — Forecast, then Prescribe</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background:#0b0f17; color:#e6edf3; margin:0; padding:24px; }
    .wrap { max-width:1050px; margin:0 auto; }
    h1 { margin:0 0 6px; font-size:24px; }
    .sub { color:#8b949e; margin-bottom:20px; }
    .row { display:flex; gap:12px; flex-wrap:wrap; margin-bottom:16px; align-items:center; }
    select, input, button { background:#161b22; color:#e6edf3; border:1px solid #30363d; border-radius:8px; padding:8px 12px; font-size:14px; }
    button { cursor:pointer; background:#238636; border-color:#2ea043; font-weight:600; }
    button.secondary { background:#1f6feb; border-color:#388bfd; }
    button.danger { background:#da3633; border-color:#f85149; }
    .card { background:#161b22; border:1px solid #30363d; border-radius:12px; padding:16px; margin-bottom:16px; }
    .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; background:#30363d; }
    .pending_approval { background:#9e6a03; color:#fff; }
    .executed { background:#238636; color:#fff; }
    .rejected { background:#da3633; color:#fff; }
    pre { white-space:pre-wrap; background:#0d1117; padding:12px; border-radius:8px; font-size:12px; overflow:auto; }
    svg { width:100%; height:220px; background:#0d1117; border-radius:8px; }
  </style>
</head>
<body>
<div class="wrap">
  <h1>Ahead of Time — Forecast, then Prescribe</h1>
  <div class="sub">ClickHouse + Timestral + Mistral Large 4 + Langfuse + Human-in-the-Loop Gate</div>
  <div class="row">
    <select id="series"></select>
    <input id="horizon" type="number" value="24" min="4" max="128" style="width:80px" />
    <button class="secondary" onclick="runBacktest()">Run Unseen Backtest</button>
    <button onclick="runPrescribe()">Forecast &amp; Prescribe</button>
  </div>
  <div id="chartCard" class="card" style="display:none">
    <h3>Timestral Probabilistic Forecast (q10 / q50 / q90)</h3>
    <svg id="chart" viewBox="0 0 800 220"></svg>
    <p id="summary"></p>
  </div>
  <div id="backtestCard" class="card" style="display:none">
    <h3>Unseen-Data Rolling Backtest</h3>
    <pre id="backtestOut"></pre>
  </div>
  <div class="card">
    <h3>Human-in-the-Loop Approval Queue</h3>
    <div id="approvals">Loading...</div>
  </div>
</div>
<script>
async function init() {
  const s = await (await fetch('/api/series')).json();
  const sel = document.getElementById('series');
  sel.innerHTML = s.map(x => `<option value="${x.series_id}">${x.series_id} (${x.latest_value} ${x.unit})</option>`).join('');
  loadApprovals();
}
function drawChart(recent, fc) {
  const all = [...recent, ...fc.q90, ...fc.q10];
  const min = Math.min(...all), max = Math.max(...all), span = (max - min) || 1;
  const total = recent.length + fc.q50.length;
  const x = i => (i / Math.max(1, total - 1)) * 760 + 20;
  const y = v => 200 - ((v - min) / span) * 180;
  const histPts = recent.map((v, i) => `${x(i)},${y(v)}`).join(' ');
  const medPts = [ `${x(recent.length-1)},${y(recent[recent.length-1])}`, ...fc.q50.map((v, i) => `${x(recent.length+i)},${y(v)}`) ].join(' ');
  const upper = fc.q90.map((v, i) => `${x(recent.length+i)},${y(v)}`);
  const lower = fc.q10.map((v, i) => `${x(recent.length+i)},${y(v)}`).reverse();
  const band = [...upper, ...lower].join(' ');
  document.getElementById('chart').innerHTML = `
    <polygon points="${band}" fill="rgba(56,139,253,0.22)" />
    <polyline points="${histPts}" fill="none" stroke="#8b949e" stroke-width="2" />
    <polyline points="${medPts}" fill="none" stroke="#58a6ff" stroke-width="2.5" />
  `;
}
async function runBacktest() {
  const series_id = document.getElementById('series').value;
  const horizon = Number(document.getElementById('horizon').value);
  const res = await (await fetch('/api/backtest', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({series_id, horizon, n_windows:3})})).json();
  document.getElementById('backtestCard').style.display = 'block';
  document.getElementById('backtestOut').textContent = JSON.stringify({mae:res.mae, rmse:res.rmse, mape_pct:res.mape_pct, coverage_80_pct:res.coverage_80_pct, n_windows:res.n_windows}, null, 2);
}
async function runPrescribe() {
  const series_id = document.getElementById('series').value;
  const horizon = Number(document.getElementById('horizon').value);
  const res = await (await fetch('/api/prescribe', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({series_id, horizon})})).json();
  if (res.detail) { alert(res.detail); return; }
  document.getElementById('chartCard').style.display = 'block';
  document.getElementById('summary').textContent = res.situation_summary;
  drawChart(res.recent_12, res.forecast);
  loadApprovals();
}
async function decide(id, approve) {
  await fetch(`/api/approvals/${id}/decide`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({approve, reviewer:'human-demo'})});
  loadApprovals();
}
async function loadApprovals() {
  const rows = await (await fetch('/api/approvals')).json();
  const el = document.getElementById('approvals');
  if (!rows.length) { el.innerHTML = '<p style="color:#8b949e">No prescriptions yet.</p>'; return; }
  el.innerHTML = rows.map(r => `
    <div class="card" style="margin-bottom:10px">
      <div class="row" style="justify-content:space-between;margin-bottom:6px">
        <strong>${r.action_type} → ${r.target} (${r.series_id})</strong>
        <span class="badge ${r.status}">${r.status}</span>
      </div>
      <div style="font-size:13px;color:#c9d1d9;margin-bottom:6px">${r.rationale}</div>
      <div style="font-size:12px;color:#8b949e;margin-bottom:8px">Impact: ${r.expected_impact} | Risk: ${r.risk_level}</div>
      ${r.status === 'pending_approval' ? `<button onclick="decide('${r.id}', true)">Approve &amp; Execute</button> <button class="danger" onclick="decide('${r.id}', false)">Reject</button>` : `<small style="color:#8b949e">Decided by ${r.decided_by} (${r.decision_note})</small>`}
    </div>
  `).join('');
}
init();
</script>
</body>
</html>"""
