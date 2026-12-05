"""Minimal ClickHouse (HAI 23.05) -> Timestral forecast demo."""

from __future__ import annotations

import numpy as np
from timestral import TimestralForecaster

from amont.ingest_hai import get_client

HORIZON = 15  # 15 minutes held out to compare forecast vs actual

client = get_client()
try:
    df = client.query_df(
        """
        SELECT
            toStartOfMinute(ts) AS minute,
            max(label) AS attack,
            avg(P3_LIT01) AS water_level,
            avg(P3_FIT01) AS water_flow
        FROM hai_23_05
        WHERE split = 'test1'
        GROUP BY minute
        ORDER BY minute
        LIMIT 240
        """
    )
finally:
    client.close()

target = df["water_level"].to_numpy(dtype=np.float32)
flow = df["water_flow"].to_numpy(dtype=np.float32)
actual = target[-HORIZON:]

forecaster = TimestralForecaster.from_pretrained("mistralai/Timestral-28M", device="cpu")
out = forecaster.forecast(
    context=target[:-HORIZON],
    prediction_length=HORIZON,
    past_covariates=flow[:-HORIZON][None, None, :],
    symmetric_averaging=False,
    clip_nonnegative=False,
)

q10 = out.quantile(0.1)[0, 0].numpy()
q50 = out.median[0, 0].numpy()
q90 = out.quantile(0.9)[0, 0].numpy()

print(f"Loaded {len(df)} min from ClickHouse hai_23_05 (split='test1') | target=P3_LIT01")
print(f"{'step':>4} {'minute':>19} {'actual':>9} {'q10':>9} {'q50':>9} {'q90':>9} {'in_band':>8} {'attack':>6}")
for i in range(HORIZON):
    row = df.iloc[len(df) - HORIZON + i]
    in_band = q10[i] <= actual[i] <= q90[i]
    print(
        f"t+{i+1:<2} {str(row['minute']):>19} "
        f"{actual[i]:9.1f} {q10[i]:9.1f} {q50[i]:9.1f} {q90[i]:9.1f} "
        f"{str(in_band):>8} {int(row['attack']):>6}"
    )

mae = float(np.mean(np.abs(q50 - actual)))
print(f"\nMAE (q50 vs actual): {mae:.2f}")
