# /// script
# requires-python = ">=3.11"
# dependencies = ["langfuse==5.3.0"]
# ///
"""Publish the Timestral backtest (HAI 23.05 test1) to Langfuse, without recomputing it.

Reads `projects/amont/results/backtest_results.json` (written by Eliott's
`backtest_timestral.py`) and creates in Langfuse:

- Dataset `dam-backtest-hai-test1`: one item per attack episode (13 items),
  with the attack window and label. Item ids are fixed, so items are upserted.
- One experiment run per model, each at the rule recommended for that model in the JSON:
    dam-backtest-hai-test1-timestral-28m
    dam-backtest-hai-test1-timestral-209m
  Per-attack scores: detected (0/1), detection_delay_s, peak_excess_sigma.
  Run-level scores: precision, recall, event_f1, false_alarms, false_alarms_per_hour,
  median_delay_s, live_latency_ms.

Safe to re-run: items are upserted by id, and a run that already exists is
skipped (pass --force to add a new run with a timestamp suffix instead).
Nothing existing is ever deleted or modified.

Usage (credentials from LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL):
    uv run projects/backtest-langfuse/publish_backtest.py [--dry-run] [--force]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATASET = "dam-backtest-hai-test1"
RESULTS = Path(__file__).resolve().parents[1] / "amont" / "results" / "backtest_results.json"
RUN_SLUG = {
    "mistralai/Timestral-28M": "timestral-28m",
    "mistralai/Timestral-209M": "timestral-209m",
}


def item_id(ep: int) -> str:
    return f"{DATASET}-ep{ep:02d}"


def load_results(path: Path) -> dict:
    data = json.loads(path.read_text())
    for model_id, m in data["models"].items():
        eps = m.get("recommended_rule_episodes") or []
        if len(eps) != data["config"]["episodes_total"]:
            sys.exit(f"{model_id}: per-episode detail missing or incomplete in {path}")
    return data


def episodes(data: dict) -> list[dict]:
    """Attack windows, identical for every model (taken from the first one)."""
    first = next(iter(data["models"].values()))
    out = []
    for e in first["recommended_rule_episodes"]:
        start = datetime.strptime(e["start_ts"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        out.append(
            {
                "episode": e["episode"],
                "start_ts": start.isoformat(),
                "end_ts": (start + timedelta(seconds=e["duration_s"])).isoformat(),
                "duration_s": e["duration_s"],
            }
        )
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, default=RESULTS)
    ap.add_argument("--dry-run", action="store_true", help="print what would be published")
    ap.add_argument("--force", action="store_true", help="publish runs again under a new name")
    args = ap.parse_args()

    data = load_results(args.results)
    cfg = data["config"]
    eps = episodes(data)

    if args.dry_run:
        for model_id, m in data["models"].items():
            rule = next(r for r in m["rules"] if r["id"] == m["recommended_rule_id"])
            det = sum(e["detected"] for e in m["recommended_rule_episodes"])
            print(f"{model_id} rule={rule['id']} detected={det}/{len(eps)} "
                  f"false_alarms={rule['wakeups_false_alarm']} median_delay={rule['median_delay_s']}")
        return

    if "LANGFUSE_BASE_URL" in os.environ and "LANGFUSE_HOST" not in os.environ:
        os.environ["LANGFUSE_HOST"] = os.environ["LANGFUSE_BASE_URL"]
    from langfuse import Evaluation, Langfuse
    from langfuse.api.core.api_error import ApiError

    lf = Langfuse()

    # 1. Dataset (create once) + items (upsert by fixed id).
    try:
        ds = lf.api.datasets.get(dataset_name=DATASET)
    except ApiError as exc:
        if exc.status_code != 404:
            raise
        ds = lf.create_dataset(
            name=DATASET,
            description="Épisodes d'attaque HAI 23.05 test1 (barrage HIL). Backtest Timestral, projet Amont.",
            metadata={k: cfg[k] for k in ("calibration_split", "evaluation_split", "bucket_sec",
                                          "context_len", "horizon_sec", "eval_hours", "episodes_total")},
        )
    for e in eps:
        lf.create_dataset_item(
            dataset_name=DATASET,
            id=item_id(e["episode"]),
            input={"dataset": "HAI 23.05", "split": cfg["evaluation_split"], **e},
            expected_output={"label": "attack", "is_attack": True},
            metadata={"source": "projects/amont/results/backtest_results.json"},
        )
    dataset = lf.get_dataset(DATASET)

    # 2. One experiment run per model, built from the stored results (no recompute).
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for model_id, m in data["models"].items():
        run_name = f"{DATASET}-{RUN_SLUG.get(model_id, model_id.split('/')[-1].lower())}"
        existing = lf.api.experiments.list(from_start_time=since, name=run_name, dataset_id=ds.id, limit=1)
        if existing.data and not args.force:
            print(f"skip: run {run_name} already exists")
            continue
        if existing.data:
            run_name += "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        rule = next(r for r in m["rules"] if r["id"] == m["recommended_rule_id"])
        by_ep = {e["episode"]: e for e in m["recommended_rule_episodes"]}

        def task(*, item, by_ep=by_ep, rule=rule, **_):
            e = by_ep[item.input["episode"]]
            return {"rule": rule["rule"], "detected": e["detected"], "delay_s": e["delay_s"],
                    "peak_excess_sigma": e["peak_excess_q99"], "top_sensor": e["top_sensor"]}

        def item_scores(*, output, **_):
            scores = [
                Evaluation(name="detected", value=1.0 if output["detected"] else 0.0),
                Evaluation(name="peak_excess_sigma", value=float(output["peak_excess_sigma"]),
                           comment=f"capteur {output['top_sensor']}"),
            ]
            if output["delay_s"] is not None:
                scores.append(Evaluation(name="detection_delay_s", value=float(output["delay_s"])))
            return scores

        def run_scores(*, rule=rule, m=m, **_):
            fa = rule["wakeups_false_alarm"]
            return [
                Evaluation(name="precision", value=rule["wakeup_precision"],
                           comment=f"{rule['wakeups_true_attack']} vraies alertes / {rule['mistral_wakeups']} réveils"),
                Evaluation(name="recall", value=round(rule["episode_recall_pct"] / 100, 3),
                           comment=f"{rule['episodes_detected']}/{rule['episodes_total']} attaques détectées"),
                Evaluation(name="event_f1", value=rule["event_f1"]),
                Evaluation(name="false_alarms", value=float(fa)),
                Evaluation(name="false_alarms_per_hour", value=round(fa / cfg["eval_hours"], 3),
                           comment=f"{fa} fausses alertes sur {cfg['eval_hours']} h"),
                Evaluation(name="median_delay_s", value=float(rule["median_delay_s"])),
                Evaluation(name="live_latency_ms", value=float(m["live_tick_latency_ms"])),
            ]

        res = dataset.run_experiment(
            name=f"Backtest {model_id}",
            run_name=run_name,
            description=f"{model_id}, règle {rule['rule']}, HAI test1 ({cfg['eval_hours']} h)",
            task=task,
            evaluators=[item_scores],
            run_evaluators=[run_scores],
            max_concurrency=4,
            metadata={"model": model_id, "rule_id": rule["id"], "rule": rule["rule"],
                      "source": "projects/amont/results/backtest_results.json"},
        )
        print(f"published: {run_name} ({len(res.item_results)} items) {res.experiment_url or ''}")

    lf.flush()


if __name__ == "__main__":
    main()
