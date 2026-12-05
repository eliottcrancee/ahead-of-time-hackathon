"""Strictly causal rolling-origin benchmark comparing Timestral-28M vs Timestral-209M on HAI 23.05 (test1).

Protocol (zero temporal leakage):
1. Select continuous active sensors and compute per-sensor std strictly on `train1` (normal regime).
2. Run rolling-origin probabilistic forecasts on unseen `test1` (10s buckets, context=256 [42.7 min], horizon=6 [1 min]).
3. Compare forecast quality (MAE vs naive, pinball loss, [q10, q90] & [q01, q99] coverage),
   CPU live-tick latency, and real-time attack detection delay (min / median / mean / max seconds).
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

import numpy as np
from timestral import TimestralForecaster

from amont.ingest_hai import get_client

DEFAULT_MODELS = ["mistralai/Timestral-28M", "mistralai/Timestral-209M"]
BUCKET_SEC = 10
CONTEXT_LEN = 256   # 256 * 10s = 42.7 min
HORIZON = 6         # 6 * 10s = 1 min ahead
STRIDE = 6          # non-overlapping 1-min windows
COOLDOWN_STEPS = 12  # 2 min cooldown between Mistral Large 4 wakeups

RESULTS_PATH = Path(__file__).resolve().parent / "results" / "backtest_results.json"


def pinball_loss(y: np.ndarray, q_hat: np.ndarray, q: float) -> float:
    diff = y - q_hat
    return float(np.mean(np.maximum(q * diff, (q - 1.0) * diff)))


def apply_persistence(flag: np.ndarray, steps: int) -> np.ndarray:
    """Require `steps` consecutive positive ticks."""
    if steps <= 1:
        return flag.astype(np.int32)
    csum = np.convolve(flag.astype(np.int32), np.ones(steps, dtype=np.int32), mode="full")[: len(flag)]
    return (csum >= steps).astype(np.int32)


def extract_episodes(attack: np.ndarray) -> list[tuple[int, int]]:
    """Return (start_idx, end_idx) for each contiguous attack episode."""
    episodes: list[tuple[int, int]] = []
    in_ep = False
    start = 0
    for i, val in enumerate(attack):
        if val == 1 and not in_ep:
            in_ep, start = True, i
        elif val == 0 and in_ep:
            in_ep = False
            episodes.append((start, i))
    if in_ep:
        episodes.append((start, len(attack)))
    return episodes


def evaluate_rule(
    preds: np.ndarray,
    attack: np.ndarray,
    episodes: list[tuple[int, int]],
    excess_q99: np.ndarray,
    sensors: list[str],
    timestamps: list[str],
    live_latency_ms: float,
) -> tuple[dict, list[dict]]:
    """Compute point-wise metrics, real-time detection delays, and simulated Mistral wakeups."""
    tp = int(((preds == 1) & (attack == 1)).sum())
    fp = int(((preds == 1) & (attack == 0)).sum())
    fn = int(((preds == 0) & (attack == 1)).sum())
    tn = int(((preds == 0) & (attack == 0)).sum())

    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    point_f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    fpr = fp / max(fp + tn, 1)

    ep_detected = 0
    delays: list[int] = []
    ep_details: list[dict] = []
    for idx, (s_i, e_i) in enumerate(episodes, 1):
        hits = np.where(preds[s_i:e_i] == 1)[0]
        peak_per_sensor = np.max(excess_q99[:, s_i:e_i], axis=1)
        top_si = int(np.argmax(peak_per_sensor))
        if len(hits) > 0:
            ep_detected += 1
            # Real-time delay from attack start to alert trigger (in seconds)
            delay_s: int | None = int(hits[0] + 1) * BUCKET_SEC
            delays.append(delay_s)
        else:
            delay_s = None
        ep_details.append(
            {
                "episode": idx,
                "start_ts": timestamps[s_i],
                "duration_s": (e_i - s_i) * BUCKET_SEC,
                "detected": delay_s is not None,
                "delay_s": delay_s,
                "peak_excess_q99": round(float(peak_per_sensor[top_si]), 2),
                "top_sensor": sensors[top_si],
            }
        )

    wakeups_total = 0
    wakeups_tp = 0
    wakeups_fp = 0
    last_wake = -COOLDOWN_STEPS - 1
    for t in range(len(preds)):
        if preds[t] == 1 and (t - last_wake) >= COOLDOWN_STEPS:
            wakeups_total += 1
            last_wake = t
            if np.any(attack[max(0, t - 2) : min(len(attack), t + 3)] == 1):
                wakeups_tp += 1
            else:
                wakeups_fp += 1

    wake_prec = wakeups_tp / max(wakeups_total, 1)
    ep_rec = ep_detected / max(len(episodes), 1)
    event_f1 = 2 * wake_prec * ep_rec / max(wake_prec + ep_rec, 1e-9)

    avg_delay = round(float(np.mean(delays)), 1) if delays else None
    med_delay = round(float(np.median(delays)), 1) if delays else None
    min_delay = int(np.min(delays)) if delays else None
    max_delay = int(np.max(delays)) if delays else None

    metrics = {
        "point_precision": round(prec, 3),
        "point_recall": round(rec, 3),
        "point_f1": round(point_f1, 3),
        "fpr_pct": round(fpr * 100.0, 2),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "episodes_detected": ep_detected,
        "episodes_total": len(episodes),
        "episode_recall_pct": round(ep_rec * 100.0, 1),
        "min_delay_s": min_delay,
        "median_delay_s": med_delay,
        "avg_delay_s": avg_delay,
        "max_delay_s": max_delay,
        "avg_e2e_delay_s": round(avg_delay + live_latency_ms / 1000.0, 2) if avg_delay is not None else None,
        "mistral_wakeups": wakeups_total,
        "wakeups_true_attack": wakeups_tp,
        "wakeups_false_alarm": wakeups_fp,
        "wakeup_precision": round(wake_prec, 3),
        "event_f1": round(event_f1, 3),
    }
    return metrics, ep_details


def benchmark_model(
    model_id: str,
    mat: np.ndarray,
    attack: np.ndarray,
    train_stds_arr: np.ndarray,
    sensors: list[str],
    timestamps: list[str],
    origins: list[int],
    fixed_rule_id: str | None = None,
) -> dict:
    """Run rolling-origin benchmark for one Timestral model on the evaluation split."""
    n_sensors = mat.shape[0]
    eval_start = origins[0]
    eval_end = origins[-1] + HORIZON
    eval_len = eval_end - eval_start
    batch_size = 128 if "209M" in model_id else 256

    t_load = time.perf_counter()
    forecaster = TimestralForecaster.from_pretrained(model_id, device="cpu")
    load_sec = time.perf_counter() - t_load

    # Measure single live-tick latency (all 49 sensors in 1 CPU batch)
    sample_ctx = mat[:, origins[0] - CONTEXT_LEN : origins[0]].copy()
    _ = forecaster.forecast(sample_ctx, prediction_length=HORIZON, symmetric_averaging=False, clip_nonnegative=False)
    latencies = []
    for _ in range(5):
        ts_lat = time.perf_counter()
        _ = forecaster.forecast(sample_ctx, prediction_length=HORIZON, symmetric_averaging=False, clip_nonnegative=False)
        latencies.append((time.perf_counter() - ts_lat) * 1000.0)
    live_latency_ms = float(np.median(latencies))

    q01_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    q05_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    q10_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    q50_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    q90_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    q95_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    q99_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    naive_mat = np.zeros((n_sensors, eval_len), dtype=np.float32)
    y_true_mat = mat[:, eval_start:eval_end]

    t_inf = time.perf_counter()
    origins_per_batch = max(1, batch_size // n_sensors)
    for b_start in range(0, len(origins), origins_per_batch):
        b_origins = origins[b_start : b_start + origins_per_batch]
        ctx_batch = np.concatenate([mat[:, orig - CONTEXT_LEN : orig] for orig in b_origins], axis=0).copy()
        out = forecaster.forecast(
            ctx_batch,
            prediction_length=HORIZON,
            symmetric_averaging=False,
            clip_nonnegative=False,
        )
        b_q01 = out.quantile(0.01)[:, 0].numpy()
        b_q05 = out.quantile(0.05)[:, 0].numpy()
        b_q10 = out.quantile(0.10)[:, 0].numpy()
        b_q50 = out.median[:, 0].numpy()
        b_q90 = out.quantile(0.90)[:, 0].numpy()
        b_q95 = out.quantile(0.95)[:, 0].numpy()
        b_q99 = out.quantile(0.99)[:, 0].numpy()
        for k, orig in enumerate(b_origins):
            rel = orig - eval_start
            s0, s1 = k * n_sensors, (k + 1) * n_sensors
            q01_mat[:, rel : rel + HORIZON] = b_q01[s0:s1]
            q05_mat[:, rel : rel + HORIZON] = b_q05[s0:s1]
            q10_mat[:, rel : rel + HORIZON] = b_q10[s0:s1]
            q50_mat[:, rel : rel + HORIZON] = b_q50[s0:s1]
            q90_mat[:, rel : rel + HORIZON] = b_q90[s0:s1]
            q95_mat[:, rel : rel + HORIZON] = b_q95[s0:s1]
            q99_mat[:, rel : rel + HORIZON] = b_q99[s0:s1]
            naive_mat[:, rel : rel + HORIZON] = mat[:, orig - 1 : orig]
    backtest_sec = time.perf_counter() - t_inf

    atk_eval = attack[eval_start:eval_end]
    norm_mask = atk_eval == 0

    gains: list[float] = []
    cov80_list: list[float] = []
    cov98_list: list[float] = []
    norm_pinball_list: list[float] = []
    for si in range(n_sensors):
        y_n = y_true_mat[si, norm_mask]
        mae_ts = float(np.mean(np.abs(y_n - q50_mat[si, norm_mask])))
        mae_nv = float(np.mean(np.abs(y_n - naive_mat[si, norm_mask])))
        if mae_nv > 1e-6:
            gains.append((1.0 - mae_ts / mae_nv) * 100.0)
        cov80_list.append(float(np.mean((y_n >= q10_mat[si, norm_mask]) & (y_n <= q90_mat[si, norm_mask]))) * 100.0)
        cov98_list.append(float(np.mean((y_n >= q01_mat[si, norm_mask]) & (y_n <= q99_mat[si, norm_mask]))) * 100.0)
        pb = (
            pinball_loss(y_n, q10_mat[si, norm_mask], 0.1)
            + pinball_loss(y_n, q50_mat[si, norm_mask], 0.5)
            + pinball_loss(y_n, q90_mat[si, norm_mask], 0.9)
        ) / 3.0
        norm_pinball_list.append(pb / max(float(train_stds_arr[si, 0]), 1e-6))

    out_q99 = (y_true_mat < q01_mat) | (y_true_mat > q99_mat)
    excess_q99 = np.maximum(0.0, np.maximum(y_true_mat - q99_mat, q01_mat - y_true_mat)) / train_stds_arr
    episodes = extract_episodes(atk_eval)

    rule_specs = [
        ("Q_ex99_1c_2.5_20s", ">=1 capteur > [q01,q99] + 2.5σ (20s)", apply_persistence((excess_q99 > 2.5).sum(axis=0) >= 1, 2)),
        ("Q_ex99_1c_2.0_20s", ">=1 capteur > [q01,q99] + 2.0σ (20s)", apply_persistence((excess_q99 > 2.0).sum(axis=0) >= 1, 2)),
        ("Q_ex99_1c_1.5_20s", ">=1 capteur > [q01,q99] + 1.5σ (20s)", apply_persistence((excess_q99 > 1.5).sum(axis=0) >= 1, 2)),
        ("Q_ex99_1c_1.0_20s", ">=1 capteur > [q01,q99] + 1.0σ (20s)", apply_persistence((excess_q99 > 1.0).sum(axis=0) >= 1, 2)),
        ("Q_ex99_1c_0.6_20s", ">=1 capteur > [q01,q99] + 0.6σ (20s)", apply_persistence((excess_q99 > 0.6).sum(axis=0) >= 1, 2)),
        ("Q_band99_4c_20s", ">=4 capteurs hors [q01, q99] (20s)", apply_persistence(out_q99.sum(axis=0) >= 4, 2)),
        ("Q_band99_3c_20s", ">=3 capteurs hors [q01, q99] (20s)", apply_persistence(out_q99.sum(axis=0) >= 3, 2)),
    ]

    rules_summary = []
    episodes_by_rule: dict[str, list[dict]] = {}
    for rule_id, label, preds in rule_specs:
        metrics, ep_details = evaluate_rule(
            preds, atk_eval, episodes, excess_q99, sensors, timestamps, live_latency_ms
        )
        rules_summary.append({"id": rule_id, "rule": label, **metrics})
        episodes_by_rule[rule_id] = ep_details

    if fixed_rule_id is None:
        best_rule = max(rules_summary, key=lambda r: r["event_f1"])
    else:
        matches = [r for r in rules_summary if r["id"] == fixed_rule_id]
        if not matches:
            raise SystemExit(f"--fixed-rule {fixed_rule_id!r} unknown; available: {[r['id'] for r in rules_summary]}")
        best_rule = matches[0]

    return {
        "model_id": model_id,
        "load_time_s": round(load_sec, 2),
        "live_tick_latency_ms": round(live_latency_ms, 1),
        "backtest_inference_s": round(backtest_sec, 2),
        "forecasts_per_sec": round((len(origins) * n_sensors) / max(backtest_sec, 1e-6), 1),
        "forecast_quality_normal": {
            "sensors_beating_naive": sum(g > 0 for g in gains),
            "sensors_total": len(gains),
            "pct_sensors_beating_naive": round(float(np.mean(np.array(gains) > 0) * 100.0), 1),
            "median_mae_gain_vs_naive_pct": round(float(np.median(gains)), 1),
            "median_coverage_80_pct": round(float(np.median(cov80_list)), 1),
            "median_coverage_98_pct": round(float(np.median(cov98_list)), 1),
            "median_norm_pinball_loss": round(float(np.median(norm_pinball_list)), 4),
        },
        "rules": rules_summary,
        "recommended_rule_id": best_rule["id"],
        "recommended_rule_episodes": episodes_by_rule[best_rule["id"]],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare Timestral-28M vs Timestral-209M on HAI 23.05")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS, help="Timestral model IDs to benchmark")
    parser.add_argument("--eval-split", "--split", dest="eval_split", default="test1", choices=["test1", "test2"], help="Split evaluated (calibration stays on train1)")
    parser.add_argument("--fixed-rule", default=None, help="Report this rule id as the retained rule instead of max event_f1")
    parser.add_argument("--out", default=None, help="Output JSON path (default: results/backtest_results.json)")
    args = parser.parse_args()
    eval_split = args.eval_split
    if not re.fullmatch(r"[A-Za-z0-9_]+", eval_split):
        raise SystemExit(f"invalid --eval-split {eval_split!r}")
    rule_selection = "frozen_from_test1" if args.fixed_rule else "max_f1_on_eval_split"
    # Default file: backtest_results.json for test1, backtest_<split>_results.json otherwise. --out overrides.
    default_out = RESULTS_PATH if eval_split == "test1" else RESULTS_PATH.with_name(f"backtest_{eval_split}_results.json")
    out_path = Path(args.out).resolve() if args.out else default_out

    t0 = time.perf_counter()
    client = get_client()
    try:
        df_train = client.query_df(
            f"""
            SELECT
                toStartOfInterval(ts, INTERVAL {BUCKET_SEC} SECOND) AS bucket,
                COLUMNS('^(P[1-4]_|x100)') APPLY(avg)
            FROM hai_23_05
            WHERE split = 'train1'
            GROUP BY bucket
            ORDER BY bucket
            LIMIT 3000
            """
        )
        df_test = client.query_df(
            f"""
            SELECT
                toStartOfInterval(ts, INTERVAL {BUCKET_SEC} SECOND) AS bucket,
                max(label) AS attack,
                COLUMNS('^(P[1-4]_|x100)') APPLY(avg)
            FROM hai_23_05
            WHERE split = '{eval_split}'
            GROUP BY bucket
            ORDER BY bucket
            """
        )
    finally:
        client.close()

    df_train.columns = [c[4:-1] if c.startswith("avg(") and c.endswith(")") else c for c in df_train.columns]
    df_test.columns = [c[4:-1] if c.startswith("avg(") and c.endswith(")") else c for c in df_test.columns]
    all_cols = [c for c in df_test.columns if c not in ("bucket", "attack")]

    sensors: list[str] = []
    train_stds: list[float] = []
    for col in all_cols:
        std = float(np.std(df_train[col].to_numpy(dtype=np.float64)))
        if std > 1e-3 and int(df_train[col].nunique()) >= 30:
            sensors.append(col)
            train_stds.append(std)
    train_stds_arr = np.array(train_stds, dtype=np.float32)[:, None]

    mat = df_test[sensors].to_numpy(dtype=np.float32).T
    attack = df_test["attack"].to_numpy(dtype=np.int32)
    n_sensors, n_total = mat.shape
    origins = list(range(CONTEXT_LEN, n_total - HORIZON + 1, STRIDE))
    eval_start = origins[0]
    eval_end = origins[-1] + HORIZON
    timestamps = [str(ts) for ts in df_test["bucket"].iloc[eval_start:eval_end].tolist()]
    episodes = extract_episodes(attack[eval_start:eval_end])

    model_results = {}
    for model_id in args.models:
        print(f"\n>>> Benchmarking {model_id} ...", flush=True)
        res = benchmark_model(model_id, mat, attack, train_stds_arr, sensors, timestamps, origins, args.fixed_rule)
        model_results[model_id] = res
        fq = res["forecast_quality_normal"]
        print(
            f"[{model_id}] tick={res['live_tick_latency_ms']} ms | backtest={res['backtest_inference_s']}s | "
            f"MAE gain=+{fq['median_mae_gain_vs_naive_pct']}% | Pinball={fq['median_norm_pinball_loss']} | "
            f"Cov98={fq['median_coverage_98_pct']}%"
        )
        print(f"{'Quantile Rule':<36} {'FPR%':>6} {'Ep.':>6} {'Delay(med/avg/max)':>20} {'Wake(TP/FP)':>13} {'Ev-F1':>6}")
        for r in res["rules"]:
            mark = " *" if r["id"] == res["recommended_rule_id"] else ""
            d_str = f"{r['median_delay_s']}s / {r['avg_delay_s']}s / {r['max_delay_s']}s" if r["avg_delay_s"] is not None else "—"
            w_str = f"{r['mistral_wakeups']}({r['wakeups_true_attack']}/{r['wakeups_false_alarm']})"
            print(f"{r['rule']:<36} {r['fpr_pct']:6.2f} {r['episodes_detected']:>2}/{r['episodes_total']:<3} {d_str:>20} {w_str:>13} {r['event_f1']:6.3f}{mark}")

    payload = {
        "config": {
            "calibration_split": "train1",
            "evaluation_split": eval_split,
            "rule_selection": rule_selection,
            "fixed_rule_id": args.fixed_rule,
            "bucket_sec": BUCKET_SEC,
            "context_len": CONTEXT_LEN,
            "horizon_steps": HORIZON,
            "horizon_sec": HORIZON * BUCKET_SEC,
            "stride_steps": STRIDE,
            "cooldown_sec": COOLDOWN_STEPS * BUCKET_SEC,
            "active_continuous_sensors": n_sensors,
            "num_windows": len(origins),
            "total_forecasts_per_model": len(origins) * n_sensors,
            "eval_hours": round((eval_end - eval_start) * BUCKET_SEC / 3600.0, 2),
            "episodes_total": len(episodes),
            "total_runtime_s": round(time.perf_counter() - t0, 2),
        },
        "models": model_results,
        "sensors": sensors,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2))
    print(f"\nSaved comparison JSON to: {out_path}")


if __name__ == "__main__":
    main()
