"""Timestral zero-shot forecasting, anomaly scoring, and unseen-data backtesting."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from timestral import TimestralForecaster

from ahead_of_time_starter.config import get_settings
from ahead_of_time_starter.observability import observe, record_span


@dataclass
class ForecastResult:
    model_id: str
    horizon: int
    q05: list[float]
    q10: list[float]
    q50: list[float]
    q90: list[float]
    q95: list[float]
    trend_delta_pct: float
    peak_q50: float
    peak_q90: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "horizon": self.horizon,
            "q05": self.q05,
            "q10": self.q10,
            "q50": self.q50,
            "q90": self.q90,
            "q95": self.q95,
            "trend_delta_pct": self.trend_delta_pct,
            "peak_q50": self.peak_q50,
            "peak_q90": self.peak_q90,
        }


@lru_cache(maxsize=4)
def load_forecaster(model_id: str, device: str) -> TimestralForecaster:
    return TimestralForecaster.from_pretrained(model_id, device=device)


class TimestralService:
    """High-level wrapper around Timestral for forecasting & backtesting."""

    def __init__(self, model_id: str | None = None, device: str | None = None) -> None:
        settings = get_settings()
        self.model_id = model_id or settings.timestral_model
        self.device = device or settings.timestral_device

    def _model(self) -> TimestralForecaster:
        return load_forecaster(self.model_id, self.device)

    @observe(name="timestral_forecast", as_type="tool")
    def forecast(
        self,
        values: list[float] | np.ndarray,
        horizon: int = 24,
        *,
        past_covariates: np.ndarray | None = None,
        known_covariates: np.ndarray | None = None,
        clip_nonnegative: bool = False,
        symmetric_averaging: bool = False,
    ) -> ForecastResult:
        arr = np.asarray(values, dtype=np.float32)
        if arr.ndim != 1 or arr.size < 8:
            raise ValueError("values must be a 1D sequence with at least 8 points")

        context = arr[None, None, :]  # (B=1, V=1, T)
        out = self._model().forecast(
            context,
            prediction_length=horizon,
            past_covariates=past_covariates,
            known_covariates=known_covariates,
            clip_nonnegative=clip_nonnegative,
            symmetric_averaging=symmetric_averaging,
        )

        q05 = [round(float(x), 4) for x in out.quantile(0.05)[0, 0]]
        q10 = [round(float(x), 4) for x in out.quantile(0.1)[0, 0]]
        q50 = [round(float(x), 4) for x in out.median[0, 0]]
        q90 = [round(float(x), 4) for x in out.quantile(0.9)[0, 0]]
        q95 = [round(float(x), 4) for x in out.quantile(0.95)[0, 0]]

        last_val = float(arr[-1])
        denom = abs(last_val) if abs(last_val) > 1e-6 else 1.0
        trend_delta_pct = round(((q50[-1] - last_val) / denom) * 100.0, 2)

        res = ForecastResult(
            model_id=self.model_id,
            horizon=horizon,
            q05=q05,
            q10=q10,
            q50=q50,
            q90=q90,
            q95=q95,
            trend_delta_pct=trend_delta_pct,
            peak_q50=round(max(q50), 4),
            peak_q90=round(max(q90), 4),
        )
        record_span(
            output_data={
                "model_id": self.model_id,
                "horizon": horizon,
                "trend_delta_pct": res.trend_delta_pct,
                "peak_q50": res.peak_q50,
                "peak_q90": res.peak_q90,
            }
        )
        return res

    @observe(name="timestral_unseen_backtest", as_type="evaluator")
    def backtest(
        self,
        values: list[float] | np.ndarray,
        *,
        horizon: int = 24,
        n_windows: int = 3,
        step: int | None = None,
        clip_nonnegative: bool = False,
        symmetric_averaging: bool = False,
    ) -> dict[str, Any]:
        """Rolling-origin backtest strictly on unseen held-out windows."""
        arr = np.asarray(values, dtype=np.float32)
        stride = step or horizon
        min_context = 48
        needed = min_context + horizon + (n_windows - 1) * stride
        if arr.size < needed:
            raise ValueError(
                f"Need at least {needed} points for {n_windows} windows of horizon {horizon}, got {arr.size}"
            )

        windows: list[dict[str, Any]] = []
        all_errors: list[float] = []
        all_sq_errors: list[float] = []
        all_abs_pct: list[float] = []
        covered_80 = 0
        total_points = 0

        for idx in range(n_windows):
            cutoff = arr.size - horizon - (n_windows - 1 - idx) * stride
            train_ctx = arr[:cutoff]
            actual = arr[cutoff : cutoff + horizon]
            pred = self.forecast(
                train_ctx,
                horizon=horizon,
                clip_nonnegative=clip_nonnegative,
                symmetric_averaging=symmetric_averaging,
            )

            q50 = np.asarray(pred.q50, dtype=np.float64)
            q10 = np.asarray(pred.q10, dtype=np.float64)
            q90 = np.asarray(pred.q90, dtype=np.float64)
            actual64 = actual.astype(np.float64)

            err = q50 - actual64
            mae = float(np.mean(np.abs(err)))
            rmse = float(np.sqrt(np.mean(err**2)))
            denom = np.where(np.abs(actual64) > 1e-6, np.abs(actual64), 1.0)
            mape = float(np.mean(np.abs(err) / denom) * 100.0)
            in_band = int(np.sum((actual64 >= q10) & (actual64 <= q90)))

            all_errors.extend(np.abs(err).tolist())
            all_sq_errors.extend((err**2).tolist())
            all_abs_pct.extend((np.abs(err) / denom * 100.0).tolist())
            covered_80 += in_band
            total_points += horizon

            windows.append(
                {
                    "window": idx + 1,
                    "context_len": int(train_ctx.size),
                    "horizon": horizon,
                    "mae": round(mae, 4),
                    "rmse": round(rmse, 4),
                    "mape_pct": round(mape, 2),
                    "coverage_80_pct": round(in_band / horizon * 100.0, 1),
                    "actual": [round(float(x), 3) for x in actual64],
                    "q10": pred.q10,
                    "q50": pred.q50,
                    "q90": pred.q90,
                }
            )

        summary = {
            "model_id": self.model_id,
            "n_windows": n_windows,
            "horizon": horizon,
            "mae": round(float(np.mean(all_errors)), 4),
            "rmse": round(float(np.sqrt(np.mean(all_sq_errors))), 4),
            "mape_pct": round(float(np.mean(all_abs_pct)), 2),
            "coverage_80_pct": round(covered_80 / max(1, total_points) * 100.0, 1),
            "windows": windows,
        }
        record_span(output_data={k: v for k, v in summary.items() if k != "windows"})
        return summary

    @observe(name="timestral_residual_anomaly_score", as_type="tool")
    def score_anomaly(
        self,
        values: list[float] | np.ndarray,
        *,
        eval_tail: int = 3,
        clip_nonnegative: bool = False,
        symmetric_averaging: bool = False,
    ) -> dict[str, Any]:
        """Forecast t+1..t+k from earlier history and measure residual distance on arrival."""
        arr = np.asarray(values, dtype=np.float32)
        if arr.size < eval_tail + 24:
            raise ValueError(f"Need at least {eval_tail + 24} points for residual scoring")

        ctx = arr[:-eval_tail]
        actual_tail = arr[-eval_tail:]
        pred = self.forecast(
            ctx,
            horizon=eval_tail,
            clip_nonnegative=clip_nonnegative,
            symmetric_averaging=symmetric_averaging,
        )

        steps: list[dict[str, Any]] = []
        z_scores: list[float] = []
        outside_q90 = 0
        outside_q95 = 0

        for i in range(eval_tail):
            act = float(actual_tail[i])
            q05, q10, q50, q90, q95 = pred.q05[i], pred.q10[i], pred.q50[i], pred.q90[i], pred.q95[i]
            half_80 = max((q90 - q10) / 2.56, 1e-3)
            z = abs(act - q50) / half_80
            z_scores.append(z)
            out_90 = not (q10 <= act <= q90)
            out_95 = not (q05 <= act <= q95)
            if out_90:
                outside_q90 += 1
            if out_95:
                outside_q95 += 1
            steps.append(
                {
                    "step": f"t+{i + 1}",
                    "actual": round(act, 3),
                    "q10": q10,
                    "q50": q50,
                    "q90": q90,
                    "z_spread": round(z, 2),
                    "outside_q95": out_95,
                }
            )

        max_z = round(max(z_scores), 2)
        mean_z = round(float(np.mean(z_scores)), 2)
        if outside_q95 >= 2 or max_z >= 3.0:
            regime = "out_of_distribution"
        elif outside_q90 >= 2 or max_z >= 2.0:
            regime = "warning"
        else:
            regime = "nominal"

        result = {
            "model_id": self.model_id,
            "eval_tail": eval_tail,
            "anomaly_score": max_z,
            "mean_z_spread": mean_z,
            "outside_q90_steps": outside_q90,
            "outside_q95_steps": outside_q95,
            "regime": regime,
            "steps": steps,
        }
        record_span(output_data={k: v for k, v in result.items() if k != "steps"})
        return result
