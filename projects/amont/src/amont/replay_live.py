"""Replay an attack of the HAI test splits into `observations`, one row per second, as if sensors were live.

HAI is the public ICS (industrial control system) security dataset; `test1` and `test2` have labelled attacks.
Flow: this script plays the sensors. server.py then reads `observations` as live data.
Reads: table `hai_23_05` (rows of the chosen split). Writes: table `observations` (same columns, shifted timestamps).
Step 1: find the last attack burst (label = 1). Step 2: take rows from --context-seconds before it to the end.
Step 3: shift timestamps so the burst starts at now + --delay seconds.
Step 4: insert past rows in batches, then future rows at 1 row per second.
Side effect: deletes the rows of `observations` in the time window it is about to write, so two runs never overlap.
Run: cd projects/amont ; uv run python -m amont.replay_live --delay 120 [--context-seconds 3600]
Other attack: add --split test1 --attack-index N (list them with --list-attacks). Default: the last burst of test1 (team choice).
"""

from __future__ import annotations

import argparse
import os
import time
from datetime import datetime, timedelta, timezone

from clickhouse_connect.driver import Client

from amont.ingest_hai import get_client

# Rows per insert during the backfill of past rows: chosen by hand.
BATCH_SIZE = 500

# Source and target tables are fixed here (no environment variable).
SOURCE_TABLE = "hai_23_05"
DEFAULT_SPLIT = "test1"
# Tries per insert before the script stops. A lost row leaves a 1-second hole, a crash stops the demo.
INSERT_ATTEMPTS = 5
# With --attack-index, seconds replayed after the end of the chosen burst (--tail-seconds overrides).
DEFAULT_INDEXED_TAIL = 600
# Same environment variable as server.py, so a test run can use its own table.
TARGET_TABLE = os.getenv("AMONT_OBSERVATIONS_TABLE", "observations")


def find_bursts(client: Client, split: str) -> list[tuple[datetime, datetime]]:
    """List every burst of consecutive label = 1 rows (1 row per second) in the source split, oldest first.

    Reads `hai_23_05`. Returns [(start, end), ...]. Exits with a message if there is no attack row.
    """
    query = f"""
        SELECT min(ts) AS burst_start, max(ts) AS burst_end
        FROM (
            SELECT ts, toUnixTimestamp(ts) - rn AS grp
            FROM (
                SELECT ts, row_number() OVER (ORDER BY ts) AS rn
                FROM {SOURCE_TABLE}
                WHERE split = %(split)s AND label = 1
            )
        )
        GROUP BY grp
        ORDER BY burst_start ASC
    """
    rows = client.query(query, parameters={"split": split}).result_rows
    if not rows:
        raise SystemExit(
            f"No label = 1 row found in {SOURCE_TABLE} WHERE split = '{split}'; "
            "ingest the test splits first."
        )
    return [(row[0], row[1]) for row in rows]


def fetch_segment(
    client: Client, split: str, start: datetime, end: datetime | None
) -> tuple[list[str], list[tuple]]:
    """Read source rows from `start` to `end` (or to the end of the split if `end` is None), ordered by ts.

    Reads `hai_23_05`. Returns (column names, rows).
    """
    columns_result = client.query(f"DESCRIBE TABLE {SOURCE_TABLE}")
    columns = [str(row[0]) for row in columns_result.result_rows]
    col_list = ", ".join(f"`{c}`" for c in columns)
    end_filter = "AND ts <= %(end)s " if end is not None else ""
    result = client.query(
        f"SELECT {col_list} FROM {SOURCE_TABLE} "
        f"WHERE split = %(split)s AND ts >= %(start)s {end_filter}ORDER BY ts ASC",
        parameters={"split": split, "start": start, "end": end},
    )
    return list(result.column_names), list(result.result_rows)


def prepare_target(client: Client, window_start: datetime) -> None:
    """Create `observations` with the structure of `hai_23_05` if missing, then delete its rows from `window_start` on.

    `window_start` is the earliest shifted timestamp this run will write (minus a small margin).
    Without this, a second replay within the hour leaves two rows per second: the server then
    averages two unrelated moments and raises a false alert where the overlap ends.
    Side effect: a DELETE mutation on `observations`, waited for (mutations_sync = 1).
    """
    client.command(f"CREATE TABLE IF NOT EXISTS {TARGET_TABLE} AS {SOURCE_TABLE}")
    client.command(
        f"DELETE FROM {TARGET_TABLE} WHERE ts >= %(start)s SETTINGS mutations_sync = 1",
        parameters={"start": window_start},
    )
    print(f"[clean] removed rows with ts >= {window_start} UTC from {TARGET_TABLE}", flush=True)


def replay(
    rows: list[tuple],
    columns: list[str],
    *,
    delay: int,
    attack_start: datetime,
    client: Client,
) -> None:
    """Insert the shifted rows into `observations`: past rows in batches, future rows one per second.

    Each timestamp becomes now + delay + (source ts - attack start). Blocks until the last row is inserted.
    """
    # Step 1: compute the reference times.
    ts_idx = columns.index("ts")
    t0 = time.monotonic()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    attack_at = now + timedelta(seconds=delay)
    total = len(rows)

    def flush(batch: list[tuple]) -> None:
        if not batch:
            return
        # ClickHouse Cloud sometimes times out (10 s read timeout): retry, then fail loudly.
        for attempt in range(1, INSERT_ATTEMPTS + 1):
            try:
                client.insert(TARGET_TABLE, batch, column_names=columns)
                return
            except Exception as exc:
                if attempt == INSERT_ATTEMPTS:
                    raise
                print(f"[retry] insert failed ({type(exc).__name__}), attempt {attempt}/{INSERT_ATTEMPTS}", flush=True)
                time.sleep(2)

    pending: list[tuple] = []
    live_announced = False
    # Step 2: shift each row. If its new time is already past, queue it for a batch insert.
    for i, row in enumerate(rows, 1):
        source_ts = row[ts_idx]
        offset_s = delay + (source_ts - attack_start).total_seconds()
        shifted_ts = now + timedelta(seconds=offset_s)
        shifted_row = list(row)
        shifted_row[ts_idx] = shifted_ts

        wait = t0 + offset_s - time.monotonic()
        if wait <= 0 and not live_announced:
            pending.append(tuple(shifted_row))
            if len(pending) >= BATCH_SIZE:
                flush(pending)
                pending = []
                print(f"[backfill] {i:,}/{total:,} rows inserted (history)", flush=True)
            continue

        # Step 3: first future row reached. Flush the batch, then wait until each row is due.
        if pending:
            flush(pending)
            pending = []
            print(f"[backfill] {i - 1:,}/{total:,} rows inserted (history, done)", flush=True)

        if not live_announced:
            print(f"[live] streaming 1 point/sec; attack begins at {attack_at} UTC", flush=True)
            live_announced = True

        wait = t0 + offset_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        flush([tuple(shifted_row)])
        if i % 60 == 0 or i == total:
            print(f"[live] {i:,}/{total:,} rows inserted", flush=True)

    flush(pending)
    print(f"[done] {total:,} rows inserted into {TARGET_TABLE}; attack was due at {attack_at} UTC", flush=True)


def main() -> None:
    """Parse arguments, locate the last attack burst, fetch the segment, then replay it."""
    parser = argparse.ArgumentParser(
        description="Replay the tail of hai_23_05 in real time, attack arriving after --delay seconds"
    )
    parser.add_argument("--delay", type=int, required=True,
                        help="Seconds from script start until the start of the last attack burst")
    parser.add_argument("--context-seconds", type=int, default=3600,
                        help="How much data before the last attack to include (default: 3600)")
    parser.add_argument("--split", choices=["test1", "test2"], default=DEFAULT_SPLIT,
                        help=f"Source split (default: {DEFAULT_SPLIT})")
    parser.add_argument("--attack-index", type=int, default=None,
                        help="Which attack burst to replay, 1 = oldest (default: the last one of the split)")
    parser.add_argument("--tail-seconds", type=int, default=None,
                        help="Seconds replayed after the end of the burst (default: to the end of the split, "
                             f"or {DEFAULT_INDEXED_TAIL} with --attack-index)")
    parser.add_argument("--list-attacks", action="store_true",
                        help="Print the attack bursts of the split with their index, then exit")
    args = parser.parse_args()


    client = get_client()
    try:
        # Step 1: locate the attack burst and select the rows to replay.
        print(f"[info] source: {SOURCE_TABLE} WHERE split = '{args.split}'")
        bursts = find_bursts(client, args.split)
        if args.list_attacks:
            for n, (b_start, b_end) in enumerate(bursts, 1):
                print(f"{n:3d}  {b_start} -> {b_end} ({(b_end - b_start).total_seconds() + 1:.0f}s)")
            return
        index = args.attack_index if args.attack_index is not None else len(bursts)
        if not 1 <= index <= len(bursts):
            raise SystemExit(f"--attack-index must be between 1 and {len(bursts)} for split '{args.split}'")
        attack_start, attack_end = bursts[index - 1]
        burst = (attack_end - attack_start).total_seconds()
        print(f"[info] attack burst {index}/{len(bursts)}: {attack_start} -> {attack_end} ({burst:.0f}s)")

        tail_seconds = args.tail_seconds
        if tail_seconds is None and args.attack_index is not None:
            tail_seconds = DEFAULT_INDEXED_TAIL
        end = attack_end + timedelta(seconds=tail_seconds) if tail_seconds is not None else None
        start = attack_start - timedelta(seconds=args.context_seconds)
        columns, rows = fetch_segment(client, args.split, start, end)
        max_ts = rows[-1][columns.index("ts")]
        tail = (max_ts - attack_start).total_seconds()
        print(f"[info] segment {start} -> {max_ts}: {len(rows):,} rows ({tail:.0f}s after the attack starts)")
        if tail > args.delay:
            print(f"[warn] tail after the attack start ({tail:.0f}s) is longer than --delay ({args.delay}s); "
                  "the script will keep streaming beyond that horizon")

        # Step 2: clean the time window this run will write (60 s margin), then replay in real time.
        window_start = (
            datetime.now(timezone.utc).replace(microsecond=0)
            + timedelta(seconds=args.delay - args.context_seconds - 60)
        )
        prepare_target(client, window_start)
        replay(rows, columns, delay=args.delay,
               attack_start=attack_start, client=client)
    finally:
        client.close()


if __name__ == "__main__":
    main()
