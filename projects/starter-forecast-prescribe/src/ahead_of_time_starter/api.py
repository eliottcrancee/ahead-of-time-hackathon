"""FastAPI service + interactive multi-agent POC dashboard for Ahead of Time."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ahead_of_time_starter.agent import ForecastPrescribeAgent
from ahead_of_time_starter.config import get_settings
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService
from ahead_of_time_starter.observability import flush_traces, langfuse_status

app = FastAPI(
    title="Ahead of Time — Forecast, then Prescribe",
    version="0.2.0",
    telemetry={"tracing": False, "logs": False, "metrics": False},
)


class ForecastRequest(BaseModel):
    series_id: str
    horizon: int = Field(default=24, ge=1, le=256)


class BacktestRequest(BaseModel):
    series_id: str
    horizon: int = Field(default=24, ge=4, le=128)
    n_windows: int = Field(default=3, ge=1, le=10)


class IncidentRequest(BaseModel):
    series_id: str
    steps: int = Field(default=3, ge=1, le=12)
    sigma_mult: float = Field(default=4.0, ge=1.0, le=12.0)


class PrescribeRequest(BaseModel):
    series_id: str
    horizon: int = Field(default=24, ge=1, le=256)
    goal: str = "Maintain safe normal operations; escalate to physical inspection on out-of-distribution drift."


class DecisionRequest(BaseModel):
    approve: bool
    reviewer: str = "operator"
    note: str = ""


class SqlQueryRequest(BaseModel):
    sql: str = "SELECT * FROM metrics_ts ORDER BY ts DESC LIMIT 50"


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
    try:
        return repo.seed_demo_data(force=force)
    finally:
        repo.close()


@app.post("/api/incident")
def inject_incident(req: IncidentRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    try:
        repo.seed_demo_data(force=False)
        return repo.inject_incident(req.series_id, steps=req.steps, sigma_mult=req.sigma_mult)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        repo.close()


@app.get("/api/series")
def list_series() -> list[dict[str, Any]]:
    repo = ClickHouseRepo()
    try:
        repo.seed_demo_data(force=False)
        return repo.list_series()
    finally:
        repo.close()


@app.get("/api/forecasts")
def list_forecasts(series_id: str | None = None) -> list[dict[str, Any]]:
    repo = ClickHouseRepo()
    try:
        return repo.list_forecasts(series_id=series_id)
    finally:
        repo.close()


@app.post("/api/forecast")
def forecast(req: ForecastRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    try:
        df = repo.get_series(req.series_id)
        if df.empty:
            raise HTTPException(status_code=404, detail=f"Series {req.series_id!r} not found")
        svc = TimestralService()
        vals = df["value"].astype(float).tolist()
        res = svc.forecast(vals, horizon=req.horizon).to_dict()
        anom = svc.score_anomaly(vals, eval_tail=3)
        flush_traces()
        return {"series_id": req.series_id, "recent_24": [round(float(x), 3) for x in vals[-24:]], "anomaly": anom, **res}
    finally:
        repo.close()


@app.post("/api/backtest")
def backtest(req: BacktestRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    try:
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
    finally:
        repo.close()


@app.post("/api/prescribe")
def prescribe(req: PrescribeRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    repo.seed_demo_data(force=False)
    agent = ForecastPrescribeAgent(repo=repo)
    try:
        res = agent.run(series_id=req.series_id, horizon=req.horizon, goal=req.goal)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        flush_traces()
        repo.close()
    return res


@app.get("/api/approvals")
def approvals(status: str | None = None) -> list[dict[str, Any]]:
    repo = ClickHouseRepo()
    try:
        return repo.list_prescriptions(status=status)
    finally:
        repo.close()


@app.post("/api/approvals/{prescription_id}/decide")
def decide(prescription_id: str, req: DecisionRequest) -> dict[str, Any]:
    repo = ClickHouseRepo()
    agent = ForecastPrescribeAgent(repo=repo)
    try:
        res = agent.decide(
            prescription_id=prescription_id,
            approve=req.approve,
            reviewer=req.reviewer,
            note=req.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        flush_traces()
        repo.close()
    return res


@app.post("/api/poc/clickhouse")
def poc_clickhouse() -> dict[str, Any]:
    import time

    repo = ClickHouseRepo()
    try:
        repo.seed_demo_data(force=False)
        sql = (
            "SELECT series_id, count() AS points, round(min(value), 2) AS min_v, "
            "round(max(value), 2) AS max_v, round(argMax(value, ts), 2) AS latest "
            "FROM metrics_ts GROUP BY series_id ORDER BY series_id"
        )
        t0 = time.perf_counter()
        df = repo.query_df(sql)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "role": "Base analytique ultra-rapide : stocke les séries brutes, calcule des agrégats SQL et sauvegarde les forecasts/décisions.",
            "mode": repo.mode,
            "python_code": 'df = repo.query_df(sql)',
            "sql": sql,
            "elapsed_ms": ms,
            "rows": df.to_dict(orient="records"),
        }
    finally:
        repo.close()


@app.post("/api/poc/timestral")
def poc_timestral() -> dict[str, Any]:
    import time
    import numpy as np

    repo = ClickHouseRepo()
    try:
        repo.seed_demo_data(force=False)
        df = repo.get_series("dc-paris-gpu-temp", limit=96)
        values = [round(float(x), 2) for x in df["value"].tolist()]
        load_past = df["covariate_load"].astype(np.float32).to_numpy()
        wknd_past = df["is_weekend"].astype(np.float32).to_numpy()

        horizon = 6
        # Future known covariates over the 6h horizon (e.g. planned schedule + calendar)
        load_future = np.full(horizon, float(load_past[-1]), dtype=np.float32)
        wknd_future = np.full(horizon, float(wknd_past[-1]), dtype=np.float32)
        known_cov = np.stack(
            [np.concatenate([load_past, load_future]), np.concatenate([wknd_past, wknd_future])],
            axis=0,
        )[None, :, :]  # (B=1, C_known=2, T + H)

        svc = TimestralService()

        t0 = time.perf_counter()
        fc_uni = svc.forecast(values, horizon=horizon)
        ms_uni = round((time.perf_counter() - t0) * 1000, 1)

        t1 = time.perf_counter()
        fc_cov = svc.forecast(values, horizon=horizon, known_covariates=known_cov)
        ms_cov = round((time.perf_counter() - t1) * 1000, 1)

        return {
            "role": "Modèle de fondation séries temporelles (local PyTorch CPU, zéro entraînement) : compare ici prévision univariée vs conditionnée sur known_covariates.",
            "model_id": svc.model_id,
            "python_code": (
                "out = forecaster.forecast(\n"
                "    context,  # (1, 1, T)\n"
                "    prediction_length=6,\n"
                "    known_covariates=known_cov,  # (1, 2, T+6): [covariate_load, is_weekend]\n"
                "    clip_nonnegative=False,\n"
                "    symmetric_averaging=False,\n"
                ")"
            ),
            "input": {
                "target_series": "dc-paris-gpu-temp",
                "context_points": len(values),
                "last_6_values": values[-6:],
                "known_covariates_shape": list(known_cov.shape),
                "known_covariates_names": ["covariate_load", "is_weekend"],
            },
            "univariate": {
                "elapsed_ms": ms_uni,
                "q10": fc_uni.q10,
                "q50": fc_uni.q50,
                "q90": fc_uni.q90,
            },
            "with_known_covariates": {
                "elapsed_ms": ms_cov,
                "q10": fc_cov.q10,
                "q50": fc_cov.q50,
                "q90": fc_cov.q90,
            },
            "q50_delta_cov_minus_uni": [round(a - b, 4) for a, b in zip(fc_cov.q50, fc_uni.q50)],
        }
    finally:
        repo.close()


@app.post("/api/poc/mistral")
def poc_mistral() -> dict[str, Any]:
    import time
    from mistralai.client import Mistral
    from ahead_of_time_starter.agent import _extract_text_content, _extract_usage
    from ahead_of_time_starter.observability import get_trace_info, observe, record_generation

    s = get_settings()
    if not s.mistral_api_key:
        raise HTTPException(status_code=400, detail="MISTRAL_API_KEY not set")

    @observe(name="poc_simple_mistral_call", as_type="generation")
    def _call() -> dict[str, Any]:
        prompt = (
            "Série capteur GPU Paris : dernière valeur 74.2°C. "
            "Timestral prévoit sur 6h : q50=[75.1, 76.0, 77.2], q90=[78.5, 81.2, 84.0]. "
            "En 2 phrases courtes, quelle action recommandes-tu à l'opérateur humain ?"
        )
        t0 = time.perf_counter()
        client = Mistral(api_key=s.mistral_api_key)
        resp = client.chat.complete(
            model=s.mistral_model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
        )
        ms = round((time.perf_counter() - t0) * 1000, 1)
        content = resp.choices[0].message.content
        thinking_text = ""
        if isinstance(content, list):
            for chunk in content:
                if getattr(chunk, "type", None) == "thinking":
                    inner = getattr(chunk, "thinking", [])
                    thinking_text = "".join(getattr(x, "text", str(x)) for x in inner)
        answer_text = _extract_text_content(content)
        usage = _extract_usage(resp)
        record_generation(model=s.mistral_model, input_data=prompt, output_data=answer_text, usage_details=usage)
        return {
            "role": "Cerveau décisionnel : lit les chiffres ClickHouse + quantiles Timestral, raisonne (ThinkChunk) et rédige une recommandation pour validation humaine.",
            "model": s.mistral_model,
            "python_code": 'resp = Mistral(api_key=...).chat.complete(model="mistral-large-4", messages=[...])',
            "prompt": prompt,
            "thinking_preview": thinking_text[:500] + ("..." if len(thinking_text) > 500 else ""),
            "answer": answer_text,
            "usage": usage,
            "elapsed_ms": ms,
            "langfuse_trace": get_trace_info(),
        }

    out = _call()
    flush_traces()
    return out


@app.get("/api/poc/langfuse")
def poc_langfuse() -> dict[str, Any]:
    s = get_settings()
    return {
        "role": "Observabilité & Évals : trace chaque appel (latence, prompt, réponse, tokens, coût) et permet de noter la qualité des décisions.",
        "enabled": s.langfuse_enabled,
        "base_url": s.langfuse_base_url,
        "missing_env": [k for k, v in [("LANGFUSE_PUBLIC_KEY", s.langfuse_public_key), ("LANGFUSE_SECRET_KEY", s.langfuse_secret_key)] if not v],
        "python_code": '@observe(as_type="generation")\ndef call_llm(...):\n    get_client().update_current_generation(model="mistral-large-4", usage_details=...)\n    get_client().score_current_trace(name="safety_eval", value=1.0)',
        "what_it_captures": [
            "Trace racine : nom du workflow, latence totale, user/session",
            "Spans outils : requête SQL ClickHouse + temps d'inférence Timestral",
            "Génération LLM : prompt exact, ThinkChunk/TextChunk, prompt_tokens + completion_tokens + coût $",
            "Scores d'éval : notes automatiques (ex: safety_regime_alignment = 1.0) ou humaines",
        ],
    }


@app.get("/api/db/overview")
def db_overview() -> dict[str, Any]:
    repo = ClickHouseRepo()
    try:
        tables_df = repo.query_df("SHOW TABLES")
        tables = tables_df["name"].tolist() if not tables_df.empty and "name" in tables_df.columns else []
        counts: dict[str, int] = {}
        for tbl in tables:
            c_df = repo.query_df(f"SELECT count() AS n FROM `{tbl}`")
            counts[tbl] = int(c_df.iloc[0]["n"]) if not c_df.empty else 0
        return {"mode": repo.mode, "host": repo.settings.clickhouse_host, "tables": counts}
    finally:
        repo.close()


@app.post("/api/db/query")
def db_query(req: SqlQueryRequest) -> dict[str, Any]:
    import time

    sql = req.sql.strip().rstrip(";")
    upper = sql.upper()
    if not (upper.startswith("SELECT") or upper.startswith("SHOW") or upper.startswith("DESCRIBE") or upper.startswith("WITH")):
        raise HTTPException(status_code=400, detail="Lecture seule ici : utilise SELECT, SHOW, DESCRIBE ou WITH.")
    repo = ClickHouseRepo()
    try:
        t0 = time.perf_counter()
        df = repo.query_df(sql)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        rows = df.head(200).astype(object).where(df.notna(), None).to_dict(orient="records") if not df.empty else []
        return {"elapsed_ms": ms, "columns": list(df.columns), "row_count": len(df), "rows": rows}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        repo.close()


@app.get("/db", response_class=HTMLResponse)
def db_viewer() -> str:
    return """<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <title>ClickHouse DB Viewer</title>
  <style>
    body { font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background:#0b0f17; color:#e6edf3; margin:0; padding:24px; }
    .wrap { max-width:1200px; margin:0 auto; }
    .top { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:16px; }
    h1 { margin:0; font-size:20px; }
    .sub { color:#8b949e; font-size:13px; }
    .tabs { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px; }
    button { background:#1c2331; color:#e6edf3; border:1px solid #30363d; border-radius:8px; padding:7px 12px; cursor:pointer; font-size:13px; font-weight:600; }
    button.primary { background:#238636; border-color:#2ea043; }
    textarea { width:100%; height:78px; background:#090d14; color:#e6edf3; border:1px solid #30363d; border-radius:8px; padding:10px; font-family: ui-monospace, monospace; font-size:13px; box-sizing:border-box; }
    .meta { color:#8b949e; font-size:12px; margin:8px 0; }
    .tbl-wrap { overflow:auto; border:1px solid #263042; border-radius:10px; background:#131924; max-height:62vh; }
    table { width:100%; border-collapse:collapse; font-size:12px; }
    th, td { text-align:left; padding:8px 10px; border-bottom:1px solid #263042; white-space:nowrap; }
    th { background:#182030; position:sticky; top:0; color:#93c5fd; }
    a { color:#58a6ff; text-decoration:none; font-size:13px; }
  </style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>ClickHouse DB Viewer</h1>
      <div id="info" class="sub">Connexion en cours...</div>
    </div>
    <a href="/">← Retour POC simple</a>
  </div>
  <div id="tables" class="tabs"></div>
  <textarea id="sql">SELECT * FROM metrics_ts ORDER BY ts DESC LIMIT 50</textarea>
  <div style="margin:8px 0;display:flex;gap:8px;align-items:center">
    <button class="primary" onclick="runSql()">Run SQL (Cmd+Enter)</button>
    <span id="status" class="meta"></span>
  </div>
  <div id="result" class="tbl-wrap"></div>
</div>
<script>
async function loadOverview() {
  const d = await (await fetch('/api/db/overview')).json();
  document.getElementById('info').textContent = `Mode: ${d.mode} · Host: ${d.host || 'local chdb'}`;
  const el = document.getElementById('tables');
  const entries = Object.entries(d.tables || {});
  if (!entries.length) { el.innerHTML = '<span class="sub">Aucune table</span>'; return; }
  el.innerHTML = entries.map(([name, n]) =>
    `<button onclick="selectTable('${name}')">${name} (${n} lignes)</button>`
  ).join('');
  selectTable(entries[0][0]);
}
function selectTable(name) {
  document.getElementById('sql').value = `SELECT * FROM \\`${name}\\` LIMIT 50`;
  runSql();
}
async function runSql() {
  const sql = document.getElementById('sql').value;
  document.getElementById('status').textContent = 'Exécution...';
  const res = await fetch('/api/db/query', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({sql})});
  const data = await res.json();
  if (!res.ok) {
    document.getElementById('status').textContent = 'Erreur: ' + data.detail;
    document.getElementById('result').innerHTML = '';
    return;
  }
  document.getElementById('status').textContent = `${data.row_count} lignes affichées (${data.elapsed_ms} ms)`;
  if (!data.rows.length) {
    document.getElementById('result').innerHTML = '<p style="padding:12px;color:#8b949e">0 ligne</p>';
    return;
  }
  const cols = data.columns;
  document.getElementById('result').innerHTML = `<table><thead><tr>${cols.map(c=>`<th>${c}</th>`).join('')}</tr></thead><tbody>` +
    data.rows.map(r => `<tr>${cols.map(c => `<td>${typeof r[c] === 'object' && r[c] !== null ? JSON.stringify(r[c]) : (r[c] ?? '')}</td>`).join('')}</tr>`).join('') +
    `</tbody></table>`;
}
document.getElementById('sql').addEventListener('keydown', e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') runSql(); });
loadOverview();
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
def simple_poc() -> str:
    return """<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <title>POC Simple — Les 4 briques du hackathon</title>
  <style>
    body { font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background:#0b0f17; color:#e6edf3; margin:0; padding:24px; line-height:1.5; }
    .wrap { max-width:980px; margin:0 auto; }
    .top { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:20px; }
    h1 { margin:0; font-size:22px; }
    .sub { color:#8b949e; font-size:13px; }
    .card { background:#131924; border:1px solid #263042; border-radius:12px; padding:16px; margin-bottom:14px; }
    .head { display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:8px; }
    .title { font-size:16px; font-weight:700; }
    .tag { font-size:11px; padding:2px 8px; border-radius:999px; background:#1f2937; color:#93c5fd; border:1px solid #334155; }
    .desc { font-size:13px; color:#c9d1d9; margin-bottom:10px; }
    button { background:#238636; color:#fff; border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer; font-size:13px; }
    button:disabled { opacity:.5; cursor:wait; }
    pre { background:#090d14; border:1px solid #1e2633; border-radius:8px; padding:12px; font-size:12px; overflow:auto; max-height:280px; white-space:pre-wrap; margin:10px 0 0; }
    a { color:#58a6ff; text-decoration:none; font-size:13px; }
  </style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div>
      <h1>POC Simple : ce que fait chaque brique exactement</h1>
      <div class="sub">Clique sur chaque bouton pour voir l'entrée, l'appel Python exact et la sortie réelle</div>
    </div>
    <div style="display:flex;gap:14px">
      <a href="/db">Voir la DB ClickHouse →</a>
      <a href="/cockpit">Cockpit complet →</a>
    </div>
  </div>

  <div class="card">
    <div class="head">
      <div class="title">1. ClickHouse <span class="tag">Stockage &amp; SQL analytique</span></div>
      <button onclick="runBrick('clickhouse', 'POST')">Tester ClickHouse</button>
    </div>
    <div class="desc">Stocke tes séries temporelles et exécute les agrégats SQL en quelques millisecondes (ici en local via <code>chdb</code>, même API que ClickHouse Cloud).</div>
    <pre id="out-clickhouse">Clique sur "Tester ClickHouse" pour voir la requête SQL et les lignes retournées.</pre>
  </div>

  <div class="card">
    <div class="head">
      <div class="title">2. Timestral <span class="tag">Prévision probabiliste + Covariables (CPU)</span></div>
      <button onclick="runBrick('timestral', 'POST')">Tester Timestral (Univarié vs Covariables)</button>
    </div>
    <div class="desc">Prend l'historique ClickHouse et compare <b>univarié seul</b> vs <b>conditionné sur <code>known_covariates</code></b> (<code>covariate_load</code>, <code>is_weekend</code>) en sortant <code>q10</code>, <code>q50</code>, <code>q90</code>.</div>
    <pre id="out-timestral">Clique sur "Tester Timestral" pour voir l'input, le code exact, et la comparaison univarié vs covariables.</pre>
  </div>

  <div class="card">
    <div class="head">
      <div class="title">3. Mistral Large 4 <span class="tag">Raisonnement &amp; Prescription (API live)</span></div>
      <button onclick="runBrick('mistral', 'POST')">Tester Mistral Large 4 (~10-20s)</button>
    </div>
    <div class="desc">Reçoit les chiffres de ClickHouse + Timestral, réfléchit (<code>ThinkChunk</code>) puis écrit la recommandation finale (<code>TextChunk</code>) pour l'humain.</div>
    <pre id="out-mistral">Clique sur "Tester Mistral Large 4" pour appeler l'API avec ta clé et voir ThinkChunk + TextChunk + tokens.</pre>
  </div>

  <div class="card">
    <div class="head">
      <div class="title">4. Langfuse <span class="tag">Tracing, Coût &amp; Évals</span></div>
      <button onclick="runBrick('langfuse', 'GET')">Inspecter Langfuse</button>
    </div>
    <div class="desc">Enregistre chaque appel (SQL, Timestral, Mistral), le temps, les tokens, le coût et les scores d'évaluation.</div>
    <pre id="out-langfuse">Chargement...</pre>
  </div>
</div>

<script>
async function runBrick(name, method) {
  const pre = document.getElementById('out-' + name);
  pre.textContent = 'Exécution en cours...';
  const res = await fetch('/api/poc/' + name, { method });
  const data = await res.json();
  pre.textContent = JSON.stringify(data, null, 2);
}
runBrick('langfuse', 'GET');
</script>
</body>
</html>"""


@app.get("/cockpit", response_class=HTMLResponse)
def dashboard() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Ahead of Time — POC Multi-Agent Cockpit</title>
  <style>
    :root { --bg:#0a0e16; --panel:#131924; --border:#263042; --text:#e6edf3; --muted:#8b949e; --accent:#ff7000; --blue:#58a6ff; --green:#2ea043; --red:#f85149; --amber:#d29922; }
    * { box-sizing:border-box; }
    body { font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background:var(--bg); color:var(--text); margin:0; padding:20px; line-height:1.45; }
    .wrap { max-width:1260px; margin:0 auto; }
    .header { display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:12px; margin-bottom:16px; }
    h1 { margin:0; font-size:22px; letter-spacing:-0.01em; }
    .sub { color:var(--muted); font-size:13px; margin-top:4px; }
    .pills { display:flex; gap:8px; flex-wrap:wrap; }
    .pill { font-size:12px; padding:4px 10px; border-radius:999px; background:var(--panel); border:1px solid var(--border); color:var(--text); }
    .pill.ok { border-color:rgba(46,160,67,0.5); color:#7ee787; }
    .pill.warn { border-color:rgba(210,153,34,0.5); color:#f2cc60; }
    .controls { display:flex; gap:10px; flex-wrap:wrap; align-items:center; background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:12px; margin-bottom:16px; }
    select, input, button { background:#0d1117; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 12px; font-size:13px; }
    button { cursor:pointer; font-weight:600; transition:opacity .15s; }
    button:disabled { opacity:0.5; cursor:wait; }
    button.primary { background:var(--green); border-color:var(--green); color:#fff; }
    button.incident { background:var(--accent); border-color:var(--accent); color:#fff; }
    button.secondary { background:#1f6feb; border-color:#388bfd; color:#fff; }
    button.ghost { background:#1c2331; }
    button.danger { background:#da3633; border-color:var(--red); color:#fff; }
    .grid { display:grid; grid-template-columns: 1.15fr 0.85fr; gap:16px; }
    @media (max-width:960px) { .grid { grid-template-columns:1fr; } }
    .card { background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:16px; }
    .card h3 { margin:0 0 10px; font-size:15px; display:flex; justify-content:space-between; align-items:center; }
    .badge { display:inline-block; padding:2px 9px; border-radius:999px; font-size:11px; font-weight:700; text-transform:uppercase; }
    .nominal { background:rgba(46,160,67,0.2); color:#7ee787; border:1px solid rgba(46,160,67,0.5); }
    .warning { background:rgba(210,153,34,0.2); color:#f2cc60; border:1px solid rgba(210,153,34,0.5); }
    .out_of_distribution { background:rgba(248,81,73,0.2); color:#ff7b72; border:1px solid rgba(248,81,73,0.5); }
    .pending_approval { background:#9e6a03; color:#fff; }
    .executed { background:#238636; color:#fff; }
    .rejected { background:#da3633; color:#fff; }
    svg { width:100%; height:230px; background:#0b0f17; border-radius:8px; border:1px solid #1e2633; }
    table { width:100%; border-collapse:collapse; font-size:12px; margin-top:10px; }
    th, td { text-align:left; padding:6px 8px; border-bottom:1px solid var(--border); }
    th { color:var(--muted); font-weight:600; }
    .step { border-left:2px solid var(--blue); padding:6px 0 6px 12px; margin:8px 0; font-size:13px; }
    .step strong { color:#fff; }
    .step .meta { color:var(--muted); font-size:12px; }
    .kpi-row { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:8px; }
    .kpi { background:#0d1117; border:1px solid var(--border); border-radius:8px; padding:8px; }
    .kpi .lbl { color:var(--muted); font-size:11px; }
    .kpi .val { font-size:16px; font-weight:700; margin-top:2px; }
    a { color:var(--blue); }
  </style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div>
      <h1>Ahead of Time — POC Multi-Agent (ClickHouse + Timestral + Mistral Large 4 + Langfuse)</h1>
      <div class="sub">Boucle t → t+1..t+3 (détection d'écart probabiliste) → Critic &amp; Drafter → File HITL</div>
    </div>
    <div id="healthPills" class="pills">Loading status...</div>
  </div>

  <div class="controls">
    <select id="series"></select>
    <input id="horizon" type="number" value="24" min="4" max="128" style="width:76px" title="Horizon" />
    <input id="goal" type="text" value="Maintain safe operations; escalate to physical sensor check on anomaly." style="flex:1;min-width:220px" />
    <button id="btnRun" class="primary" onclick="runPrescribe()">Run Multi-Agent Pipeline</button>
    <button id="btnIncident" class="incident" onclick="injectIncident()">Inject Incident (+Anomaly)</button>
    <button id="btnBacktest" class="secondary" onclick="runBacktest()">Unseen Backtest</button>
    <button class="ghost" onclick="resetSeed()">Reset Baseline</button>
  </div>

  <div class="grid">
    <div>
      <div class="card">
        <h3>
          <span>Timestral Probabilistic Forecast &amp; t+1..t+3 Residual Check</span>
          <span id="regimeBadge" class="badge nominal">Ready</span>
        </h3>
        <svg id="chart" viewBox="0 0 800 230"></svg>
        <p id="summary" style="font-size:13px;color:#c9d1d9;margin:10px 0 4px">Click <b>Run Multi-Agent Pipeline</b> to run ClickHouse → Timestral → Mistral Large 4.</p>
        <div id="anomalyTable"></div>
      </div>

      <div class="card">
        <h3>Unseen-Data Rolling Backtest (Timestral)</h3>
        <div id="backtestBox" style="font-size:13px;color:var(--muted)">Click <b>Unseen Backtest</b> to evaluate rolling-origin windows on held-out data.</div>
      </div>

      <div class="card">
        <h3>ClickHouse Stored Forecasts</h3>
        <div id="forecastsLog" style="font-size:12px;color:var(--muted)">Loading...</div>
      </div>
    </div>

    <div>
      <div class="card">
        <h3>
          <span>Multi-Agent Execution &amp; Langfuse Trace</span>
          <span id="traceMeta" style="font-size:12px;color:var(--muted)"></span>
        </h3>
        <div id="criticBox" style="font-size:13px;color:var(--muted);margin-bottom:8px">Waiting for run...</div>
        <div id="traceSteps"></div>
      </div>

      <div class="card">
        <h3>Human-in-the-Loop (HITL) Approval Queue</h3>
        <div id="approvals">Loading...</div>
      </div>
    </div>
  </div>
</div>

<script>
async function refreshHealth() {
  const h = await (await fetch('/api/health')).json();
  const lf = h.langfuse?.enabled
    ? `<span class="pill ok">Langfuse: Connected</span>`
    : `<span class="pill warn">Langfuse: Add keys in .env</span>`;
  document.getElementById('healthPills').innerHTML = `
    <span class="pill ok">ClickHouse: ${h.clickhouse_mode}</span>
    <span class="pill ok">${h.timestral_model}</span>
    <span class="pill ${h.mistral_key_set ? 'ok' : 'warn'}">${h.mistral_model} (${h.mistral_key_set ? 'API key OK' : 'NO KEY'})</span>
    ${lf}
  `;
}

async function refreshSeries() {
  const s = await (await fetch('/api/series')).json();
  const sel = document.getElementById('series');
  const prev = sel.value;
  sel.innerHTML = s.map(x => `<option value="${x.series_id}">${x.series_id} (latest: ${x.latest_value} ${x.unit}, n=${x.points})</option>`).join('');
  if (prev) sel.value = prev;
}

function drawChart(recent, fc) {
  const all = [...recent, ...fc.q95, ...fc.q05];
  const min = Math.min(...all), max = Math.max(...all), span = (max - min) || 1;
  const total = recent.length + fc.q50.length;
  const x = i => (i / Math.max(1, total - 1)) * 760 + 20;
  const y = v => 210 - ((v - min) / span) * 185;
  const histPts = recent.map((v, i) => `${x(i)},${y(v)}`).join(' ');
  const medPts = [`${x(recent.length-1)},${y(recent[recent.length-1])}`, ...fc.q50.map((v, i) => `${x(recent.length+i)},${y(v)}`)].join(' ');
  const band95 = [...fc.q95.map((v,i)=>`${x(recent.length+i)},${y(v)}`), ...fc.q05.map((v,i)=>`${x(recent.length+i)},${y(v)}`).reverse()].join(' ');
  const band90 = [...fc.q90.map((v,i)=>`${x(recent.length+i)},${y(v)}`), ...fc.q10.map((v,i)=>`${x(recent.length+i)},${y(v)}`).reverse()].join(' ');
  document.getElementById('chart').innerHTML = `
    <polygon points="${band95}" fill="rgba(88,166,255,0.12)" />
    <polygon points="${band90}" fill="rgba(88,166,255,0.25)" />
    <polyline points="${histPts}" fill="none" stroke="#8b949e" stroke-width="2" />
    <polyline points="${medPts}" fill="none" stroke="#58a6ff" stroke-width="2.5" />
    <line x1="${x(recent.length-1)}" y1="15" x2="${x(recent.length-1)}" y2="215" stroke="#30363d" stroke-dasharray="4 4" />
  `;
}

async function runPrescribe() {
  const btn = document.getElementById('btnRun');
  btn.disabled = true; btn.textContent = 'Running 4 agents...';
  try {
    const series_id = document.getElementById('series').value;
    const horizon = Number(document.getElementById('horizon').value);
    const goal = document.getElementById('goal').value;
    const res = await (await fetch('/api/prescribe', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({series_id, horizon, goal})
    })).json();
    if (res.detail) { alert(res.detail); return; }

    drawChart(res.recent_24, res.forecast);
    document.getElementById('summary').textContent = res.situation_summary;

    const badge = document.getElementById('regimeBadge');
    badge.className = 'badge ' + res.anomaly.regime;
    badge.textContent = `${res.anomaly.regime} (max ${res.anomaly.anomaly_score}σ)`;

    document.getElementById('anomalyTable').innerHTML = `
      <table>
        <thead><tr><th>Step</th><th>Actual</th><th>q10</th><th>q50</th><th>q90</th><th>Distance</th><th>Out q95</th></tr></thead>
        <tbody>${res.anomaly.steps.map(s => `
          <tr>
            <td>${s.step}</td><td><b>${s.actual}</b></td><td>${s.q10}</td><td>${s.q50}</td><td>${s.q90}</td>
            <td>${s.z_spread}σ</td><td>${s.outside_q95 ? 'YES' : 'no'}</td>
          </tr>`).join('')}
        </tbody>
      </table>`;

    const obs = res.observability;
    const link = obs.trace_url ? `<a href="${obs.trace_url}" target="_blank">Open in Langfuse ↗</a>` : `local trace (${obs.total_duration_ms} ms, ${obs.total_tokens} tok)`;
    document.getElementById('traceMeta').innerHTML = link;
    document.getElementById('criticBox').innerHTML = `
      <b>Critic Verdict:</b> ${res.critic.regime_verdict} · posture=<code>${res.critic.recommended_posture}</code> · routine_auto=<b>${res.critic.allow_routine_automation}</b> · safety_eval=<b>${obs.safety_alignment_score}</b><br/>
      <span style="color:#8b949e">${res.critic.uncertainty_analysis}</span>
    `;
    document.getElementById('traceSteps').innerHTML = obs.steps.map(st => `
      <div class="step">
        <div><strong>${st.agent}</strong> <span class="meta">· ${st.duration_ms} ms${st.tokens ? ` · ${st.tokens.total} tok` : ''}</span></div>
        <div class="meta">${st.summary}</div>
      </div>`).join('');

    await Promise.all([loadApprovals(), loadForecasts(), refreshSeries()]);
  } finally {
    btn.disabled = false; btn.textContent = 'Run Multi-Agent Pipeline';
  }
}

async function injectIncident() {
  const series_id = document.getElementById('series').value;
  await fetch('/api/incident', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({series_id, steps:3, sigma_mult:4.5})});
  await refreshSeries();
  await runPrescribe();
}

async function resetSeed() {
  await fetch('/api/seed?force=true', {method:'POST'});
  await refreshSeries();
  await runPrescribe();
}

async function runBacktest() {
  const series_id = document.getElementById('series').value;
  const horizon = Number(document.getElementById('horizon').value);
  const res = await (await fetch('/api/backtest', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({series_id, horizon, n_windows:3})})).json();
  if (res.detail) { alert(res.detail); return; }
  document.getElementById('backtestBox').innerHTML = `
    <div class="kpi-row">
      <div class="kpi"><div class="lbl">MAE (unseen)</div><div class="val">${res.mae}</div></div>
      <div class="kpi"><div class="lbl">RMSE</div><div class="val">${res.rmse}</div></div>
      <div class="kpi"><div class="lbl">MAPE</div><div class="val">${res.mape_pct}%</div></div>
      <div class="kpi"><div class="lbl">80% Coverage</div><div class="val">${res.coverage_80_pct}%</div></div>
    </div>`;
}

async function loadForecasts() {
  const rows = await (await fetch('/api/forecasts')).json();
  const el = document.getElementById('forecastsLog');
  if (!rows.length) { el.textContent = 'No forecasts saved yet.'; return; }
  el.innerHTML = `<table><thead><tr><th>ID</th><th>Series</th><th>Model</th><th>Anomaly</th><th>Regime</th></tr></thead><tbody>` +
    rows.slice(0, 6).map(r => `<tr><td>${r.id}</td><td>${r.series_id}</td><td>${r.model_id.replace('mistralai/','')}</td><td>${r.anomaly_score}σ</td><td><span class="badge ${r.regime}">${r.regime}</span></td></tr>`).join('') +
    `</tbody></table>`;
}

async function decide(id, approve) {
  await fetch(`/api/approvals/${id}/decide`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({approve, reviewer:'eliott-demo'})});
  loadApprovals();
}

async function loadApprovals() {
  const rows = await (await fetch('/api/approvals')).json();
  const el = document.getElementById('approvals');
  if (!rows.length) { el.innerHTML = '<p style="color:#8b949e;font-size:13px">No prescriptions yet.</p>'; return; }
  el.innerHTML = rows.slice(0, 8).map(r => `
    <div class="card" style="margin-bottom:10px;background:#0d1117">
      <div style="display:flex;justify-content:space-between;gap:8px;margin-bottom:6px">
        <strong style="font-size:13px">${r.action_type} → ${r.target}</strong>
        <span class="badge ${r.status}">${r.status}</span>
      </div>
      <div style="font-size:12px;color:#c9d1d9;margin-bottom:6px">${r.rationale}</div>
      <div style="font-size:11px;color:#8b949e;margin-bottom:8px">${r.series_id} · Impact: ${r.expected_impact} · Risk: ${r.risk_level}</div>
      ${r.status === 'pending_approval'
        ? `<button class="primary" onclick="decide('${r.id}', true)">Approve &amp; Execute</button> <button class="danger" onclick="decide('${r.id}', false)">Reject</button>`
        : `<small style="color:#8b949e">Decided by ${r.decided_by} (${r.decision_note})</small>`}
    </div>`).join('');
}

(async () => {
  await refreshHealth();
  await refreshSeries();
  await Promise.all([loadApprovals(), loadForecasts()]);
})();
</script>
</body>
</html>"""
