"""Load the HAI 23.05 dataset into ClickHouse table `hai_23_05`, and open ClickHouse clients for the other files.

HAI is a public ICS (industrial control system) security dataset with labelled attacks.
Flow: this is the first step. server.py calibrates on `train1`; replay_live.py replays `test2` into `observations`.
Reads: CSV files on GitHub, through the ClickHouse url() function. Writes: `hai_23_05` (split, label, ts, 86 sensors).
`get_client()` reads CLICKHOUSE_* settings from `.env` files. This module never prints them.
Run: cd projects/amont ; uv run python -m amont.ingest_hai [--splits train1 test2] [--force] [--replace-splits]
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import clickhouse_connect
import pandas as pd
from dotenv import dotenv_values

# Public HAI 23.05 files in the icsdataset/hai GitHub repository.
BASE_URL = "https://media.githubusercontent.com/media/icsdataset/hai/master/hai-23.05"

# Split name -> (data CSV, label CSV). Train splits have no label file: their label is 0.
SPLITS: dict[str, tuple[str, str | None]] = {
    "train1": ("hai-train1.csv", None),
    "train2": ("hai-train2.csv", None),
    "train3": ("hai-train3.csv", None),
    "train4": ("hai-train4.csv", None),
    "test1": ("hai-test1.csv", "label-test1.csv"),
    "test2": ("hai-test2.csv", "label-test2.csv"),
}


def load_env() -> dict[str, str]:
    """Merge the settings of two `.env` files: repository root first, then projects/amont (it wins). Returns a dict."""
    root_env = Path(__file__).resolve().parents[4] / ".env"
    local_env = Path(__file__).resolve().parents[2] / ".env"
    merged: dict[str, str] = {}
    if root_env.exists():
        merged.update({k: v for k, v in dotenv_values(root_env).items() if v is not None})
    if local_env.exists():
        merged.update({k: v for k, v in dotenv_values(local_env).items() if v is not None})
    return merged


def get_client() -> clickhouse_connect.driver.Client:
    """Open a ClickHouse client. CLICKHOUSE_HOST and CLICKHOUSE_PASSWORD are required; the others have defaults."""
    env = load_env()
    return clickhouse_connect.get_client(
        host=env["CLICKHOUSE_HOST"],
        port=int(env.get("CLICKHOUSE_PORT", "443")),
        username=env.get("CLICKHOUSE_USER", "default"),
        password=env["CLICKHOUSE_PASSWORD"],
        database=env.get("CLICKHOUSE_DATABASE", "default"),
        secure=env.get("CLICKHOUSE_SECURE", "true").lower() in {"1", "true", "yes"},
        send_receive_timeout=300,  # seconds, chosen by hand
    )


def get_sensor_columns(client: clickhouse_connect.driver.Client) -> list[str]:
    """Read the column names of the test1 CSV through url(). Returns them without `timestamp`."""
    df = client.query_df(f"DESCRIBE url('{BASE_URL}/hai-test1.csv', 'CSVWithNames')")
    return [str(name) for name in df["name"].tolist() if name != "timestamp"]


def build_csv_structure(sensor_cols: list[str]) -> str:
    """Build the column-type string that url() needs: `timestamp DateTime` plus one Float64 per sensor."""
    cols = ["timestamp DateTime"] + [f"`{c}` Float64" for c in sensor_cols]
    return ", ".join(cols)


def ensure_hai_table(client: clickhouse_connect.driver.Client, sensor_cols: list[str]) -> None:
    """Create `hai_23_05` if missing: columns split, label, ts, then one Float64 per sensor. DDL only."""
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
    """Insert one labelled split into `hai_23_05`. Writes the rows with INSERT ... SELECT.

    If the label timestamps are unique, join labels to data on the timestamp.
    Otherwise (label-test2.csv has timestamps cut to the minute), rebuild 1 Hz timestamps from the data start.
    """
    # Case 1: label timestamps are unique, so a direct join works.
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

    # Case 2: duplicated label timestamps. Reconstruct 1 Hz timestamps aligned row-by-row with the data file start timestamp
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
    """Ingest the named splits into `hai_23_05`. A split that already has rows is skipped.

    `force` drops the whole table first. `replace_splits` deletes the selected splits first.
    """
    # Step 1: read the sensor columns and create the table.
    sensor_cols = get_sensor_columns(client)
    csv_structure = build_csv_structure(sensor_cols)

    if force:
        client.command("DROP TABLE IF EXISTS hai_23_05")
    ensure_hai_table(client, sensor_cols)

    # Step 2: ingest each split, skipping those already present.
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
    """Parse arguments, ingest the splits, then print rows, duplicate timestamps and attack rows per split."""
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
