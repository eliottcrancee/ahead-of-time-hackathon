"""Silence counter: proves that during calm the system makes no language-model call.

Read-only on ClickHouse (SELECT only). Prints one line, refreshed every 5 s (or once with --once):
  ticks         = distinct forecast runs (`run_ts`) in `predictions` (Timestral, no language model)
  alerts        = rows of `alerts` (distinct `alert_id`)
  wakes         = distinct `alert_id` in `prescriptions` (one prescription = one agent wake-up = Mistral calls)
  silent        = share of ticks whose `run_ts` is not the `alert_ts` of an alert that got a prescription
  cost          = sum of `estimated_cost_usd` (latest version per alert) if that column exists, else "n/a".
                  It is the worker's ESTIMATE (tokens x list price), not an invoice.
If ClickHouse does not answer or a table is missing, the script exits with code 2 and a message: it never prints zeros.
Run: cd projects/amont ; uv run python silence_counter.py [--once] [--interval 5]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Works with or without the package installed in the venv (src layout).
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from amont.ingest_hai import get_client, load_env  # noqa: E402  (same client factory as server.py / agent_worker.py)

# Same environment variables and defaults as server.py and agent_worker.py.
PREDICTIONS_TABLE = os.getenv("AMONT_PREDICTIONS_TABLE", "predictions")
ALERTS_TABLE = os.getenv("AMONT_ALERTS_TABLE", "alerts")
PRESCRIPTIONS_TABLE = os.getenv("AMONT_PRESCRIPTIONS_TABLE", "prescriptions")
COST_COLUMN = "estimated_cost_usd"

COUNTS_SQL = f"""
SELECT
    (SELECT uniqExact(run_ts) FROM {PREDICTIONS_TABLE}) AS ticks,
    (SELECT uniqExact(alert_id) FROM {ALERTS_TABLE}) AS alerts,
    (SELECT uniqExact(alert_id) FROM {PRESCRIPTIONS_TABLE}) AS wakes,
    (
        SELECT uniqExact(run_ts) FROM {PREDICTIONS_TABLE}
        WHERE run_ts IN (
            SELECT alert_ts FROM {ALERTS_TABLE}
            WHERE alert_id IN (SELECT alert_id FROM {PRESCRIPTIONS_TABLE})
        )
    ) AS woken_ticks
"""

COST_COLUMN_SQL = (
    "SELECT count() FROM system.columns "
    "WHERE database = currentDatabase() AND table = {t:String} AND name = {c:String}"
)

# A human decision re-inserts the row with version + 1 and the same cost: keep one cost per alert.
COST_SQL = f"""
SELECT sum(c) FROM (
    SELECT argMax({COST_COLUMN}, version) AS c FROM {PRESCRIPTIONS_TABLE} GROUP BY alert_id
)
"""


def _redact(message: str) -> str:
    """Remove any `.env` value (host, password, keys) from an error message before printing it."""
    try:
        values = [v for v in load_env().values() if v and len(v) >= 6]
    except Exception:  # noqa: BLE001 - redaction must not hide the original error
        values = []
    for v in sorted(values, key=len, reverse=True):
        message = message.replace(v, "***")
    return message


def read_counters() -> dict[str, float | int | None]:
    """Run the read-only queries. Raises on any connection or query error (no silent zeros)."""
    client = get_client()
    try:
        row = client.query(COUNTS_SQL).result_rows[0]
        ticks, alerts, wakes, woken_ticks = (int(x) for x in row)
        has_cost = int(
            client.query(COST_COLUMN_SQL, parameters={"t": PRESCRIPTIONS_TABLE, "c": COST_COLUMN}).result_rows[0][0]
        )
        cost = float(client.query(COST_SQL).result_rows[0][0] or 0.0) if has_cost else None
    finally:
        client.close()
    return {"ticks": ticks, "alerts": alerts, "wakes": wakes, "woken_ticks": woken_ticks, "cost": cost}


def format_line(c: dict[str, float | int | None]) -> str:
    """Build the single display line. Share is n/a when there is no tick; cost is n/a when the column is absent."""
    ticks = int(c["ticks"] or 0)
    if ticks > 0:
        silent = f"{100.0 * (ticks - int(c['woken_ticks'] or 0)) / ticks:.1f}%"
    else:
        silent = "n/a"
    cost = f"${float(c['cost']):.4f} (est.)" if c["cost"] is not None else "n/a"
    now = datetime.now(timezone.utc).strftime("%H:%M:%S")
    return (
        f"[{now} UTC] ticks: {ticks} | alerts: {c['alerts']} | wakes (prescriptions): {c['wakes']} "
        f"| silent ticks: {silent} | cost: {cost}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Amont silence counter (read-only on ClickHouse)")
    parser.add_argument("--once", action="store_true", help="Print one line and exit")
    parser.add_argument("--interval", type=float, default=5.0, help="Refresh period in seconds (default 5)")
    args = parser.parse_args()

    width = 0
    try:
        while True:
            try:
                line = format_line(read_counters())
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - boundary: fail loudly, never show zeros
                detail = _redact(str(exc)).strip().splitlines()[0][:300] if str(exc).strip() else ""
                if not args.once:
                    sys.stdout.write("\n")
                print(f"ERROR: ClickHouse unreachable or query failed ({type(exc).__name__}): {detail}", file=sys.stderr)
                return 2
            if args.once:
                print(line)
                return 0
            width = max(width, len(line))
            sys.stdout.write("\r" + line.ljust(width))
            sys.stdout.flush()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        return 0


if __name__ == "__main__":
    sys.exit(main())
