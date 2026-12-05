"""Replay the tail of `hai_23_05` (split = 'test2') into ClickHouse in real time.

The start of the last contiguous label = 1 burst is mapped to `now + delay`;
every row of the final segment is then inserted with its shifted timestamp,
one point per second, as if it were arriving live from the sensor.
"""

from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta, timezone

from clickhouse_connect.driver import Client

from amont.ingest_hai import get_client

BATCH_SIZE = 500

SOURCE_TABLE = "hai_23_05"
SOURCE_SPLIT = "test1"
TARGET_TABLE = "observations"


def find_last_burst(client: Client) -> tuple[datetime, datetime]:
    """(start, end) of the last contiguous label = 1 burst, at 1 Hz."""
    query = f"""
        SELECT min(ts) AS burst_start, max(ts) AS burst_end
        FROM (
            SELECT ts, toUnixTimestamp(ts) - rn AS grp
            FROM (
                SELECT ts, row_number() OVER (ORDER BY ts) AS rn
                FROM {SOURCE_TABLE}
                WHERE split = '{SOURCE_SPLIT}' AND label = 1
            )
        )
        GROUP BY grp
        ORDER BY burst_end DESC
        LIMIT 1
    """
    row = client.query(query).result_rows[0]
    if row[0] is None:
        raise SystemExit(
            f"No label = 1 row found in {SOURCE_TABLE} WHERE split = '{SOURCE_SPLIT}'; "
            "ingest the test splits first."
        )
    return row[0], row[1]


def fetch_segment(client: Client, start: datetime) -> tuple[list[str], list[tuple]]:
    """All source rows from `start` to the end of the dataset, in ts order."""
    columns_result = client.query(f"DESCRIBE TABLE {SOURCE_TABLE}")
    columns = [str(row[0]) for row in columns_result.result_rows]
    col_list = ", ".join(f"`{c}`" for c in columns)
    result = client.query(
        f"SELECT {col_list} FROM {SOURCE_TABLE} "
        f"WHERE split = '{SOURCE_SPLIT}' AND ts >= %(start)s ORDER BY ts ASC",
        parameters={"start": start},
    )
    return list(result.column_names), list(result.result_rows)


def prepare_target(client: Client) -> None:
    """Ensure target table exists and remove future rows so shifted live points never collide."""
    client.command(f"CREATE TABLE IF NOT EXISTS {TARGET_TABLE} AS {SOURCE_TABLE}")
    client.command(
        f"DELETE FROM {TARGET_TABLE} WHERE ts > now() SETTINGS mutations_sync = 1"
    )
    print(f"[clean] removed future rows (ts > now()) from {TARGET_TABLE}", flush=True)


def replay(
    rows: list[tuple],
    columns: list[str],
    *,
    delay: int,
    attack_start: datetime,
    client: Client,
) -> None:
    """Batch-backfill historical shifted rows (<= now), then stream future rows at 1 Hz."""
    ts_idx = columns.index("ts")
    t0 = time.monotonic()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    attack_at = now + timedelta(seconds=delay)
    total = len(rows)

    def flush(batch: list[tuple]) -> None:
        if batch:
            client.insert(TARGET_TABLE, batch, column_names=columns)

    pending: list[tuple] = []
    live_announced = False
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
    global SOURCE_SPLIT
    parser = argparse.ArgumentParser(
        description="Replay the tail of hai_23_05 in real time, attack arriving after --delay seconds"
    )
    parser.add_argument("--delay", type=int, required=True,
                        help="Seconds from script start until the last labeled-attack instant")
    parser.add_argument("--context-seconds", type=int, default=3600,
                        help="How much data before the last attack to include (default: 3600)")
    parser.add_argument("--split", default=SOURCE_SPLIT, choices=["test1", "test2"],
                        help="Source split in hai_23_05 (default: test1 — 628s P1_FT03 8.23σ attack)")
    args = parser.parse_args()

    SOURCE_SPLIT = args.split

    client = get_client()
    try:
        print(f"[info] source: {SOURCE_TABLE} WHERE split = '{SOURCE_SPLIT}'")
        attack_start, attack_end = find_last_burst(client)
        burst = (attack_end - attack_start).total_seconds()
        print(f"[info] last attack burst: {attack_start} -> {attack_end} ({burst:.0f}s)")

        start = attack_start - timedelta(seconds=args.context_seconds)
        columns, rows = fetch_segment(client, start)
        max_ts = rows[-1][columns.index("ts")]
        tail = (max_ts - attack_start).total_seconds()
        print(f"[info] segment {start} -> {max_ts}: {len(rows):,} rows ({tail:.0f}s after the attack starts)")
        if tail > args.delay:
            print(f"[warn] tail after the attack start ({tail:.0f}s) is longer than --delay ({args.delay}s); "
                  "the script will keep streaming beyond that horizon")

        prepare_target(client)
        replay(rows, columns, delay=args.delay,
               attack_start=attack_start, client=client)
    finally:
        client.close()


if __name__ == "__main__":
    main()
