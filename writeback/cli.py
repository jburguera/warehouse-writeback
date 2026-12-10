"""Command-line entry point. Subcommands are added in later blocks."""

import argparse


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="writeback",
        description=(
            "Reverse ETL demo: compare the warehouse golden record with each "
            "target system and write the corrections back safely. "
            "Synthetic data and simulated APIs only."
        ),
    )


def main(argv: list[str] | None = None) -> int:
    build_parser().parse_args(argv)
    return 0
