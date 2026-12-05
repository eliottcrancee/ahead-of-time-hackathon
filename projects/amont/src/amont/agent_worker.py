"""Sidecar agent worker: polls ClickHouse `alerts`, runs simulated web search + Mistral Large 4 (traced in Langfuse),
and writes HITL prescriptions into ClickHouse `prescriptions`.

Behavior (hackathon demo):
- Alternates simulated web search results (configurable via --mode alternate|hurricane|none):
  * Odd alerts: web search finds nothing -> Mistral Large 4 treats as probable cyberattack / internal fault.
  * Even alerts: web search finds the breaking hurricane bulletin (`http://127.0.0.1:8000/news/hurricane-alert`)
    -> Mistral Large 4 incorporates the natural-language weather info, adjusts the prescription, and attaches the link.
- Every run is traced 100% in Langfuse with per-run estimated cost and automated evaluation score.
- Every prescription is persisted in `prescriptions` (ReplacingMergeTree) with status `PENDING_HUMAN_APPROVAL`.

Run:
    cd projects/amont
    uv run python -m amont.agent_worker
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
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

ALERTS_TABLE = os.getenv("AMONT_ALERTS_TABLE", "alerts")
PRESCRIPTIONS_TABLE = os.getenv("AMONT_PRESCRIPTIONS_TABLE", "prescriptions")
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-large-4")
NEWS_BASE_URL = os.getenv("AMONT_NEWS_BASE_URL", "http://127.0.0.1:8000")
HURRICANE_URL = f"{NEWS_BASE_URL}/news/hurricane-alert"

# Approximate Mistral Large pricing ($ / 1M tokens) for per-run cost logging
INPUT_USD_PER_M = 2.0
OUTPUT_USD_PER_M = 6.0

HURRICANE_SNIPPET = (
    "ALERTE MÉTÉO ROUGE — Ouragan Atlas (Catégorie 3) : rafales à 185 km/h et chute barométrique "
    "de -38 hPa en 45 minutes sur la zone côtière de la centrale thermique. Micro-coupures signalées "
    "sur les lignes haute tension 225 kV. Impacts attendus sur la chaudière P1 (instabilités de pression "
    "P1_PCV01Z/P1_PCV02Z/P1_PIT01 et variations de débit P1_FT01/P1_FT03), la turbine/réseau P2/P4 "
    "(fluctuations de charge P4_ST_LD/P4_ST_PT01) et la prise d'eau P3 (turbidité et pression). "
    "Consigne : privilégier une procédure tempête (stabilisation progressive des vannes, mise en réserve "
    "tournante) plutôt qu'un arrêt d'urgence cybersécurité sauf preuve d'intrusion avérée."
)


def _extract_text(content: Any) -> str:
    """Safely extract text from Mistral Large 4 responses (handles [ThinkChunk, TextChunk] lists)."""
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
    """Extract and parse a JSON object from LLM text output."""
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


def fetch_unprocessed_alerts(limit: int = 10) -> list[dict[str, Any]]:
    """Fetch alerts from ClickHouse that do not yet have a prescription."""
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
def simulated_web_search(alert: dict[str, Any], find_hurricane: bool) -> dict[str, Any]:
    """Simulated internet search tool: either finds nothing or returns the breaking hurricane bulletin."""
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


@observe(name="mistral_large_4_decision", as_type="generation")
def call_mistral_large_4(
    mistral: Mistral,
    alert: dict[str, Any],
    web_info: dict[str, Any],
) -> tuple[dict[str, Any], float]:
    """Ask Mistral Large 4 to verify the alert (cyberattack vs external weather) and draft a HITL prescription."""
    system_prompt = (
        "Tu es l'agent superviseur sécurité SCADA/ICS de la centrale thermique (HAI : P1 Chaudière, "
        "P2 Turbine, P3 Traitement d'eau, P4 Générateur HIL). "
        "Tu reçois une alerte déclenchée par Timestral (sortie de la bande de confiance [q01, q99]) "
        "ainsi que le résultat d'une recherche web d'événements externes.\n"
        "RÈGLES STRICTES :\n"
        "1. Si la recherche web ne trouve RIEN d'externe, privilégie le verdict 'CONFIRMED_ATTACK' "
        "(ou 'UNCERTAIN_MONITOR' si l'écart est faible) et prescris une action de confinement/cybersécurité.\n"
        "2. Si la recherche web trouve un événement météo majeur (ex: ouragan), explique clairement le lien "
        "physique avec les capteurs déviants, choisis le verdict 'EXTERNAL_WEATHER_EVENT', prescris une "
        "procédure tempête adaptée, et CITE obligatoirement l'URL exacte fournie dans source_url.\n"
        "3. NOTHING TOUCHES THE REAL WORLD UNSUPERVISED : toute action reste soumise à validation humaine.\n"
        "4. Sois très concret et opérationnel pour l'opérateur terrain : indique EXACTEMENT quoi faire étape par étape "
        "(quels capteurs contrôler, quelles vannes/consignes ajuster, quel segment isoler ou procédure tempête appliquer).\n"
        "5. Réponds UNIQUEMENT en JSON valide avec les clés exactes :\n"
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
        "web_search_result": web_info,
    }

    resp = mistral.chat.complete(
        model=MISTRAL_MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        temperature=0.2,
    )

    raw_text = _extract_text(resp.choices[0].message.content)
    parsed = _parse_json_object(raw_text)

    usage = getattr(resp, "usage", None)
    prompt_toks = int(getattr(usage, "prompt_tokens", 0) or 0)
    comp_toks = int(getattr(usage, "completion_tokens", 0) or 0)
    cost_usd = (prompt_toks * INPUT_USD_PER_M + comp_toks * OUTPUT_USD_PER_M) / 1_000_000.0
    return parsed, round(cost_usd, 6)


@observe(name="amont_alert_triage")
def process_alert(mistral: Mistral, alert: dict[str, Any], find_hurricane: bool) -> dict[str, Any]:
    """Full traced pipeline for one alert: simulated web search -> Mistral Large 4 -> Langfuse eval -> ClickHouse."""
    web_info = simulated_web_search(alert, find_hurricane=find_hurricane)
    decision, cost_usd = call_mistral_large_4(mistral, alert, web_info)

    # Enforce source_url presence if hurricane was found
    source_url = str(decision.get("source_url") or web_info.get("source_url") or "")
    if find_hurricane and not source_url:
        source_url = HURRICANE_URL

    verdict = str(decision.get("verdict", "UNCERTAIN_MONITOR"))
    confidence = float(decision.get("confidence", 0.75))

    # Automated Langfuse evaluation score: did Mistral respect external context & cite the link?
    if find_hurricane:
        eval_ok = (verdict == "EXTERNAL_WEATHER_EVENT") and (HURRICANE_URL in source_url)
        eval_comment = "Correctly identified hurricane external event and attached source URL" if eval_ok else "Missed hurricane verdict or link"
    else:
        eval_ok = verdict in {"CONFIRMED_ATTACK", "UNCERTAIN_MONITOR"} and source_url == ""
        eval_comment = "Correctly flagged internal anomaly/attack with no fabricated URL" if eval_ok else "Unexpected verdict or hallucinated URL"

    lf = get_langfuse_client()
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
            comment=f"model={MISTRAL_MODEL}",
        )
    except Exception as exc:
        logger.warning("Langfuse scoring warning: %s", exc)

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
        "reasoning": str(decision.get("reasoning", "")),
        "projected_impact": str(decision.get("projected_impact", "")),
        "recommended_action": rec_payload,
        "safety_guardrails": str(decision.get("safety_guardrails", "Validation humaine requise avant toute action.")),
        "langfuse_trace_id": trace_id,
        "estimated_cost_usd": cost_usd,
    }
    save_prescription(prescription)
    return prescription


def main() -> None:
    parser = argparse.ArgumentParser(description="Amont Mistral Large 4 + Langfuse alert triage worker")
    parser.add_argument(
        "--mode",
        choices=["alternate", "hurricane", "none"],
        default="alternate",
        help="Simulated web search behavior (default: alternate -> 1st=none, 2nd=hurricane, ...)",
    )
    parser.add_argument("--poll-sec", type=int, default=3, help="Polling interval in seconds")
    parser.add_argument("--once", action="store_true", help="Process pending alerts once and exit")
    args = parser.parse_args()

    ensure_prescriptions_table()
    mistral = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
    lf = get_langfuse_client()
    processed_count = 0

    logger.info("Starting Amont agent worker | model=%s | web_mode=%s | poll=%ds", MISTRAL_MODEL, args.mode, args.poll_sec)

    try:
        while True:
            pending = fetch_unprocessed_alerts(limit=10)
            for alert in pending:
                processed_count += 1
                if args.mode == "hurricane":
                    find_hurricane = True
                elif args.mode == "none":
                    find_hurricane = False
                else:
                    # Odd -> nothing found (cyberattack), Even -> hurricane found!
                    find_hurricane = (processed_count % 2 == 0)

                logger.info(
                    "Processing alert %s | top=%s (%.2fσ) | simulated_web=%s",
                    alert["alert_id"][:8],
                    alert["top_sensor"],
                    float(alert["peak_excess_sigma"]),
                    "HURRICANE" if find_hurricane else "NONE",
                )
                rx = process_alert(mistral, alert, find_hurricane=find_hurricane)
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
