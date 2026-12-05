"""Ingest the HAI 23.05 ICS dataset directly into ClickHouse Cloud via url()."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import clickhouse_connect
from dotenv import dotenv_values

BASE_URL = "https://media.githubusercontent.com/media/icsdataset/hai/master/hai-23.05"

SPLITS: dict[str, tuple[str, str | None]] = {
    "train1": ("hai-train1.csv", None),
    "train2": ("hai-train2.csv", None),
    "train3": ("hai-train3.csv", None),
    "train4": ("hai-train4.csv", None),
    "test1": ("hai-test1.csv", "label-test1.csv"),
    "test2": ("hai-test2.csv", "label-test2.csv"),
}


def load_env() -> dict[str, str]:
    root_env = Path(__file__).resolve().parents[4] / ".env"
    local_env = Path(__file__).resolve().parents[2] / ".env"
    merged: dict[str, str] = {}
    if root_env.exists():
        merged.update({k: v for k, v in dotenv_values(root_env).items() if v is not None})
    if local_env.exists():
        merged.update({k: v for k, v in dotenv_values(local_env).items() if v is not None})
    return merged


def get_client() -> clickhouse_connect.driver.Client:
    env = load_env()
    return clickhouse_connect.get_client(
        host=env["CLICKHOUSE_HOST"],
        port=int(env.get("CLICKHOUSE_PORT", "443")),
        username=env.get("CLICKHOUSE_USER", "default"),
        password=env["CLICKHOUSE_PASSWORD"],
        database=env.get("CLICKHOUSE_DATABASE", "default"),
        secure=env.get("CLICKHOUSE_SECURE", "true").lower() in {"1", "true", "yes"},
        send_receive_timeout=300,
    )


def get_sensor_columns(client: clickhouse_connect.driver.Client) -> list[str]:
    df = client.query_df(f"DESCRIBE url('{BASE_URL}/hai-test1.csv', 'CSVWithNames')")
    return [str(name) for name in df["name"].tolist() if name != "timestamp"]


def build_csv_structure(sensor_cols: list[str]) -> str:
    cols = ["timestamp DateTime"] + [f"`{c}` Float64" for c in sensor_cols]
    return ", ".join(cols)


def ensure_hai_table(client: clickhouse_connect.driver.Client, sensor_cols: list[str]) -> None:
    """Create hai_23_05 table with all 86 sensor columns typed explicitly as Float64."""
    sensor_ddl = ",\n    ".join(f"`{c}` Float64" for c in sensor_cols)
    client.command(
        f"""
        CREATE TABLE IF NOT EXISTS hai_23_05 (
            split LowCardinality(String),
            label UInt8,
            ts DateTime('UTC'),
            {sensor_ddl}
        )
        ENGINE = MergeTree()
        ORDER BY (split, ts)
        """
    )


def ingest_splits(
    client: clickhouse_connect.driver.Client,
    splits: list[str],
    *,
    force: bool = False,
) -> None:
    sensor_cols = get_sensor_columns(client)
    csv_structure = build_csv_structure(sensor_cols)

    if force:
        client.command("DROP TABLE IF EXISTS hai_23_05")
    ensure_hai_table(client, sensor_cols)

    for split in splits:
        if split not in SPLITS:
            raise ValueError(f"Unknown split {split!r}; expected one of {list(SPLITS)}")

        existing = int(
            client.command(f"SELECT count() FROM hai_23_05 WHERE split = '{split}'")
        )
        if existing > 0:
            print(f"[skip] split={split} already has {existing:,} rows")
            continue

        data_file, label_file = SPLITS[split]
        t0 = time.perf_counter()
        print(f"[ingest] {split} ({data_file}) ...", flush=True)

        if label_file is None:
            client.command(
                f"""
                INSERT INTO hai_23_05
                SELECT
                    '{split}' AS split,
                    toUInt8(0) AS label,
                    timestamp AS ts,
                    * EXCEPT (timestamp)
                FROM url('{BASE_URL}/{data_file}', 'CSVWithNames', '{csv_structure}')
                """
            )
        else:
            client.command(
                f"""
                INSERT INTO hai_23_05
                SELECT
                    '{split}' AS split,
                    toUInt8(coalesce(l.label, 0)) AS label,
                    d.timestamp AS ts,
                    d.* EXCEPT (timestamp)
                FROM url('{BASE_URL}/{data_file}', 'CSVWithNames', '{csv_structure}') AS d
                LEFT JOIN url('{BASE_URL}/{label_file}', 'CSVWithNames', 'timestamp DateTime, label UInt8') AS l
                    ON d.timestamp = l.timestamp
                """
            )

        dt = time.perf_counter() - t0
        inserted = int(
            client.command(f"SELECT count() FROM hai_23_05 WHERE split = '{split}'")
        )
        print(f"[done] split={split}: {inserted:,} rows in {dt:.1f}s", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest HAI 23.05 into ClickHouse Cloud")
    parser.add_argument(
        "--splits",
        nargs="+",
        default=list(SPLITS.keys()),
        help="Subset of splits to ingest (default: all 6 splits)",
    )
    parser.add_argument("--force", action="store_true", help="Drop and recreate hai_23_05")
    args = parser.parse_args()

    client = get_client()
    try:
        ingest_splits(client, args.splits, force=args.force)
        summary = client.query_df(
            """
            SELECT
                split,
                count() AS rows,
                sum(label) AS attack_rows,
                min(ts) AS start_ts,
                max(ts) AS end_ts
            FROM hai_23_05
            GROUP BY split
            ORDER BY split
            """
        )
        print("\n=== hai_23_05 summary ===")
        print(summary.to_string(index=False))
    finally:
        client.close()


if __name__ == "__main__":
    main()
