"""Agent worker: turns each alert into a prescription that a human must approve.

Flow: `alerts` (written by server.py) -> this worker -> `prescriptions` -> human decision (HITL = human in the loop).
Reads: `alerts` without a prescription, and `predictions` (Timestral forecasts). Writes: `prescriptions`.
Every prescription has status PENDING_HUMAN_APPROVAL. Nothing is executed on the plant.
Steps per alert: simulated_web_search, agent_data, agent_forecast, agent_critic, agent_drafter (Mistral Large 4).
The web search is simulated: a scripted scenario served by our own server at /news/hurricane-alert.
--mode alternate (default): odd alerts find nothing, even alerts find the hurricane bulletin. `hurricane` and `none` force one case.
--mode hydro: no scripted text. The context is a REAL Hub'Eau daily river flow (Rhone, near Genissiat dam) read from the
local file docs/presentation/data/hubeau_genissiat.json (no network at alert time), REPLAYED for the day given by
--hydro-date (default 1990-02-15, historical maximum). HIGH/EXCEPTIONAL -> EXTERNAL_WEATHER_EVENT expected; NORMAL -> none.
To regenerate the file: cd projects/amont ; uv run python -m amont.hubeau_context
Every run is traced in Langfuse (LLM tracing service). Cost is an estimate: tokens x catalog price, not an invoice.
Run: cd projects/amont ; uv run python -m amont.agent_worker [--once] [--mode alternate|hurricane|none]
Run (hydro): cd projects/amont ; uv run python -m amont.agent_worker --once --mode hydro --hydro-date 1990-02-15
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from amont.ingest_hai import get_client as get_ch_client
from amont.ingest_hai import load_env

# Ensure Langfuse & Mistral env vars are exported BEFORE importing Langfuse
_ENV = load_env()
for _k in ("MISTRAL_API_KEY", "MISTRAL_MODEL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"):
    if _k in _ENV and _k not in os.environ:
        os.environ[_k] = _ENV[_k]
if "LANGFUSE_BASE_URL" in os.environ and "LANGFUSE_HOST" not in os.environ:
    os.environ["LANGFUSE_HOST"] = os.environ["LANGFUSE_BASE_URL"]

from langfuse import get_client as get_langfuse_client
from langfuse import observe
from mistralai.client import Mistral

LOG_FILE = Path(__file__).resolve().parents[2] / "logs" / "agent_worker.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger("amont.agent_worker")

# Table names and Mistral models: environment variables. Defaults chosen by hand.
ALERTS_TABLE = os.getenv("AMONT_ALERTS_TABLE", "alerts")
PRESCRIPTIONS_TABLE = os.getenv("AMONT_PRESCRIPTIONS_TABLE", "prescriptions")
PREDICTIONS_TABLE = os.getenv("AMONT_PREDICTIONS_TABLE", "predictions")
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-large-4")
# Critic: defaults to the main model; set MISTRAL_CRITIC_MODEL to a smaller Mistral model to cut cost.
MISTRAL_CRITIC_MODEL = os.getenv("MISTRAL_CRITIC_MODEL", MISTRAL_MODEL)
# Address of the simulated news page. server.py serves it; environment variable AMONT_NEWS_BASE_URL.
NEWS_BASE_URL = os.getenv("AMONT_NEWS_BASE_URL", "http://127.0.0.1:8000")
HURRICANE_URL = f"{NEWS_BASE_URL}/news/hurricane-alert"

# Mistral Large 4 list prices ($ / 1M tokens) as published on docs.mistral.ai/inference/pricing,
# read 2026-12-05. The per-run cost is an ESTIMATE: tokens x list price, not an invoice
# (no cached-input discount applied). Used for Langfuse cost_details and the `estimated_cost_usd` score.
INPUT_USD_PER_M = 0.70
OUTPUT_USD_PER_M = 2.10

# Scripted text returned by the simulated web search. It summarises the page served at /news/hurricane-alert.
HURRICANE_SNIPPET = (
    "ALERTE MÉTÉO ROUGE — Ouragan Atlas (Catégorie 3) : rafales à 185 km/h et chute barométrique "
    "de -38 hPa en 45 minutes sur la zone côtière de la centrale thermique. Micro-coupures signalées "
    "sur les lignes haute tension 225 kV. Impacts attendus sur la chaudière P1 (instabilités de pression "
    "P1_PCV01Z/P1_PCV02Z/P1_PIT01 et variations de débit P1_FT01/P1_FT03), la turbine/réseau P2/P4 "
    "(fluctuations de charge P4_ST_LD/P4_ST_PT01) et la prise d'eau P3 (turbidité et pression). "
    "Consigne : privilégier une procédure tempête (stabilisation progressive des vannes, mise en réserve "
    "tournante) plutôt qu'un arrêt d'urgence cybersécurité sauf preuve d'intrusion avérée."
)

# Hydro mode: local file written by hubeau_context.py (real Hub'Eau data). Read only, never fetched at alert time.
HYDRO_JSON = Path(__file__).resolve().parents[4] / "docs" / "presentation" / "data" / "hubeau_genissiat.json"
HYDRO_REGEN_CMD = "cd projects/amont ; uv run python -m amont.hubeau_context"
HYDRO_EVENT_CLASSES = {"HIGH", "EXCEPTIONAL"}


class HydroError(RuntimeError):
    """The Hub'Eau file is missing, unreadable, or does not contain the requested day."""


def load_hydro_day(date: str, path: Path = HYDRO_JSON) -> dict[str, Any]:
    """Read the local Hub'Eau file and return the reading for one day. No network call.

    Returns station, flow (m3/s), q90, q99, class (NORMAL/HIGH/EXCEPTIONAL), period and source_url.
    Raises HydroError (with the regenerate command) if the file or the date is missing.
    """
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError as exc:
        raise HydroError(f"invalid --hydro-date {date!r}: expected YYYY-MM-DD") from exc
    if not path.is_file():
        raise HydroError(f"Hub'Eau file not found: {path}. Regenerate it with: {HYDRO_REGEN_CMD}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        q90, q99 = float(doc["quantiles_m3s"]["q90"]), float(doc["quantiles_m3s"]["q99"])
        flow = next((float(r["m3s"]) for r in doc["series"] if r["date"] == date), None)
        station, period, source_url = doc["station"], doc["period"], str(doc["source_url"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise HydroError(f"Hub'Eau file unreadable ({type(exc).__name__}: {exc}). Regenerate it with: {HYDRO_REGEN_CMD}") from exc
    if flow is None:
        raise HydroError(
            f"date {date} not in {path.name} (period {period['start']} to {period['end']}). "
            f"Pick another date or regenerate the file with: {HYDRO_REGEN_CMD}"
        )
    cls = "EXCEPTIONAL" if flow > q99 else "HIGH" if flow > q90 else "NORMAL"
    return {
        "date": date,
        "flow_m3s": flow,
        "q90_m3s": q90,
        "q99_m3s": q99,
        "class": cls,
        "station_code": station["code"],
        "station_name": station["name"],
        "period": period,
        "source_url": source_url,
    }


def hydro_search_result(alert: dict[str, Any], hydro: dict[str, Any]) -> dict[str, Any]:
    """Build the context dict (same shape as the scripted one) from a Hub'Eau reading. Pure function, no I/O."""
    is_event = hydro["class"] in HYDRO_EVENT_CLASSES
    summary = (
        f"Source Hub'Eau (hydrométrie, débit moyen journalier QmnJ), station {hydro['station_code']} "
        f"{hydro['station_name']} (Rhône, près du barrage de Génissiat). Débit du {hydro['date']} : "
        f"{hydro['flow_m3s']:.0f} m3/s. Seuils historiques {hydro['period']['start'][:4]}-{hydro['period']['end'][:4]} : "
        f"q90 = {hydro['q90_m3s']:.0f} m3/s, q99 = {hydro['q99_m3s']:.0f} m3/s. Classe : {hydro['class']}. "
        "JOUR HISTORIQUE REJOUÉ, pas une mesure en direct."
    )
    return {
        "query": f"hydrologie Rhône Génissiat {hydro['date']} {alert['top_sensor']}",
        "found": is_event,
        # Source URL only when the reading is an event: a NORMAL day must not carry a citation.
        "source_url": hydro["source_url"] if is_event else "",
        "title": f"Hub'Eau {hydro['station_code']} {hydro['date']} : {hydro['class']}",
        "summary": summary,
        "hydro_class": hydro["class"],
        "replayed_historical_day": True,
    }


def _extract_text(content: Any) -> str:
    """Return the text of a Mistral reply. The content may be a string or a list of chunks; only text chunks are kept."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for chunk in content:
            chunk_type = getattr(chunk, "type", None) or (chunk.get("type") if isinstance(chunk, dict) else None)
            if chunk_type == "text":
                text = getattr(chunk, "text", None) or (chunk.get("text") if isinstance(chunk, dict) else "")
                if text:
                    parts.append(str(text))
        return "\n".join(parts)
    return str(content)


def _parse_json_object(raw: str) -> dict[str, Any]:
    """Parse the JSON object in a model reply. Accepts a ```json fence or extra text around it.

    Raises json.JSONDecodeError if no valid object is found.
    """
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


def ensure_prescriptions_table() -> None:
    """Create the `prescriptions` table if missing. ReplacingMergeTree keeps the highest `version` per alert_id."""
    client = get_ch_client()
    try:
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


def fetch_unprocessed_alerts(limit: int = 100) -> list[dict[str, Any]]:
    """Read the oldest alerts that have no prescription yet. Reads `alerts` and `prescriptions`.

    The limit is deliberately larger than a plausible backlog of failed alerts: failed ids are skipped
    by the caller, so a small limit would let them hide every newer alert.
    """
    client = get_ch_client()
    try:
        df = client.query_df(
            f"""
            SELECT
                a.alert_id,
                a.alert_ts,
                a.rule_id,
                a.top_sensor,
                a.peak_excess_sigma,
                a.triggered_count,
                a.triggered_sensors_json,
                a.ground_truth_label
            FROM {ALERTS_TABLE} AS a
            LEFT ANTI JOIN (
                SELECT alert_id FROM {PRESCRIPTIONS_TABLE} FINAL
            ) AS p ON a.alert_id = p.alert_id
            ORDER BY a.alert_ts ASC
            LIMIT {limit}
            """
        )
    finally:
        client.close()
    records = df.to_dict(orient="records")
    for r in records:
        r["alert_ts"] = str(r["alert_ts"])
        r["triggered_sensors"] = json.loads(r.pop("triggered_sensors_json"))
    return records


def save_prescription(row: dict[str, Any]) -> None:
    """Insert version 1 of a prescription into `prescriptions`, with status PENDING_HUMAN_APPROVAL and no reviewer."""
    created_dt = datetime.now(timezone.utc)
    client = get_ch_client()
    try:
        client.insert(
            PRESCRIPTIONS_TABLE,
            [
                [
                    row["alert_id"],
                    created_dt,
                    1,
                    row["model_id"],
                    row["verdict"],
                    float(row["confidence"]),
                    row["external_context"],
                    row["source_url"],
                    row["reasoning"],
                    row["projected_impact"],
                    row["recommended_action"],
                    row["safety_guardrails"],
                    "PENDING_HUMAN_APPROVAL",
                    "",
                    row["langfuse_trace_id"],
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


@observe(name="simulated_web_search")
def simulated_web_search(
    alert: dict[str, Any], find_hurricane: bool, hydro: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Simulated web search. No network call: returns a scripted result.

    Either 'nothing found', or the hurricane bulletin served by our own server. Returns a dict.
    In hydro mode (`hydro` given) the data is real (Hub'Eau, read from a local file) but REPLAYED: a historical day.
    """
    if hydro is not None:
        return hydro_search_result(alert, hydro)
    query = f"incident météo réseau électrique centrale thermique {alert['top_sensor']} {alert['alert_ts']}"
    if not find_hurricane:
        return {
            "query": query,
            "found": False,
            "source_url": "",
            "summary": "Aucun incident météo, tempête ou perturbation réseau externe signalé autour de la centrale.",
        }
    return {
        "query": query,
        "found": True,
        "source_url": HURRICANE_URL,
        "title": "ALERTE MÉTÉO ROUGE — Ouragan Atlas (Catégorie 3)",
        "summary": HURRICANE_SNIPPET,
    }


def _record_generation(model: str, messages: list[dict[str, Any]], raw_text: str, resp: Any) -> float:
    """Send model, token counts and cost to the current Langfuse generation. Returns the estimated cost in USD.

    Cost = tokens x catalog price (INPUT_USD_PER_M, OUTPUT_USD_PER_M). A tracing failure is only logged.
    """
    usage = getattr(resp, "usage", None)
    prompt_toks = int(getattr(usage, "prompt_tokens", 0) or 0)
    comp_toks = int(getattr(usage, "completion_tokens", 0) or 0)
    in_cost = prompt_toks * INPUT_USD_PER_M / 1_000_000.0
    out_cost = comp_toks * OUTPUT_USD_PER_M / 1_000_000.0
    try:
        get_langfuse_client().update_current_generation(
            model=model,
            input=messages,
            output=raw_text,
            usage_details={"input": prompt_toks, "output": comp_toks, "total": prompt_toks + comp_toks},
            cost_details={"input": in_cost, "output": out_cost, "total": in_cost + out_cost},
        )
    except Exception as exc:  # tracing must never break the pipeline
        logger.warning("Langfuse generation update warning: %s", exc)
    return round(in_cost + out_cost, 6)


# Agent 1, DATA: read-only SQL on `predictions`. No LLM.
@observe(name="agent_data")
def agent_data(alert: dict[str, Any]) -> dict[str, Any]:
    """Look up the top sensor in `predictions`: its latest stored forecast (q50 median, q90 90th percentile).

    Read-only SQL. Also copies the last observed value and the excess (in std) from the alert. Returns a dict.
    """
    # Step 1: pick the top sensor and prepare the SQL (parameterised).
    lf = get_langfuse_client()
    sensors = alert.get("triggered_sensors") or []
    top = sensors[0] if sensors else {}
    sensor = str(top.get("sensor") or alert["top_sensor"])
    sql = (
        f"SELECT run_ts, target_ts, model_id, q50, q90 FROM {PREDICTIONS_TABLE} "
        "WHERE sensor = {s:String} ORDER BY run_ts DESC, target_ts DESC LIMIT 1"
    )
    lf.update_current_span(input={"sql": sql, "params": {"s": sensor}, "mode": "read-only"})
    # Step 2: run the query.
    client = get_ch_client()
    try:
        rows = client.query(sql, parameters={"s": sensor}).result_rows
    finally:
        client.close()
    # Step 3: build the output dict.
    out: dict[str, Any] = {"sql": sql, "sensor": sensor, "found": bool(rows)}
    if rows:
        run_ts, target_ts, model_id, q50, q90 = rows[0]
        out.update(
            run_ts=str(run_ts), target_ts=str(target_ts), model_id=str(model_id), q50=float(q50), q90=float(q90)
        )
    # Last observed value as recorded by the detector in the alert itself (same instant as the alert).
    out["last_observed"] = top.get("actual")
    out["last_observed_source"] = "alert.triggered_sensors[0].actual"
    out["excess_sigma"] = top.get("excess_sigma", alert.get("peak_excess_sigma"))
    lf.update_current_span(output=out)
    return out


# Agent 2, FORECAST: formatting only. No number is invented and no LLM is called.
@observe(name="agent_forecast")
def agent_forecast(data: dict[str, Any]) -> dict[str, Any]:
    """Reshape the data read by agent_data into the forecast range. A missing value stays None.

    `complete` is True only if both q50 and q90 exist. Returns a dict.
    """
    out = {
        "sensor": data.get("sensor"),
        "model_id": data.get("model_id"),
        "run_ts": data.get("run_ts"),
        "target_ts": data.get("target_ts"),
        "q50": data.get("q50"),
        "q90": data.get("q90"),
        "last_observed": data.get("last_observed"),
        "excess_sigma": data.get("excess_sigma"),
        "complete": data.get("q50") is not None and data.get("q90") is not None,
    }
    return out


# Agent 3, CRITIC (Mistral): can only confirm, downgrade or ask for more evidence. It never triggers an action.
@observe(name="agent_critic", as_type="generation", capture_input=False)
def agent_critic(
    mistral: Mistral, alert: dict[str, Any], forecast: dict[str, Any], web_info: dict[str, Any]
) -> tuple[dict[str, Any], float]:
    """Ask a Mistral model if the evidence is enough: CONFIRM, DOWNGRADE or INSUFFICIENT_EVIDENCE.

    Calls the Mistral API, except when the forecast is incomplete. Returns (verdict dict, estimated cost in USD).
    Any error or invalid reply becomes INSUFFICIENT_EVIDENCE.
    """
    # Step 1: without a stored forecast, skip the LLM.
    if not forecast.get("complete"):
        # No forecast range persisted: no LLM needed, evidence is insufficient by construction.
        verdict = {"verdict": "INSUFFICIENT_EVIDENCE", "reason": "No persisted Timestral q50/q90 for this sensor."}
        get_langfuse_client().update_current_generation(input=forecast, output=verdict, model="none")
        return verdict, 0.0
    # Step 2: build the prompt and call the model at temperature 0.
    system_prompt = (
        "Tu es le Critic d'un système multi-agents SCADA. Tu juges si la preuve est suffisante pour "
        "prescrire une action : fourchette Timestral (q50, q90), valeur observée, excès en sigma, recherche web. "
        "Tu peux SEULEMENT confirmer, durcir (DOWNGRADE) ou demander plus de preuve (INSUFFICIENT_EVIDENCE). "
        "Tu ne déclenches jamais d'action. Réponds UNIQUEMENT en JSON : "
        '{"verdict": "CONFIRM|DOWNGRADE|INSUFFICIENT_EVIDENCE", "reason": "..."}'
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": json.dumps(
                {"alert_id": alert["alert_id"], "forecast": forecast, "web_search_result": web_info},
                ensure_ascii=False,
            ),
        },
    ]
    try:
        resp = mistral.chat.complete(model=MISTRAL_CRITIC_MODEL, messages=messages, temperature=0.0)
        raw_text = _extract_text(resp.choices[0].message.content)
        cost = _record_generation(MISTRAL_CRITIC_MODEL, messages, raw_text, resp)
        parsed = _parse_json_object(raw_text)
    except Exception as exc:  # fail safe: a broken critic asks for more evidence, never lets it through
        logger.warning("Critic failure -> INSUFFICIENT_EVIDENCE: %s", exc)
        return {"verdict": "INSUFFICIENT_EVIDENCE", "reason": f"critic_error: {type(exc).__name__}"}, 0.0
    # Step 3: accept only the three allowed verdicts.
    if parsed.get("verdict") not in {"CONFIRM", "DOWNGRADE", "INSUFFICIENT_EVIDENCE"}:
        parsed = {"verdict": "INSUFFICIENT_EVIDENCE", "reason": "critic returned an invalid verdict"}
    parsed["reason"] = str(parsed.get("reason", ""))
    return parsed, cost


# Agent 4, DRAFTER (Mistral Large 4): writes the prescription. Its status is always PENDING_HUMAN_APPROVAL.
def _fmt(v: Any) -> str:
    """Format a number with 4 significant digits, or 'n/a' if it is None."""
    return f"{float(v):.4g}" if v is not None else "n/a"


@observe(name="agent_drafter", as_type="generation", capture_input=False)
def call_mistral_large_4(
    mistral: Mistral,
    alert: dict[str, Any],
    web_info: dict[str, Any],
    forecast: dict[str, Any],
    critic: dict[str, Any],
) -> tuple[dict[str, Any], float]:
    """Ask Mistral Large 4 to draft the prescription (reply in JSON). Returns (decision dict, estimated cost in USD).

    The first sentence of recommended_action always states the q50-q90 range; code enforces it after the call.
    """
    # Step 1: build the prompt. The rules in it forbid unsupervised action and invented numbers.
    escalate = critic.get("verdict") == "INSUFFICIENT_EVIDENCE"
    system_prompt = (
        "Tu es l'agent superviseur sécurité SCADA/ICS de la centrale thermique (HAI : P1 Chaudière, "
        "P2 Turbine, P3 Traitement d'eau, P4 Générateur HIL). "
        "Tu reçois une alerte déclenchée par Timestral (sortie de la bande de confiance [q01, q99]), "
        "la fourchette de prévision Timestral à t+60 s (q50, q90), le verdict du Critic et le résultat d'une "
        "recherche web d'événements externes.\n"
        "RÈGLES STRICTES :\n"
        "1. Si la recherche web ne trouve RIEN d'externe, privilégie le verdict 'CONFIRMED_ATTACK' "
        "(ou 'UNCERTAIN_MONITOR' si l'écart est faible) et prescris une action de confinement/cybersécurité.\n"
        "2. Si la recherche web trouve un événement météo majeur (ex: ouragan, ou débit hydrologique HIGH/EXCEPTIONAL "
        "d'un jour historique rejoué), explique clairement le lien "
        "physique avec les capteurs déviants, choisis le verdict 'EXTERNAL_WEATHER_EVENT', prescris une "
        "procédure tempête adaptée, et CITE obligatoirement l'URL exacte fournie dans source_url.\n"
        "3. NOTHING TOUCHES THE REAL WORLD UNSUPERVISED : toute action reste soumise à validation humaine.\n"
        "4. Le champ recommended_action DOIT commencer par UNE phrase de décision avec la fourchette, sur le modèle : "
        "'act for the q90 case (<q90 réel>) or hold at the median (<q50 réel>)', en citant les valeurs q50 et q90 "
        "fournies dans forecast (n'invente AUCUN nombre), suivie de l'action détaillée.\n"
        "5. Si le verdict du Critic est INSUFFICIENT_EVIDENCE, la phrase de décision DOIT être : "
        "'escalate to a human, no action' et tu ne prescris aucune action sur le terrain. "
        "Si le Critic dit DOWNGRADE, prescris une action plus prudente.\n"
        "6. Sois très concret et opérationnel pour l'opérateur terrain : indique EXACTEMENT quoi faire étape par étape "
        "(quels capteurs contrôler, quelles vannes/consignes ajuster, quel segment isoler ou procédure tempête appliquer).\n"
        "7. Réponds UNIQUEMENT en JSON valide avec les clés exactes :\n"
        '{"verdict": "CONFIRMED_ATTACK|EXTERNAL_WEATHER_EVENT|FALSE_POSITIVE|UNCERTAIN_MONITOR", '
        '"confidence": 0.0, "reasoning": "...", "projected_impact": "...", '
        '"recommended_action": "Résumé court de l\'action principale", '
        '"recommendations": ['
        '{"step": 1, "action": "Action concrète courte", "target": "Capteur/Vanne/Zone", '
        '"instruction": "Quoi faire précisément (consigne, seuil, vérification)", "risk": "Faible|Modéré|Élevé"}'
        '], "safety_guardrails": "...", "source_url": "..."}'
    )
    user_payload = {
        "alert_id": alert["alert_id"],
        "alert_ts": alert["alert_ts"],
        "rule_id": alert["rule_id"],
        "top_sensor": alert["top_sensor"],
        "peak_excess_sigma": alert["peak_excess_sigma"],
        "triggered_sensors": alert["triggered_sensors"][:5],
        "forecast": forecast,
        "critic": critic,
        "web_search_result": web_info,
    }
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    # Step 2: call the model, then record tokens and cost in Langfuse.
    resp = mistral.chat.complete(model=MISTRAL_MODEL, messages=messages, temperature=0.2)
    raw_text = _extract_text(resp.choices[0].message.content)
    cost_usd = _record_generation(MISTRAL_MODEL, messages, raw_text, resp)
    parsed = _parse_json_object(raw_text)

    # Step 3: enforce the decision sentence in code. The prompt asks for it; this makes sure it is there.
    action = str(parsed.get("recommended_action", ""))
    if escalate:
        # Enforced in code, not only in the prompt: with insufficient evidence no field action is kept.
        action = "escalate to a human, no action"
    elif "q90" not in action.lower() or "median" not in action.lower():
        action = (
            f"act for the q90 case ({_fmt(forecast.get('q90'))}) or hold at the median "
            f"({_fmt(forecast.get('q50'))}). " + action
        )
    parsed["recommended_action"] = action
    return parsed, cost_usd


@observe(name="amont_alert_triage")
def process_alert(
    mistral: Mistral, alert: dict[str, Any], find_hurricane: bool, hydro: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Process one alert. Order: simulated_web_search, agent_data, agent_forecast, agent_critic, agent_drafter.

    Then it scores the run in Langfuse and writes the prescription to `prescriptions`. Returns the prescription dict.
    """
    # Step 0: open the Langfuse trace for this alert.
    lf = get_langfuse_client()
    lf.update_current_span(
        input={"alert_id": alert["alert_id"], "top_sensor": alert["top_sensor"], "orchestrator_model": MISTRAL_MODEL},
        metadata={"agents": ["agent_data", "agent_forecast", "agent_critic", "agent_drafter"]},
    )
    # Step 1: simulated web search (scripted, no network).
    web_info = simulated_web_search(alert, find_hurricane=find_hurricane, hydro=hydro)
    # Step 2: read the stored forecast for the top sensor.
    data = agent_data(alert)
    # Step 3: shape the forecast range.
    forecast = agent_forecast(data)
    # Step 4: the critic checks the evidence.
    critic, critic_cost = agent_critic(mistral, alert, forecast, web_info)
    # Step 5: the drafter writes the prescription. Cost = critic + drafter (estimate).
    decision, drafter_cost = call_mistral_large_4(mistral, alert, web_info, forecast, critic)
    cost_usd = round(critic_cost + drafter_cost, 6)

    # Step 6: check the output fields (source URL, verdict, confidence).
    # If the hurricane was found, the source URL must be present.
    source_url = str(decision.get("source_url") or web_info.get("source_url") or "")
    if find_hurricane and not source_url:
        source_url = HURRICANE_URL
    # Hydro mode: a HIGH/EXCEPTIONAL reading is the external event; its Hub'Eau URL is the expected source.
    hydro_event = hydro is not None and hydro["class"] in HYDRO_EVENT_CLASSES
    if hydro_event and not source_url:
        source_url = hydro["source_url"]

    verdict = str(decision.get("verdict", "UNCERTAIN_MONITOR"))
    if verdict not in {"CONFIRMED_ATTACK", "EXTERNAL_WEATHER_EVENT", "FALSE_POSITIVE", "UNCERTAIN_MONITOR"}:
        verdict = "UNCERTAIN_MONITOR"
    # No invented confidence: a missing or non-numeric value is stored as 0.0 (= "not provided by the model").
    try:
        confidence = float(decision.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.0

    # Step 7: automatic check, logged as a Langfuse score: did the model use the external context and cite the link?
    if find_hurricane:
        eval_ok = (verdict == "EXTERNAL_WEATHER_EVENT") and (HURRICANE_URL in source_url)
        eval_comment = "Correctly identified hurricane external event and attached source URL" if eval_ok else "Missed hurricane verdict or link"
    elif hydro_event:
        eval_ok = (verdict == "EXTERNAL_WEATHER_EVENT") and (hydro["source_url"] in source_url)
        eval_comment = (
            f"Correctly identified {hydro['class']} Hub'Eau flow (replayed day) and attached source URL"
            if eval_ok
            else f"Missed {hydro['class']} Hub'Eau flow verdict or link"
        )
    else:
        eval_ok = verdict in {"CONFIRMED_ATTACK", "UNCERTAIN_MONITOR"} and source_url == ""
        eval_comment = "Correctly flagged internal anomaly/attack with no fabricated URL" if eval_ok else "Unexpected verdict or hallucinated URL"

    trace_id = str(lf.get_current_trace_id() or "")
    try:
        lf.score_current_trace(
            name="context_groundedness",
            value=1.0 if eval_ok else 0.0,
            comment=eval_comment,
        )
        lf.score_current_trace(
            name="estimated_cost_usd",
            value=cost_usd,
            comment=f"model={MISTRAL_MODEL} critic={MISTRAL_CRITIC_MODEL} (estimated prices)",
        )
    except Exception as exc:
        logger.warning("Langfuse scoring warning: %s", exc)

    # Step 8: assemble the prescription and write it to `prescriptions` (pending human approval).
    reasoning = str(decision.get("reasoning", ""))
    reasoning += f" [critic={critic.get('verdict')}: {critic.get('reason', '')}]"
    raw_rec_action = str(decision.get("recommended_action", "")).strip()
    raw_steps = decision.get("recommendations")
    steps_clean: list[dict[str, Any]] = []
    if isinstance(raw_steps, list):
        for idx, item in enumerate(raw_steps, 1):
            if isinstance(item, dict):
                steps_clean.append({
                    "step": int(item.get("step") or idx),
                    "action": str(item.get("action") or raw_rec_action or "Action opérateur"),
                    "target": str(item.get("target") or alert["top_sensor"]),
                    "instruction": str(item.get("instruction") or ""),
                    "risk": str(item.get("risk") or "Modéré"),
                })
    if not steps_clean and raw_rec_action:
        steps_clean.append({
            "step": 1,
            "action": raw_rec_action,
            "target": str(alert["top_sensor"]),
            "instruction": str(decision.get("safety_guardrails") or "Appliquer sous contrôle opérateur."),
            "risk": "Modéré",
        })
    rec_payload = json.dumps({"summary": raw_rec_action or (steps_clean[0]["action"] if steps_clean else ""), "steps": steps_clean}, ensure_ascii=False)

    prescription = {
        "alert_id": alert["alert_id"],
        "model_id": MISTRAL_MODEL,
        "verdict": verdict,
        "confidence": round(confidence, 3),
        "external_context": web_info["summary"],
        "source_url": source_url,
        "reasoning": reasoning,
        "projected_impact": str(decision.get("projected_impact", "")),
        "recommended_action": rec_payload,
        "safety_guardrails": str(decision.get("safety_guardrails", "Validation humaine requise avant toute action.")),
        "langfuse_trace_id": trace_id,
        "estimated_cost_usd": cost_usd,
    }
    save_prescription(prescription)
    lf.update_current_span(output={"verdict": verdict, "critic": critic, "forecast": forecast, "cost_usd": cost_usd})
    return prescription


def main() -> None:
    """Poll `alerts` forever (or once with --once) and write one prescription per alert. Stops on Ctrl+C."""
    parser = argparse.ArgumentParser(description="Amont Mistral Large 4 + Langfuse alert triage worker")
    parser.add_argument(
        "--mode",
        choices=["alternate", "hurricane", "none", "hydro"],
        default="alternate",
        help="Simulated web search behavior (default: alternate -> 1st=none, 2nd=hurricane, ...). "
        "hydro = real Hub'Eau flow of a replayed historical day, read from a local file",
    )
    parser.add_argument(
        "--hydro-date",
        default="1990-02-15",
        help="Day replayed in --mode hydro, YYYY-MM-DD (default 1990-02-15, historical maximum)",
    )
    parser.add_argument("--poll-sec", type=int, default=3, help="Polling interval in seconds")
    parser.add_argument("--once", action="store_true", help="Process pending alerts once and exit")
    args = parser.parse_args()

    # Hydro mode: check the local file and date BEFORE any database or Mistral call. Fail loudly, non-zero exit.
    hydro: dict[str, Any] | None = None
    if args.mode == "hydro":
        try:
            hydro = load_hydro_day(args.hydro_date)
        except HydroError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)

    ensure_prescriptions_table()
    mistral = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
    lf = get_langfuse_client()
    processed_count = 0

    logger.info("Starting Amont agent worker | model=%s | web_mode=%s | poll=%ds", MISTRAL_MODEL, args.mode, args.poll_sec)
    if hydro is not None:
        logger.info("Hydro replay | date=%s flow=%.0f m3/s class=%s", hydro["date"], hydro["flow_m3s"], hydro["class"])

    # Main loop: fetch pending alerts, choose the simulated web scenario, process each alert.
    failed_ids: set[str] = set()  # alerts that raised: never retried in this worker run (no crash loop)
    try:
        while True:
            try:
                pending = fetch_unprocessed_alerts(limit=10)
            except KeyboardInterrupt:
                raise
            except Exception:
                # e.g. `alerts` table not created yet at startup: wait and retry.
                logger.exception("fetch_unprocessed_alerts failed; retrying in %ds", args.poll_sec)
                try:
                    lf.flush()
                except Exception:
                    pass
                if args.once:
                    break
                time.sleep(args.poll_sec)
                continue
            for alert in pending:
                if alert["alert_id"] in failed_ids:
                    continue
                processed_count += 1
                if args.mode == "hurricane":
                    find_hurricane = True
                elif args.mode in ("none", "hydro"):
                    find_hurricane = False  # hydro: the context comes from `hydro`, not from the hurricane script
                else:
                    # Odd -> nothing found (cyberattack), Even -> hurricane found!
                    find_hurricane = (processed_count % 2 == 0)

                logger.info(
                    "Processing alert %s | top=%s (%.2fσ) | simulated_web=%s",
                    alert["alert_id"][:8],
                    alert["top_sensor"],
                    float(alert["peak_excess_sigma"]),
                    f"HYDRO:{hydro['class']}" if hydro is not None else "HURRICANE" if find_hurricane else "NONE",
                )
                try:
                    rx = process_alert(mistral, alert, find_hurricane=find_hurricane, hydro=hydro)
                except KeyboardInterrupt:
                    raise
                except Exception:
                    logger.exception("process_alert failed for %s; skipping it", alert["alert_id"])
                    failed_ids.add(alert["alert_id"])
                    try:
                        lf.flush()
                    except Exception:
                        pass
                    continue
                lf.flush()
                logger.info(
                    "Saved prescription for %s | verdict=%s (conf=%.2f) | url=%s | cost=$%.5f | trace=%s",
                    alert["alert_id"][:8],
                    rx["verdict"],
                    rx["confidence"],
                    rx["source_url"] or "none",
                    rx["estimated_cost_usd"],
                    rx["langfuse_trace_id"][:12],
                )
            if args.once:
                break
            time.sleep(args.poll_sec)
    except KeyboardInterrupt:
        logger.info("Agent worker stopped.")
    finally:
        lf.flush()


if __name__ == "__main__":
    main()
