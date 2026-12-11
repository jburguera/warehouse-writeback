"""Command-line entry point. More subcommands are added in later blocks."""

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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "diff":
        return cmd_diff(args)
    parser.print_help()
    return 0
