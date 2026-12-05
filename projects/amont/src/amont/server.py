"""Real-time POC web server for Projet Amont (ClickHouse observations -> Timestral-28M -> predictions -> alerts).

Runs a background loop every 10 seconds:
1. Queries `observations` up to `now()` (last 256 10s buckets across 49 continuous sensors calibrated on `train1`).
2. Runs Timestral-28M in a single CPU batch (~30 ms) to forecast the next 6 steps (+10s .. +60s) with quantiles q01..q99.
3. Persists all forecasts into ClickHouse table `predictions`.
4. Compares the latest observed bucket against the most recent prior forecast for that timestamp.
5. Evaluates the backtested quantile heuristic (`>=1 sensor > [q01, q99] + 2.0*std_train` for 2 consecutive ticks, 120s cooldown)
   and writes triggered alerts into ClickHouse table `alerts` (ready to wake up Mistral Large 4).

Run:
    cd projects/amont
    uv run uvicorn amont.server:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from timestral import TimestralForecaster

from amont.ingest_hai import get_client
from amont.operator_live import live_situation

OPERATOR_HTML = Path(__file__).resolve().parent / "operator.html"

LOG_FILE = Path(__file__).resolve().parents[2] / "logs" / "server.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger("amont.server")

# --- Configuration (backtested defaults from BACKTEST_RESULTS.md) ---
MODEL_ID = os.getenv("AMONT_MODEL_ID", "mistralai/Timestral-28M")
CALIBRATION_TABLE = os.getenv("AMONT_CALIBRATION_TABLE", "hai_23_05")
OBSERVATIONS_TABLE = os.getenv("AMONT_OBSERVATIONS_TABLE", "observations")
PREDICTIONS_TABLE = os.getenv("AMONT_PREDICTIONS_TABLE", "predictions")
ALERTS_TABLE = os.getenv("AMONT_ALERTS_TABLE", "alerts")
PRESCRIPTIONS_TABLE = os.getenv("AMONT_PRESCRIPTIONS_TABLE", "prescriptions")

TICK_INTERVAL_SEC = int(os.getenv("AMONT_TICK_INTERVAL_SEC", "10"))
BUCKET_SEC = 10
CONTEXT_LEN = 256
HORIZON = 6
EXCESS_THRESHOLD = float(os.getenv("AMONT_EXCESS_THRESHOLD", "2.0"))
MIN_TRIGGERED_SENSORS = int(os.getenv("AMONT_MIN_TRIGGERED_SENSORS", "1"))
PERSISTENCE_TICKS = int(os.getenv("AMONT_PERSISTENCE_TICKS", "2"))
COOLDOWN_SEC = int(os.getenv("AMONT_COOLDOWN_SEC", "60"))
RULE_ID = f"Q_ex99_{MIN_TRIGGERED_SENSORS}c_{EXCESS_THRESHOLD}s_{PERSISTENCE_TICKS * BUCKET_SEC}s"


@dataclass
class RuntimeState:
    sensors: list[str] = field(default_factory=list)
    train_stds: dict[str, float] = field(default_factory=dict)
    forecaster: TimestralForecaster | None = None
    tick_count: int = 0
    predictions_written: int = 0
    alerts_triggered: int = 0
    consecutive_hits: int = 0
    last_observed_bucket: datetime | None = None
    last_alert_ts: datetime | None = None
    last_latency_ms: float | None = None
    last_tick_at: str | None = None
    last_error: str | None = None
    latest_snapshot: dict[str, Any] = field(default_factory=dict)
    recent_alerts: list[dict[str, Any]] = field(default_factory=list)
    # Lock to avoid overlapping background ticks and manual /tick calls
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


STATE = RuntimeState()


def ensure_tables() -> None:
    """Create `predictions` and `alerts` tables in ClickHouse if they do not exist."""
    client = get_client()
    try:
        client.command(
            f"""
            CREATE TABLE IF NOT EXISTS {PREDICTIONS_TABLE} (
                run_ts DateTime('UTC'),
                target_ts DateTime('UTC'),
                sensor LowCardinality(String),
                model_id LowCardinality(String),
                q01 Float64,
                q10 Float64,
                q50 Float64,
                q90 Float64,
                q99 Float64
            )
            ENGINE = MergeTree()
            ORDER BY (sensor, target_ts, run_ts)
            """
        )
        client.command(
            f"""
            CREATE TABLE IF NOT EXISTS {ALERTS_TABLE} (
                alert_id String,
                alert_ts DateTime('UTC'),
                rule_id LowCardinality(String),
                top_sensor LowCardinality(String),
                peak_excess_sigma Float64,
                triggered_count UInt16,
                triggered_sensors_json String,
                ground_truth_label UInt8,
                status LowCardinality(String)
            )
            ENGINE = MergeTree()
            ORDER BY (alert_ts, alert_id)
            """
        )
        client.command(
            f"""
            CREATE TABLE IF NOT EXISTS {PRESCRIPTIONS_TABLE} (
                alert_id String,
                created_ts DateTime('UTC'),
                version UInt64,
                model_id LowCardinality(String),
                verdict LowCardinality(String),
                confidence Float64,
                external_context String,
                source_url String,
                reasoning String,
                projected_impact String,
                recommended_action String,
                safety_guardrails String,
                status LowCardinality(String),
                reviewer String,
                langfuse_trace_id String,
                estimated_cost_usd Float64
            )
            ENGINE = ReplacingMergeTree(version)
            ORDER BY (alert_id)
            """
        )
    finally:
        client.close()


def calibrate_sensors_from_train1() -> tuple[list[str], dict[str, float]]:
    """Select active continuous sensors and compute per-sensor std strictly from train1 (zero leakage)."""
    client = get_client()
    try:
        df_train = client.query_df(
            f"""
            SELECT
                toStartOfInterval(ts, INTERVAL {BUCKET_SEC} SECOND) AS bucket,
                COLUMNS('^(P[1-4]_|x100)') APPLY(avg)
            FROM {CALIBRATION_TABLE}
            WHERE split = 'train1'
            GROUP BY bucket
            ORDER BY bucket
            LIMIT 3000
            """
        )
    finally:
        client.close()

    df_train.columns = [c[4:-1] if c.startswith("avg(") and c.endswith(")") else c for c in df_train.columns]
    sensors: list[str] = []
    stds: dict[str, float] = {}
    for col in df_train.columns:
        if col == "bucket":
            continue
        std = float(np.std(df_train[col].to_numpy(dtype=np.float64)))
        if std > 1e-3 and int(df_train[col].nunique()) >= 30:
            sensors.append(col)
            stds[col] = std
    return sensors, stds


def _normalize_dt(dt: Any) -> datetime:
    if hasattr(dt, "to_pydatetime"):
        dt = dt.to_pydatetime()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fetch_recent_observations(sensors: list[str], cutoff_ts: datetime | None = None) -> tuple[list[datetime], np.ndarray, list[int]]:
    """Query the last CONTEXT_LEN 10s buckets from `observations` up to `now()` (or `cutoff_ts`)."""
    select_cols = ", ".join(f"avg(`{s}`) AS `{s}`" for s in sensors)
    if cutoff_ts is None:
        where_recent = "ts >= now() - INTERVAL 7200 SECOND AND ts <= now()"
        where_fallback = "ts <= now()"
    else:
        ts_str = cutoff_ts.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        where_recent = f"ts >= toDateTime('{ts_str}', 'UTC') - INTERVAL 7200 SECOND AND ts <= toDateTime('{ts_str}', 'UTC')"
        where_fallback = f"ts <= toDateTime('{ts_str}', 'UTC')"

    client = get_client()
    try:
        query_tpl = """
            SELECT * FROM (
                SELECT
                    toStartOfInterval(ts, INTERVAL {bucket} SECOND) AS bucket,
                    max(label) AS attack,
                    {cols}
                FROM {table}
                WHERE {where}
                GROUP BY bucket
                ORDER BY bucket DESC
                LIMIT {limit}
            )
            ORDER BY bucket ASC
        """
        df = client.query_df(
            query_tpl.format(bucket=BUCKET_SEC, cols=select_cols, table=OBSERVATIONS_TABLE, where=where_recent, limit=CONTEXT_LEN)
        )
        if len(df) < CONTEXT_LEN:
            df = client.query_df(
                query_tpl.format(bucket=BUCKET_SEC, cols=select_cols, table=OBSERVATIONS_TABLE, where=where_fallback, limit=CONTEXT_LEN)
            )
    finally:
        client.close()

    if df.empty:
        raise RuntimeError(f"No rows found in `{OBSERVATIONS_TABLE}` up to now()")

    buckets = [_normalize_dt(b) for b in df["bucket"].tolist()]
    mat = df[sensors].to_numpy(dtype=np.float32).T  # (S, T)
    labels = [int(x) for x in df["attack"].tolist()]
    return buckets, mat, labels


def fetch_prior_predictions(target_ts: datetime) -> dict[str, dict[str, float]]:
    """Fetch the 60s-horizon prior Timestral forecast (run_ts <= target_ts - 50s, fallback < target_ts)."""
    ts_str = target_ts.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    base_select = f"""
            SELECT
                sensor,
                argMax(q01, run_ts) AS q01,
                argMax(q10, run_ts) AS q10,
                argMax(q50, run_ts) AS q50,
                argMax(q90, run_ts) AS q90,
                argMax(q99, run_ts) AS q99,
                max(run_ts) AS pred_run_ts
            FROM {PREDICTIONS_TABLE}
            WHERE target_ts = toDateTime('{ts_str}', 'UTC')
    """
    client = get_client()
    try:
        df = client.query_df(
            base_select + f" AND run_ts <= toDateTime('{ts_str}', 'UTC') - INTERVAL 50 SECOND GROUP BY sensor"
        )
        if df.empty:
            df = client.query_df(
                base_select + f" AND run_ts < toDateTime('{ts_str}', 'UTC') GROUP BY sensor"
            )
    finally:
        client.close()

    result: dict[str, dict[str, float]] = {}
    for row in df.to_dict(orient="records"):
        result[str(row["sensor"])] = {
            "q01": float(row["q01"]),
            "q10": float(row["q10"]),
            "q50": float(row["q50"]),
            "q90": float(row["q90"]),
            "q99": float(row["q99"]),
        }
    return result


def insert_predictions(
    run_ts: datetime,
    latest_bucket: datetime,
    sensors: list[str],
    q01: np.ndarray,
    q10: np.ndarray,
    q50: np.ndarray,
    q90: np.ndarray,
    q99: np.ndarray,
) -> int:
    """Batch-insert Timestral quantile forecasts into ClickHouse `predictions` table."""
    run_dt = run_ts.astimezone(timezone.utc)
    rows = []
    for si, sensor in enumerate(sensors):
        for step in range(HORIZON):
            target_dt = (latest_bucket + timedelta(seconds=(step + 1) * BUCKET_SEC)).astimezone(timezone.utc)
            rows.append(
                [
                    run_dt,
                    target_dt,
                    sensor,
                    MODEL_ID,
                    float(q01[si, step]),
                    float(q10[si, step]),
                    float(q50[si, step]),
                    float(q90[si, step]),
                    float(q99[si, step]),
                ]
            )
    client = get_client()
    try:
        client.insert(
            PREDICTIONS_TABLE,
            rows,
            column_names=["run_ts", "target_ts", "sensor", "model_id", "q01", "q10", "q50", "q90", "q99"],
        )
    finally:
        client.close()
    return len(rows)


def insert_alert(alert: dict[str, Any]) -> None:
    """Persist a triggered alert in ClickHouse `alerts` table."""
    alert_dt = datetime.fromisoformat(alert["alert_ts"]).astimezone(timezone.utc)
    client = get_client()
    try:
        client.insert(
            ALERTS_TABLE,
            [
                [
                    alert["alert_id"],
                    alert_dt,
                    alert["rule_id"],
                    alert["top_sensor"],
                    float(alert["peak_excess_sigma"]),
                    int(alert["triggered_count"]),
                    json.dumps(alert["triggered_sensors"]),
                    int(alert["ground_truth_label"]),
                    alert["status"],
                ]
            ],
            column_names=[
                "alert_id",
                "alert_ts",
                "rule_id",
                "top_sensor",
                "peak_excess_sigma",
                "triggered_count",
                "triggered_sensors_json",
                "ground_truth_label",
                "status",
            ],
        )
    finally:
        client.close()


def run_single_tick_sync(cutoff_ts: datetime | None = None) -> dict[str, Any]:
    """Execute one full real-time cycle: query -> forecast -> store -> compare -> heuristic."""
    assert STATE.forecaster is not None and STATE.sensors, "Server not initialized"

    buckets, mat, labels = fetch_recent_observations(STATE.sensors, cutoff_ts=cutoff_ts)
    latest_bucket = buckets[-1]
    latest_label = labels[-1]
    run_ts = latest_bucket  # causal forecast origin timestamp

    # Skip duplicate work if no new bucket has arrived in `observations` yet
    if cutoff_ts is None and STATE.last_observed_bucket is not None and latest_bucket <= STATE.last_observed_bucket:
        STATE.last_tick_at = datetime.now(timezone.utc).isoformat()
        logger.info("Waiting for new observations (latest_bucket=%s)", latest_bucket.strftime("%Y-%m-%d %H:%M:%S"))
        return STATE.latest_snapshot or {"status": "waiting", "latest_bucket": latest_bucket.isoformat()}

    # 1. Run Timestral-28M on all 49 sensors in a single CPU batch
    t0 = time.perf_counter()
    out = STATE.forecaster.forecast(
        mat.copy(),
        prediction_length=HORIZON,
        symmetric_averaging=False,
        clip_nonnegative=False,
    )
    latency_ms = (time.perf_counter() - t0) * 1000.0

    q01 = out.quantile(0.01)[:, 0].numpy()
    q10 = out.quantile(0.10)[:, 0].numpy()
    q50 = out.median[:, 0].numpy()
    q90 = out.quantile(0.90)[:, 0].numpy()
    q99 = out.quantile(0.99)[:, 0].numpy()

    # 2. Store new predictions in ClickHouse `predictions`
    written = insert_predictions(run_ts, latest_bucket, STATE.sensors, q01, q10, q50, q90, q99)

    # 3. Compare latest actual bucket against the prior forecast emitted before `latest_bucket`
    prior_preds = fetch_prior_predictions(latest_bucket)
    scored: list[dict[str, Any]] = []
    triggered: list[dict[str, Any]] = []

    for si, sensor in enumerate(STATE.sensors):
        pred = prior_preds.get(sensor)
        if pred is None:
            continue
        actual = float(mat[si, -1])
        excess_raw = max(0.0, actual - pred["q99"], pred["q01"] - actual)
        excess_sigma = excess_raw / STATE.train_stds[sensor]
        item = {
            "sensor": sensor,
            "actual": round(actual, 4),
            "q01": round(pred["q01"], 4),
            "q50": round(pred["q50"], 4),
            "q99": round(pred["q99"], 4),
            "excess_sigma": round(excess_sigma, 3),
            "forecast_t_plus_60s_q50": round(float(q50[si, -1]), 4),
            "forecast_t_plus_60s_q90": round(float(q90[si, -1]), 4),
        }
        scored.append(item)
        if excess_sigma > EXCESS_THRESHOLD:
            triggered.append(item)

    scored.sort(key=lambda x: x["excess_sigma"], reverse=True)
    triggered.sort(key=lambda x: x["excess_sigma"], reverse=True)

    # 4. Apply backtested persistence & cooldown heuristic
    is_new_bucket = STATE.last_observed_bucket is None or latest_bucket > STATE.last_observed_bucket
    if is_new_bucket:
        if len(triggered) >= MIN_TRIGGERED_SENSORS:
            STATE.consecutive_hits += 1
        else:
            STATE.consecutive_hits = 0
        STATE.last_observed_bucket = latest_bucket

    in_cooldown = (
        STATE.last_alert_ts is not None
        and (latest_bucket - STATE.last_alert_ts).total_seconds() < COOLDOWN_SEC
    )

    alert_created: dict[str, Any] | None = None
    if is_new_bucket and STATE.consecutive_hits >= PERSISTENCE_TICKS and not in_cooldown and triggered:
        alert_created = {
            "alert_id": str(uuid.uuid4()),
            "alert_ts": latest_bucket.isoformat(),
            "rule_id": RULE_ID,
            "top_sensor": triggered[0]["sensor"],
            "peak_excess_sigma": triggered[0]["excess_sigma"],
            "triggered_count": len(triggered),
            "triggered_sensors": triggered[:10],
            "ground_truth_label": latest_label,
            "status": "WAKEUP_MISTRAL_READY",
        }
        insert_alert(alert_created)
        STATE.last_alert_ts = latest_bucket
        STATE.alerts_triggered += 1
        STATE.recent_alerts.insert(0, alert_created)
        STATE.recent_alerts = STATE.recent_alerts[:50]
        logger.warning(
            "ALERT %s at %s | top=%s (%.2f sigma) | triggered=%d | gt_label=%d",
            alert_created["alert_id"][:8],
            alert_created["alert_ts"],
            alert_created["top_sensor"],
            alert_created["peak_excess_sigma"],
            alert_created["triggered_count"],
            latest_label,
        )

    STATE.tick_count += 1
    STATE.predictions_written += written
    STATE.last_latency_ms = round(latency_ms, 1)
    STATE.last_tick_at = datetime.now(timezone.utc).isoformat()
    STATE.last_error = None

    snapshot = {
        "tick": STATE.tick_count,
        "latest_bucket": latest_bucket.isoformat(),
        "ground_truth_label": latest_label,
        "latency_ms": STATE.last_latency_ms,
        "predictions_written": written,
        "compared_sensors": len(scored),
        "triggered_count": len(triggered),
        "consecutive_hits": STATE.consecutive_hits,
        "persistence_required": PERSISTENCE_TICKS,
        "in_cooldown": in_cooldown,
        "alert_triggered": alert_created is not None,
        "alert": alert_created,
        "top_5_sensors": scored[:5],
    }
    STATE.latest_snapshot = snapshot
    logger.info(
        "Tick #%d | bucket=%s | tim=%.1fms | saved=%d | compared=%d | hits=%d/%d | top=%s",
        STATE.tick_count,
        latest_bucket.strftime("%H:%M:%S"),
        latency_ms,
        written,
        len(scored),
        STATE.consecutive_hits,
        PERSISTENCE_TICKS,
        f"{scored[0]['sensor']}({scored[0]['excess_sigma']}σ)" if scored else "warmup",
    )
    return snapshot


async def background_loop(stop_event: asyncio.Event) -> None:
    """Run one forecast+detection tick every TICK_INTERVAL_SEC seconds."""
    while not stop_event.is_set():
        try:
            async with STATE.lock:
                await asyncio.to_thread(run_single_tick_sync)
        except Exception as exc:
            STATE.last_error = str(exc)
            logger.exception("Error in background tick: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=TICK_INTERVAL_SEC)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("Starting Amont POC server | model=%s | interval=%ds", MODEL_ID, TICK_INTERVAL_SEC)
    await asyncio.to_thread(ensure_tables)
    sensors, stds = await asyncio.to_thread(calibrate_sensors_from_train1)
    STATE.sensors = sensors
    STATE.train_stds = stds
    STATE.forecaster = await asyncio.to_thread(TimestralForecaster.from_pretrained, MODEL_ID, "cpu")
    logger.info("Ready: %d continuous sensors calibrated on train1 | rule=%s", len(sensors), RULE_ID)

    stop_event = asyncio.Event()
    task = asyncio.create_task(background_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Amont Real-Time Forecast & Anomaly Server (POC)",
    version="0.1.0",
    lifespan=lifespan,
    telemetry={"tracing": False, "logs": False, "metrics": False},
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/", response_class=HTMLResponse)
@app.get("/operator", response_class=HTMLResponse)
def operator_dashboard() -> str:
    """Serve the real-time operator UX dashboard directly from Amont."""
    return OPERATOR_HTML.read_text(encoding="utf-8")


@app.get("/api/operator/situation")
def api_operator_situation(source: str = Query(default="auto")) -> dict[str, Any]:
    """Live ClickHouse situation payload consumed by operator.html."""
    return live_situation()


class ApprovalDecideBody(BaseModel):
    approve: bool
    senior: bool = False
    reviewer: str = "operateur-terrain"


class ApprovalEscalateBody(BaseModel):
    reviewer: str = "operateur-terrain"
    note: str = ""


@app.post("/api/approvals/{alert_id}/decide")
def api_approval_decide(alert_id: str, body: ApprovalDecideBody) -> dict[str, Any]:
    return decide_prescription(
        alert_id,
        DecisionRequest(decision="APPROVED" if body.approve else "REJECTED", reviewer=body.reviewer),
    )


@app.post("/api/approvals/{alert_id}/escalate")
def api_approval_escalate(alert_id: str, body: ApprovalEscalateBody) -> dict[str, Any]:
    return {"alert_id": alert_id, "status": "ESCALATED", "reviewer": body.reviewer, "note": body.note}


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok" if STATE.last_error is None else "degraded",
        "model_id": MODEL_ID,
        "rule_id": RULE_ID,
        "sensors_count": len(STATE.sensors),
        "tick_interval_sec": TICK_INTERVAL_SEC,
        "tick_count": STATE.tick_count,
        "predictions_written_total": STATE.predictions_written,
        "alerts_triggered_total": STATE.alerts_triggered,
        "last_latency_ms": STATE.last_latency_ms,
        "last_tick_at": STATE.last_tick_at,
        "last_error": STATE.last_error,
    }


@app.get("/status")
def status() -> dict[str, Any]:
    return STATE.latest_snapshot or {"status": "initializing"}


@app.post("/tick")
async def trigger_tick(cutoff_ts: str | None = Query(default=None, description="Optional ISO UTC timestamp for replay/testing")) -> dict[str, Any]:
    """Run a tick immediately (defaults to live `now()`; pass `cutoff_ts` to test a specific timestamp)."""
    parsed_cutoff: datetime | None = None
    if cutoff_ts is not None:
        try:
            parsed_cutoff = _normalize_dt(datetime.fromisoformat(cutoff_ts))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid cutoff_ts: {exc}") from exc
    async with STATE.lock:
        return await asyncio.to_thread(run_single_tick_sync, parsed_cutoff)


@app.get("/predictions/latest")
def latest_predictions(
    sensor: str = Query(default="P1_PCV01Z", description="Sensor name"),
    limit: int = Query(default=30, ge=1, le=200),
) -> dict[str, Any]:
    if sensor not in STATE.train_stds:
        raise HTTPException(status_code=404, detail=f"Unknown sensor '{sensor}'. Active sensors: {len(STATE.sensors)}")
    client = get_client()
    try:
        df = client.query_df(
            f"""
            SELECT
                target_ts,
                argMax(q01, run_ts) AS q01,
                argMax(q10, run_ts) AS q10,
                argMax(q50, run_ts) AS q50,
                argMax(q90, run_ts) AS q90,
                argMax(q99, run_ts) AS q99,
                max(run_ts) AS latest_run_ts
            FROM {PREDICTIONS_TABLE}
            WHERE sensor = '{sensor}'
            GROUP BY target_ts
            ORDER BY target_ts DESC
            LIMIT {limit}
            """
        )
    finally:
        client.close()
    records = df.to_dict(orient="records")
    for r in records:
        r["target_ts"] = str(r["target_ts"])
        r["latest_run_ts"] = str(r["latest_run_ts"])
    return {"sensor": sensor, "count": len(records), "predictions": list(reversed(records))}


@app.get("/alerts")
def list_alerts(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    client = get_client()
    try:
        df = client.query_df(
            f"""
            SELECT
                alert_id,
                alert_ts,
                rule_id,
                top_sensor,
                peak_excess_sigma,
                triggered_count,
                triggered_sensors_json,
                ground_truth_label,
                status
            FROM {ALERTS_TABLE}
            ORDER BY alert_ts DESC
            LIMIT {limit}
            """
        )
    finally:
        client.close()
    records = df.to_dict(orient="records")
    for r in records:
        r["alert_ts"] = str(r["alert_ts"])
        r["triggered_sensors"] = json.loads(r.pop("triggered_sensors_json"))
    return {"count": len(records), "alerts": records}


class DecisionRequest(BaseModel):
    decision: str  # "APPROVED" or "REJECTED"
    reviewer: str = "operator"


@app.get("/prescriptions")
def list_prescriptions(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    """Return latest version of each prescription (ReplacingMergeTree + FINAL)."""
    client = get_client()
    try:
        df = client.query_df(
            f"""
            SELECT
                alert_id,
                created_ts,
                version,
                model_id,
                verdict,
                confidence,
                external_context,
                source_url,
                reasoning,
                projected_impact,
                recommended_action,
                safety_guardrails,
                status,
                reviewer,
                langfuse_trace_id,
                estimated_cost_usd
            FROM {PRESCRIPTIONS_TABLE} FINAL
            ORDER BY created_ts DESC
            LIMIT {limit}
            """
        )
    finally:
        client.close()
    records = df.to_dict(orient="records")
    for r in records:
        r["created_ts"] = str(r["created_ts"])
    return {"count": len(records), "prescriptions": records}


@app.post("/prescriptions/{alert_id}/decision")
def decide_prescription(alert_id: str, body: DecisionRequest) -> dict[str, Any]:
    """HITL approval/rejection: inserts a new version into ReplacingMergeTree (no ALTER UPDATE)."""
    decision = body.decision.upper()
    if decision not in {"APPROVED", "REJECTED"}:
        raise HTTPException(status_code=400, detail="decision must be 'APPROVED' or 'REJECTED'")

    client = get_client()
    try:
        df = client.query_df(
            f"SELECT * FROM {PRESCRIPTIONS_TABLE} FINAL WHERE alert_id = '{alert_id}' LIMIT 1"
        )
        if df.empty:
            raise HTTPException(status_code=404, detail=f"Prescription for alert_id='{alert_id}' not found")
        row = df.iloc[0].to_dict()
        new_version = int(row["version"]) + 1
        created_dt = _normalize_dt(row["created_ts"])
        client.insert(
            PRESCRIPTIONS_TABLE,
            [
                [
                    str(row["alert_id"]),
                    created_dt,
                    new_version,
                    str(row["model_id"]),
                    str(row["verdict"]),
                    float(row["confidence"]),
                    str(row["external_context"]),
                    str(row["source_url"]),
                    str(row["reasoning"]),
                    str(row["projected_impact"]),
                    str(row["recommended_action"]),
                    str(row["safety_guardrails"]),
                    decision,
                    body.reviewer,
                    str(row["langfuse_trace_id"]),
                    float(row["estimated_cost_usd"]),
                ]
            ],
            column_names=[
                "alert_id",
                "created_ts",
                "version",
                "model_id",
                "verdict",
                "confidence",
                "external_context",
                "source_url",
                "reasoning",
                "projected_impact",
                "recommended_action",
                "safety_guardrails",
                "status",
                "reviewer",
                "langfuse_trace_id",
                "estimated_cost_usd",
            ],
        )
    finally:
        client.close()
    return {"alert_id": alert_id, "status": decision, "version": new_version, "reviewer": body.reviewer}


@app.get("/news/hurricane-alert", response_class=HTMLResponse)
def hurricane_news_page() -> str:
    """Simulated breaking-news weather bulletin page linked by Mistral Large 4 prescriptions."""
    now_str = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>ALERTE MÉTÉO ROUGE — Ouragan Atlas (Catégorie 3)</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 32px; }}
    .wrap {{ max-width: 780px; margin: 0 auto; background: #1e293b; border: 1px solid #334155; border-radius: 14px; overflow: hidden; box-shadow: 0 20px 50px rgba(0,0,0,0.4); }}
    .banner {{ background: linear-gradient(90deg, #b91c1c, #dc2626); padding: 18px 28px; display: flex; justify-content: space-between; align-items: center; }}
    .badge {{ background: #fef2f2; color: #991b1b; font-weight: 800; font-size: 12px; padding: 4px 10px; border-radius: 999px; letter-spacing: 0.06em; }}
    .content {{ padding: 28px; line-height: 1.65; }}
    h1 {{ margin: 0 0 8px 0; font-size: 26px; color: #ffffff; }}
    .meta {{ color: #94a3b8; font-size: 13px; margin-bottom: 20px; }}
    .box {{ background: #0f172a; border-left: 4px solid #f59e0b; padding: 16px 20px; border-radius: 8px; margin: 20px 0; }}
    ul {{ padding-left: 20px; }}
    li {{ margin-bottom: 8px; }}
    .footer {{ padding: 16px 28px; background: #0f172a; color: #64748b; font-size: 12px; border-top: 1px solid #334155; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="banner">
      <strong>MÉTÉO-INDUSTRIE · BULLETIN D'URGENCE</strong>
      <span class="badge">VIGILANCE ROUGE · CATÉGORIE 3</span>
    </div>
    <div class="content">
      <h1>Ouragan « Atlas » : rafales à 185 km/h et perturbations réseau autour du secteur thermique</h1>
      <div class="meta">Publié le {now_str} · Source : Centre National de Vigilance Météorologique &amp; Réseau Haute Tension</div>
      <p>
        L'ouragan <strong>Atlas</strong> (Catégorie 3) touche actuellement la zone côtière industrielle où est implantée la centrale thermique
        (boucles chaudière P1, turbine P2, prise d'eau P3 et couplage réseau HIL P4). Une chute barométrique brutale de
        <strong>-38 hPa en 45 minutes</strong> ainsi que des micro-coupures sur les lignes 225 kV sont signalées par les opérateurs réseau.
      </p>
      <div class="box">
        <strong>Impacts physiques attendus sur les capteurs SCADA/ICS :</strong>
        <ul>
          <li><strong>Chaudière (P1)</strong> : instabilités de pression (<code>P1_PCV01Z</code>, <code>P1_PCV02Z</code>, <code>P1_PIT01</code>) et variations rapides de débit (<code>P1_FT01</code>, <code>P1_FT03</code>) liées à la compensation de charge.</li>
          <li><strong>Turbine &amp; Réseau (P2 / P4)</strong> : fluctuations de charge électrique (<code>P4_ST_LD</code>, <code>P4_ST_PT01</code>) et vibrations transitoires.</li>
          <li><strong>Prise d'eau (P3)</strong> : hausse de turbidité et variation de pression/débit d'alimentation (<code>P3_LIT01</code>, <code>P3_PIT01</code>).</li>
        </ul>
      </div>
      <p>
        <strong>Consigne recommandée aux opérateurs :</strong> privilégier une <em>procédure tempête</em> (stabilisation progressive des vannes,
        mise en réserve tournante et surveillance renforcée) plutôt qu'un arrêt d'urgence cybersécurité, sauf preuve d'intrusion avérée.
      </p>
    </div>
    <div class="footer">
      Bulletin de démonstration — Projet Amont (Hackathon Ahead of Time · Mistral × ClickHouse).
    </div>
  </div>
</body>
</html>"""
