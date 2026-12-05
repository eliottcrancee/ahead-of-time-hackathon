"""Ingest the HAI 23.05 ICS dataset directly into ClickHouse Cloud via url()."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import clickhouse_connect
import pandas as pd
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


def _ingest_with_reconstructed_labels(
    client: clickhouse_connect.driver.Client,
    split: str,
    data_file: str,
    label_file: str,
    csv_structure: str,
) -> None:
    """Handle label CSVs whose timestamps were truncated to minutes (e.g. label-test2.csv)."""
    label_df = pd.read_csv(f"{BASE_URL}/{label_file}")
    if label_df["timestamp"].nunique() == len(label_df):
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
        return

    # Reconstruct 1 Hz timestamps aligned row-by-row with the data file start timestamp
    start_ts = client.command(
        f"SELECT min(timestamp) FROM url('{BASE_URL}/{data_file}', 'CSVWithNames', 'timestamp DateTime')"
    )
    reconstructed = pd.DataFrame(
        {
            "ts": pd.date_range(pd.Timestamp(start_ts, tz="UTC"), periods=len(label_df), freq="1s"),
            "label": label_df["label"].astype("uint8"),
        }
    )
    client.command("DROP TABLE IF EXISTS _hai_labels_tmp")
    client.command("CREATE TABLE _hai_labels_tmp (ts DateTime('UTC'), label UInt8) ENGINE = MergeTree() ORDER BY ts")
    try:
        client.insert_df("_hai_labels_tmp", reconstructed)
        client.command(
            f"""
            INSERT INTO hai_23_05
            SELECT
                '{split}' AS split,
                toUInt8(coalesce(l.label, 0)) AS label,
                d.timestamp AS ts,
                d.* EXCEPT (timestamp)
            FROM url('{BASE_URL}/{data_file}', 'CSVWithNames', '{csv_structure}') AS d
            LEFT JOIN _hai_labels_tmp AS l
                ON d.timestamp = l.ts
            """
        )
    finally:
        client.command("DROP TABLE IF EXISTS _hai_labels_tmp")


def ingest_splits(
    client: clickhouse_connect.driver.Client,
    splits: list[str],
    *,
    force: bool = False,
    replace_splits: bool = False,
) -> None:
    sensor_cols = get_sensor_columns(client)
    csv_structure = build_csv_structure(sensor_cols)

    if force:
        client.command("DROP TABLE IF EXISTS hai_23_05")
    ensure_hai_table(client, sensor_cols)

    for split in splits:
        if split not in SPLITS:
            raise ValueError(f"Unknown split {split!r}; expected one of {list(SPLITS)}")

        if replace_splits and not force:
            client.command(f"ALTER TABLE hai_23_05 DELETE WHERE split = '{split}' SETTINGS mutations_sync = 1")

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
            _ingest_with_reconstructed_labels(client, split, data_file, label_file, csv_structure)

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
    parser.add_argument("--replace-splits", action="store_true", help="Delete and re-ingest selected splits")
    args = parser.parse_args()

    client = get_client()
    try:
        ingest_splits(client, args.splits, force=args.force, replace_splits=args.replace_splits)
        summary = client.query_df(
            """
            SELECT
                split,
                count() AS rows,
                uniqExact(ts) AS unique_ts,
                count() - uniqExact(ts) AS duplicates,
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
