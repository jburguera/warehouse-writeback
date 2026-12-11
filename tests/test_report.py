"""The whole demo through the CLI, on a temporary folder, checked against
tests/expected_figures.csv (SPEC section 8)."""

import csv
from pathlib import Path

import duckdb
import pytest

from tests.conftest import DATA, read_csv
from writeback.cli import main
from writeback.export import export_live
from writeback.report import FIGURES, compute_figures
from writeback.targets import TARGETS
from writeback.worker import load_state

EXPECTED = Path(__file__).with_name("expected_figures.csv")


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("demo")
    db, build = tmp / "w.duckdb", tmp / "build"
    common = ["--data", str(DATA), "--state-dir", str(build)]
    steps = [
        ["diff", "--golden", str(DATA / "golden" / "golden_person.csv"),
         "--exports", str(DATA / "exports")],
        ["run", "--dry-run", *common, "--plan", str(tmp / "plan.csv")],
        ["run", *common],
        ["export-live", *common, "--out", str(build / "exports")],
        ["diff", "--golden", str(DATA / "golden" / "golden_person.csv"),
         "--exports", str(build / "exports")],
        ["run", *common],
        ["verify-audit"],
        ["report"],
    ]
    for step in steps:
        assert main(["--db", str(db), *step]) == 0, step
    with duckdb.connect(str(db)) as con:
        figures = compute_figures(con)
    return {"tmp": tmp, "build": build, "figures": figures}


def test_figures_match_expected(demo):
    expected = read_csv(EXPECTED)
    assert [r["figure"] for r in expected] == [f for f, _ in FIGURES]
    got = {r["figure"]: r for r in demo["figures"]}
    for exp in expected:
        row = got[exp["figure"]]
        for column in ("erp", "webshop", "total"):
            want = exp[column]
            if want.startswith("<="):
                assert row[column] <= int(want[2:]), (exp["figure"], column)
            elif want == "":
                assert row[column] is None, (exp["figure"], column)
            else:
                assert row[column] == int(want), (exp["figure"], column)


def test_report_marks_stages_that_never_ran(tmp_path):
    with duckdb.connect(str(tmp_path / "empty.duckdb")) as con:
        rows = compute_figures(con)
    assert all(r["erp"] is None and r["total"] is None for r in rows)


def test_live_export_has_yesterdays_format(tmp_path, truth):
    """Exporting the initial live state gives yesterday's export except for
    what changed after it: C1 rows differ and D6 rows are gone."""
    states = {n: load_state(n, DATA, tmp_path / "nothing_saved") for n in TARGETS}
    export_live(states, tmp_path)
    scenario = {(t["target_system"], t["entity_id"]): t["scenario"] for t in truth}
    for system in TARGETS:
        with (DATA / "exports" / f"{system}_export.csv").open(encoding="utf-8") as f:
            old_header, *old = list(csv.reader(f))
        with (tmp_path / f"{system}_export.csv").open(encoding="utf-8") as f:
            new_header, *new = list(csv.reader(f))
        assert new_header == old_header
        old, new = {r[0]: r for r in old}, {r[0]: r for r in new}
        assert {scenario[(system, e)] for e in old.keys() - new.keys()} == {"D6"}
        assert {scenario[(system, e)] for e in old.keys() & new.keys()
                if old[e] != new[e]} == {"C1"}
        assert len(old.keys() - new.keys()) == 5 and len(new.keys() - old.keys()) == 0


def test_second_run_changes_nothing(demo, tmp_path):
    """Exporting again after the second run gives byte-identical files to
    the export taken before it: the second run touched nothing."""
    states = {n: load_state(n, DATA, demo["build"]) for n in TARGETS}
    export_live(states, tmp_path)
    for system in TARGETS:
        name = f"{system}_export.csv"
        assert (tmp_path / name).read_bytes() == \
            (demo["build"] / "exports" / name).read_bytes()
