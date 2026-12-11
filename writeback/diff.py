"""Compare the golden record with each target's export and queue changes.

CSV files are read as text (all_varchar): otherwise DuckDB would turn
'046284066' or '06609' into numbers and drop the leading zero.
"""

from datetime import datetime
from pathlib import Path

import duckdb

from writeback.outbox import create_outbox, enqueue, utc_naive
from writeback.targets import TARGETS, TargetSpec, export_column

SQL_DIR = Path(__file__).resolve().parents[1] / "sql"
GOLDEN_FIELDS = ["given_name", "family_name", "email", "phone",
                 "postal_code", "tax_id"]

DIFF_DDL = """
CREATE SEQUENCE IF NOT EXISTS diff_run_seq;
CREATE TABLE IF NOT EXISTS diff_runs (
    run_id     BIGINT PRIMARY KEY DEFAULT nextval('diff_run_seq'),
    run_at     TIMESTAMP NOT NULL,
    exports    VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS diff_findings (
    run_id        BIGINT NOT NULL,
    target_system VARCHAR NOT NULL,
    entity_id     VARCHAR NOT NULL,
    person_id     VARCHAR NOT NULL,
    field         VARCHAR NOT NULL,
    kind          VARCHAR NOT NULL,  -- change | protected | missing
    before        VARCHAR,
    after         VARCHAR
);
-- Counts of each diff run per system, read by `writeback report`.
CREATE TABLE IF NOT EXISTS diff_summary (
    run_id        BIGINT NOT NULL,
    target_system VARCHAR NOT NULL,
    figure        VARCHAR NOT NULL,
    value         BIGINT NOT NULL
);
-- Same value, different format: not a difference.
CREATE OR REPLACE MACRO norm_value(field, v) AS CASE
    WHEN field = 'email' THEN lower(regexp_replace(v, '\\s+', '', 'g'))
    WHEN field = 'phone' THEN regexp_replace(v, '[^0-9]', '', 'g')
    WHEN field IN ('given_name', 'family_name')
        THEN trim(regexp_replace(v, '\\s+', ' ', 'g'))
    ELSE v
END;
"""


def create_diff_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(DIFF_DDL)


def _load_inputs(con, spec: TargetSpec, golden_csv: Path,
                 export_csv: Path) -> None:
    """Build golden_long, export_long and field_map for one system.
    Column names come from our own TargetSpec, never from the data."""
    fields = [f for f in GOLDEN_FIELDS if f in spec.fields]
    con.execute("CREATE OR REPLACE TEMP TABLE field_map "
                "(field VARCHAR, export_column VARCHAR, protected BOOLEAN)")
    con.executemany("INSERT INTO field_map VALUES (?, ?, ?)",
                    [[f, export_column(spec.fields[f]), f in spec.protected]
                     for f in fields])

    id_column = f"{spec.name}_{'contact' if spec.name == 'erp' else 'account'}_id"
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE golden_long AS
        SELECT {id_column} AS entity_id, person_id, field, value
        FROM (UNPIVOT (SELECT * FROM read_csv(?, all_varchar = true, header = true))
              ON {', '.join(fields)} INTO NAME field VALUE value)
    """, [str(golden_csv)])
    con.execute("CREATE OR REPLACE TEMP TABLE export_raw AS SELECT * FROM "
                "read_csv(?, all_varchar = true, header = true)", [str(export_csv)])
    # INCLUDE NULLS keeps empty cells, so an emptied field is still compared.
    columns = ", ".join(export_column(spec.fields[f]) for f in fields)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE export_long AS
        SELECT u.id AS entity_id, m.field, u.value
        FROM export_raw
            UNPIVOT INCLUDE NULLS (value FOR export_column IN ({columns})) AS u
        JOIN field_map AS m USING (export_column)
    """)


def run_diff(con, golden_csv: Path, exports_dir: Path,
             now: datetime) -> dict[str, dict[str, int]]:
    """Compare every target, store the findings and queue one change per
    record with writable differences. Returns counts per system."""
    create_outbox(con)
    create_diff_tables(con)
    query = (SQL_DIR / "diff.sql").read_text("utf-8")
    run_id = con.execute(
        "INSERT INTO diff_runs (run_at, exports) VALUES (?, ?) RETURNING run_id",
        [utc_naive(now), str(exports_dir)]).fetchone()[0]

    summary = {}
    for name, spec in TARGETS.items():
        _load_inputs(con, spec, golden_csv, exports_dir / f"{name}_export.csv")
        findings = con.execute(query).fetchall()
        con.executemany(
            "INSERT INTO diff_findings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [[run_id, name, *row] for row in findings])

        # Group the writable differences: one change per record.
        changes: dict[tuple[str, str], dict] = {}
        for entity_id, person_id, field, kind, before, after in findings:
            if kind == "change":
                changes.setdefault((entity_id, person_id), {})[field] = {
                    "before": before, "after": after}
        created = sum(
            enqueue(con, name, entity_id, person_id, fields, now) is not None
            for (entity_id, person_id), fields in changes.items())

        summary[name] = {
            "target_records": con.execute(
                "SELECT count(*) FROM export_raw").fetchone()[0],
            "open_differences": len(changes),
            "intents_created": created,
            "protected_differences": len(
                {f[0] for f in findings if f[3] == "protected"}),
            "missing_in_target": len(
                {f[0] for f in findings if f[3] == "missing"}),
        }
        con.executemany("INSERT INTO diff_summary VALUES (?, ?, ?, ?)",
                        [[run_id, name, k, v] for k, v in summary[name].items()])
    return summary
