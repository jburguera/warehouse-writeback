"""Export the live state of each API in the same CSV format as yesterday's
export, so a second diff can compare it with the golden record.

A record deleted in the target is simply not in its state, so it is not in
the export: the second diff reports it as missing_in_target.
"""

import csv
from pathlib import Path

from writeback.targets import TARGETS, TargetSpec, export_column, from_record


def export_rows(spec: TargetSpec, state: dict) -> tuple[list[str], list[dict]]:
    columns = ["id"] + [export_column(path) for path in spec.fields.values()]
    rows = []
    for entity_id in sorted(state):
        values = from_record(spec, state[entity_id])
        rows.append({"id": entity_id,
                     **{export_column(spec.fields[f]): v for f, v in values.items()}})
    return columns, rows


def write_export(path: Path, spec: TargetSpec, state: dict) -> int:
    columns, rows = export_rows(spec, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def export_live(states: dict[str, dict], out_dir: Path) -> dict[str, int]:
    """Write <system>_export.csv for every target. Returns rows per system."""
    return {name: write_export(Path(out_dir) / f"{name}_export.csv",
                               TARGETS[name], states[name])
            for name in TARGETS}
