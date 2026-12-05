"""CLI entrypoint for rapid hackathon iteration and live demos."""

from __future__ import annotations

import argparse
import json

import uvicorn
from rich.console import Console
from rich.table import Table

from ahead_of_time_starter.agent import ForecastPrescribeAgent
from ahead_of_time_starter.db import ClickHouseRepo
from ahead_of_time_starter.forecaster import TimestralService
from ahead_of_time_starter.observability import flush_traces

console = Console()


def main() -> None:
    parser = argparse.ArgumentParser(prog="ahead-of-time", description="Forecast, then prescribe CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seed = sub.add_parser("seed", help="Seed demo telemetry into ClickHouse")
    p_seed.add_argument("--force", action="store_true")

    p_bt = sub.add_parser("backtest", help="Run unseen-data rolling backtest with Timestral")
    p_bt.add_argument("--series", default="dc-paris-gpu-temp")
    p_bt.add_argument("--horizon", type=int, default=24)
    p_bt.add_argument("--windows", type=int, default=3)

    p_fc = sub.add_parser("forecast", help="Run Timestral forecast on a series")
    p_fc.add_argument("--series", default="dc-paris-gpu-temp")
    p_fc.add_argument("--horizon", type=int, default=24)

    p_rx = sub.add_parser("prescribe", help="Run full Forecast -> Mistral Large 4 -> HITL queue pipeline")
    p_rx.add_argument("--series", default="dc-paris-gpu-temp")
    p_rx.add_argument("--horizon", type=int, default=24)
    p_rx.add_argument("--goal", default="Prevent SLA breaches, thermal spikes, or capacity overload while minimizing cost.")

    sub.add_parser("approvals", help="List prescriptions awaiting or completed HITL review")

    p_dec = sub.add_parser("decide", help="Approve or reject a pending prescription")
    p_dec.add_argument("id")
    p_dec.add_argument("--approve", action="store_true")
    p_dec.add_argument("--reject", action="store_true")
    p_dec.add_argument("--reviewer", default="operator")
    p_dec.add_argument("--note", default="")

    p_srv = sub.add_parser("serve", help="Start FastAPI server + HITL dashboard")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)

    args = parser.parse_args()
    repo = ClickHouseRepo()

    try:
        if args.cmd == "seed":
            res = repo.seed_demo_data(force=args.force)
            console.print(res)
        elif args.cmd == "backtest":
            repo.seed_demo_data(force=False)
            df = repo.get_series(args.series)
            res = TimestralService().backtest(df["value"].tolist(), horizon=args.horizon, n_windows=args.windows)
            console.print_json(json.dumps({k: v for k, v in res.items() if k != "windows"}))
        elif args.cmd == "forecast":
            repo.seed_demo_data(force=False)
            df = repo.get_series(args.series)
            res = TimestralService().forecast(df["value"].tolist(), horizon=args.horizon).to_dict()
            console.print_json(json.dumps(res))
        elif args.cmd == "prescribe":
            repo.seed_demo_data(force=False)
            res = ForecastPrescribeAgent(repo=repo).run(series_id=args.series, horizon=args.horizon, goal=args.goal)
            console.print_json(json.dumps(res))
        elif args.cmd == "approvals":
            rows = repo.list_prescriptions()
            table = Table(title="HITL Prescription Queue")
            for col in ("id", "series_id", "action_type", "target", "risk_level", "status"):
                table.add_column(col)
            for r in rows:
                table.add_row(str(r["id"]), str(r["series_id"]), str(r["action_type"]), str(r["target"]), str(r["risk_level"]), str(r["status"]))
            console.print(table)
        elif args.cmd == "decide":
            if args.approve == args.reject:
                raise SystemExit("Pass exactly one of --approve or --reject")
            res = ForecastPrescribeAgent(repo=repo).decide(
                prescription_id=args.id,
                approve=args.approve,
                reviewer=args.reviewer,
                note=args.note,
            )
            console.print_json(json.dumps(res))
        elif args.cmd == "serve":
            repo.seed_demo_data(force=False)
            uvicorn.run("ahead_of_time_starter.api:app", host=args.host, port=args.port, reload=False)
    finally:
        flush_traces()
        repo.close()


if __name__ == "__main__":
    main()
