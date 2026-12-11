"""`writeback report`: the figures of SPEC section 8, read from the database."""

from pathlib import Path

from writeback import audit
from writeback.diff import SQL_DIR, create_diff_tables
from writeback.outbox import create_outbox
from writeback.targets import TARGETS
from writeback.worker import WORKER_DDL, max_requests_per_minute

# (figure, stage it needs): a figure whose stage never ran is None, not 0.
FIGURES = [
    ("target_records", "diff"),
    ("intents_created", "diff"),
    ("protected_differences", "diff"),
    ("dry_run_planned", "dry_run"),
    ("dry_run_puts", "dry_run"),
    ("status_done", "run"),
    ("status_failed_not_found", "run"),
    ("status_failed_retries_exhausted", "run"),
    ("status_verification_failed", "run"),
    ("status_conflict", "run"),
    ("fields_written", "run"),
    ("put_attempts", "run"),
    ("audit_rows", "run"),
    ("second_diff_open_differences", "second_diff"),
    ("second_diff_missing_in_target", "second_diff"),
    ("second_diff_new_intents", "second_diff"),
    ("second_run_puts", "second_run"),
    ("max_requests_per_minute", "run"),
]
# A maximum, not a count: it has no total.
NO_TOTAL = {"max_requests_per_minute"}


def stages_run(con) -> set[str]:
    diffs = con.execute("SELECT count(*) FROM diff_runs").fetchone()[0]
    runs = dict(con.execute(
        "SELECT mode, count(*) FROM worker_runs GROUP BY mode").fetchall())
    done = set()
    if diffs >= 1:
        done.add("diff")
    if diffs >= 2:
        done.add("second_diff")
    if runs.get("dry_run", 0) >= 1:
        done.add("dry_run")
    if runs.get("run", 0) >= 1:
        done.add("run")
    if runs.get("run", 0) >= 2:
        done.add("second_run")
    return done


def compute_figures(con) -> list[dict]:
    """One dict per figure: {figure, erp, webshop, total}."""
    for ddl in (create_outbox, create_diff_tables, audit.create_audit):
        ddl(con)
    con.execute(WORKER_DDL)
    got = {(f, s): v for f, s, v in con.execute(
        (Path(SQL_DIR) / "report.sql").read_text("utf-8")).fetchall()}
    for system, n in max_requests_per_minute(con).items():
        got[("max_requests_per_minute", system)] = n

    stages = stages_run(con)
    rows = []
    for figure, stage in FIGURES:
        row = {"figure": figure}
        for system in TARGETS:
            row[system] = int(got.get((figure, system), 0)) if stage in stages else None
        values = [row[s] for s in TARGETS]
        row["total"] = (None if figure in NO_TOTAL or None in values
                        else sum(values))
        rows.append(row)
    return rows


def format_table(rows: list[dict]) -> str:
    def cell(v):
        return "-" if v is None else str(v)
    header = ["figure", *TARGETS, "total"]
    lines = [header] + [[r["figure"], *(cell(r[s]) for s in TARGETS),
                         cell(r["total"])] for r in rows]
    widths = [max(len(line[i]) for line in lines) for i in range(len(header))]
    return "\n".join(
        "  ".join(c.ljust(w) if i == 0 else c.rjust(w)
                  for i, (c, w) in enumerate(zip(line, widths)))
        for line in lines)
