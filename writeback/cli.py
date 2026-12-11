"""Command-line entry point: generate data with `python -m generator`,
then diff, run, export-live, verify-audit and report."""

import argparse
from pathlib import Path

import duckdb

from writeback.clock import SimulatedClock

DEFAULT_DB = Path("build/writeback.duckdb")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="writeback",
        description=(
            "Reverse ETL demo: compare the warehouse golden record with each "
            "target system and write the corrections back safely. "
            "Synthetic data and simulated APIs only."
        ),
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB,
                        help="working DuckDB file (default: %(default)s)")
    sub = parser.add_subparsers(dest="command")

    diff = sub.add_parser("diff", help="compare golden vs exports and queue changes")
    diff.add_argument("--golden", type=Path,
                      default=Path("data/golden/golden_person.csv"))
    diff.add_argument("--exports", type=Path, default=Path("data/exports"),
                      help="folder with <system>_export.csv")

    run = sub.add_parser("run", help="empty the outbox against the target APIs")
    run.add_argument("--dry-run", action="store_true",
                     help="read and check only: no PUT, queue untouched")
    run.add_argument("--data", type=Path, default=Path("data"),
                     help="folder with targets/<system>_live.json")
    run.add_argument("--state-dir", type=Path, default=Path("build"),
                     help="where the live API state is saved after a real run")
    run.add_argument("--plan", type=Path, default=Path("build/dry_run_plan.csv"))

    export = sub.add_parser(
        "export-live", help="export the live API state like yesterday's export")
    export.add_argument("--data", type=Path, default=Path("data"),
                        help="initial state, used if nothing was saved yet")
    export.add_argument("--state-dir", type=Path, default=Path("build"),
                        help="where the last real run saved the live state")
    export.add_argument("--out", type=Path, default=Path("build/exports"))

    sub.add_parser("verify-audit", help="check the audit log hash chain")
    sub.add_parser("report", help="print the figures of the whole run")
    return parser


def cmd_diff(args) -> int:
    from writeback.diff import run_diff

    args.db.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(args.db)) as con:
        summary = run_diff(con, args.golden, args.exports, SimulatedClock().now())
        total = con.execute("SELECT count(*) FROM outbox").fetchone()[0]
    for system, counts in summary.items():
        print(system, " ".join(f"{k}={v}" for k, v in counts.items()))
    print(f"outbox_rows={total}")
    return 0


def cmd_run(args) -> int:
    from writeback.worker import execute, load_apis, start_clock

    with duckdb.connect(str(args.db)) as con:
        clock = start_clock(con)
        apis = load_apis(args.data, args.state_dir, clock)
        run_id = execute(con, apis, clock, dry_run=args.dry_run,
                         plan_path=args.plan)
        if args.dry_run:
            print(f"dry_run plan written to {args.plan}")
        else:
            for name, api in apis.items():
                api.save(args.state_dir / f"{name}_live.json")
        for system, method, n in con.execute(
                "SELECT target_system, method, count(*) FROM api_requests "
                "WHERE run_id = ? GROUP BY ALL ORDER BY ALL", [run_id]).fetchall():
            print(f"{system} {method.lower()}_requests={n}")
        for system, status, n in con.execute(
                "SELECT target_system, status, count(*) FROM outbox "
                "GROUP BY ALL ORDER BY ALL").fetchall():
            print(f"{system} status_{status}={n}")
    return 0


def cmd_export_live(args) -> int:
    from writeback.export import export_live
    from writeback.targets import TARGETS
    from writeback.worker import load_state

    states = {n: load_state(n, args.data, args.state_dir) for n in TARGETS}
    for system, n in export_live(states, args.out).items():
        print(f"{system} exported_records={n} -> {args.out / (system + '_export.csv')}")
    return 0


def cmd_report(args) -> int:
    from writeback.report import compute_figures, format_table

    with duckdb.connect(str(args.db)) as con:
        print(format_table(compute_figures(con)))
    return 0


def cmd_verify_audit(args) -> int:
    from writeback.audit import first_broken, read_chain

    with duckdb.connect(str(args.db), read_only=True) as con:
        rows = read_chain(con)
    broken = first_broken(rows)
    if broken is not None:
        print(f"audit chain BROKEN at audit_seq={broken}")
        return 1
    print(f"audit chain OK: {len(rows)} rows")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "diff":
        return cmd_diff(args)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "export-live":
        return cmd_export_live(args)
    if args.command == "verify-audit":
        return cmd_verify_audit(args)
    if args.command == "report":
        return cmd_report(args)
    parser.print_help()
    return 0
