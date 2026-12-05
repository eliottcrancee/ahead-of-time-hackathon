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
    p_dec.add_argument("--senior", action="store_true", help="Approver is a senior operator")

    sub.add_parser("dam-seed", help="[move 4] Seed normal dam history + runbook table")
    p_hai = sub.add_parser("dam-import-hai", help="[hybrid] Read a real HAI attack window from the cloud as agent_ro into local chDB")
    p_hai.add_argument("--split", default="test1")
    p_hai.add_argument("--end", default="2022-08-12 22:48:20", help="UTC end of the window (only the last 8 points are the attack)")
    p_hai.add_argument("--points", type=int, default=336, help="10-second buckets per series")
    p_inj = sub.add_parser("dam-inject", help="[move 4] Append an attack: frozen level sensor + uncommanded gate")
    p_inj.add_argument("--hours", type=int, default=8)
    p_dam = sub.add_parser("dam-run", help="[move 4] Read-only agents -> drafter -> critic -> HITL queue")
    p_dam.add_argument("--adversarial", action="store_true", help="Add an announced unsafe prescription")
    p_ro = sub.add_parser("ro-check", help="[move 4] Try a write with the agents' identity (must fail)")
    p_ro.add_argument("--sql", default="DROP TABLE prescriptions")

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
                senior=args.senior,
            )
            console.print_json(json.dumps(res))
        elif args.cmd == "dam-seed":
            from ahead_of_time_starter.incident import seed_dam

            console.print({"inserted": seed_dam(repo)})
        elif args.cmd == "dam-import-hai":
            from ahead_of_time_starter.incident import import_hai

            console.print(import_hai(repo, split=args.split, end=args.end, points=args.points))
        elif args.cmd == "dam-inject":
            from ahead_of_time_starter.incident import inject_incident

            console.print(inject_incident(repo, hours=args.hours))
        elif args.cmd == "dam-run":
            from ahead_of_time_starter.incident import DamIncidentPipeline

            res = DamIncidentPipeline(repo=repo).run(adversarial=args.adversarial)
            table = Table(title=f"Prescriptions (trace {res['trace_id'] or 'n/a'}, agents as {res['agent_identity']})")
            for col in ("id", "action_type", "risk_level", "critic_verdict", "status"):
                table.add_column(col)
            for r in res["prescriptions"]:
                table.add_row(r["id"], r["action_type"], r["risk_level"], r["critic_verdict"], r["status"])
            console.print(res["situation_summary"])
            console.print(table)
        elif args.cmd == "ro-check":
            from ahead_of_time_starter.readonly import AgentSQL, ReadOnlyViolation

            sql = AgentSQL(repo=repo)
            try:
                # skip the Python pre-check on purpose: show that ClickHouse itself refuses.
                sql.query_df(args.sql, skip_precheck=True)
                console.print(f"[red]WRITE SUCCEEDED as {sql.identity}: agents are NOT read-only[/red]")
                raise SystemExit(1)
            except ReadOnlyViolation as exc:
                console.print(f"[green]Refused as {sql.identity}[/green]: {exc}")
        elif args.cmd == "serve":
            repo.seed_demo_data(force=False)
            uvicorn.run("ahead_of_time_starter.api:app", host=args.host, port=args.port, reload=False)
    finally:
        flush_traces()
        repo.close()


if __name__ == "__main__":
    main()
