import csv
import json
import shutil

import duckdb
import pytest

from tests.conftest import DATA
from writeback.clock import SimulatedClock
from writeback.diff import run_diff
from writeback.outbox import enqueue, idempotency_key
from writeback.targets import TARGETS, export_column

GOLDEN = DATA / "golden" / "golden_person.csv"
EXPORTS = DATA / "exports"
ENTITY_KEY = {"erp": "erp_contact_id", "webshop": "webshop_account_id"}


@pytest.fixture
def con(tmp_path):
    with duckdb.connect(str(tmp_path / "w.duckdb")) as c:
        yield c


@pytest.fixture
def diffed(con):
    summary = run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
    return con, summary


def outbox_rows(con):
    cur = con.execute("SELECT target_system, entity_id, changes FROM outbox")
    return [(s, e, json.loads(c)) for s, e, c in cur.fetchall()]


def test_figures(diffed):
    _, summary = diffed
    for system, protected in (("erp", 10), ("webshop", 0)):
        assert summary[system]["intents_created"] == 130
        assert summary[system]["protected_differences"] == protected
        assert summary[system]["missing_in_target"] == 0


def test_running_twice_adds_nothing(diffed):
    con, _ = diffed
    again = run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
    assert {s: c["intents_created"] for s, c in again.items()} == \
        {"erp": 0, "webshop": 0}
    assert con.execute("SELECT count(*) FROM outbox").fetchone()[0] == 260


def test_intents_match_truth(diffed, truth):
    con, _ = diffed
    got = {(s, e): sorted(c) for s, e, c in outbox_rows(con)}
    expected = {(t["target_system"], t["entity_id"]):
                sorted(t["changed_fields"].split("|"))
                for t in truth if t["changed_fields"]}
    assert got == expected


def test_one_row_per_record_with_before_and_after(diffed, golden, exports):
    con, _ = diffed
    rows = outbox_rows(con)
    assert len(rows) == len({(s, e) for s, e, _ in rows})
    by_entity = {(s, p[ENTITY_KEY[s]]): p for p in golden for s in ENTITY_KEY}
    for system, entity_id, changes in rows:
        spec = TARGETS[system]
        export = exports[system][entity_id]
        for field, change in changes.items():
            assert change["before"] == export[export_column(spec.fields[field])]
            assert change["after"] == by_entity[(system, entity_id)][field]


def test_d4_is_a_single_change_with_three_fields(diffed, truth):
    con, _ = diffed
    d4 = {(t["target_system"], t["entity_id"]) for t in truth if t["scenario"] == "D4"}
    rows = [c for s, e, c in outbox_rows(con) if (s, e) in d4]
    assert len(rows) == 30
    assert all(sorted(c) == ["email", "family_name", "phone"] for c in rows)


def test_format_only_differences_create_nothing(diffed, golden, exports, truth):
    """30 D0 records per system differ in the export only by case, spaces or
    phone separators: raw text differs, but no change may come out."""
    con, _ = diffed
    by_entity = {(s, p[ENTITY_KEY[s]]): p for p in golden for s in ENTITY_KEY}
    flagged = {(s, e) for s, e in con.execute(
        "SELECT DISTINCT target_system, entity_id FROM diff_findings").fetchall()}
    for system, spec in TARGETS.items():
        noisy = []
        for t in truth:
            if t["target_system"] != system or t["scenario"] != "D0":
                continue
            export = exports[system][t["entity_id"]]
            person = by_entity[(system, t["entity_id"])]
            if any(export[export_column(path)] != person[field]
                   for field, path in spec.fields.items()):
                noisy.append((system, t["entity_id"]))
        assert len(noisy) == 30
        assert not set(noisy) & flagged


def test_protected_field_is_reported_not_queued(diffed, truth):
    con, _ = diffed
    d5 = {t["entity_id"] for t in truth if t["scenario"] == "D5"}
    protected = con.execute(
        "SELECT entity_id, field FROM diff_findings WHERE kind = 'protected'"
    ).fetchall()
    assert {e for e, _ in protected} == d5
    assert {f for _, f in protected} == {"tax_id"}
    assert all("tax_id" not in c for _, _, c in outbox_rows(con))
    assert not d5 & {e for _, e, _ in outbox_rows(con)}


def test_missing_in_target(con, tmp_path):
    exports = tmp_path / "exports"
    shutil.copytree(EXPORTS, exports)
    path = exports / "webshop_export.csv"
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    gone = rows.pop(0)["id"]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    summary = run_diff(con, GOLDEN, exports, SimulatedClock().now())
    assert summary["webshop"]["missing_in_target"] == 1
    assert con.execute("SELECT DISTINCT entity_id FROM diff_findings "
                       "WHERE kind = 'missing'").fetchall() == [(gone,)]
    assert con.execute("SELECT count(*) FROM outbox WHERE entity_id = ?",
                       [gone]).fetchone()[0] == 0


def test_key_ignores_before_and_any_status(diffed):
    con, _ = diffed
    system, entity_id, changes = outbox_rows(con)[0]
    person_id = con.execute("SELECT person_id FROM outbox WHERE entity_id = ?",
                            [entity_id]).fetchone()[0]
    moved = {f: {"before": "something else", "after": c["after"]}
             for f, c in changes.items()}
    now = SimulatedClock().now()
    for status in ("processing", "done", "failed", "conflict"):
        con.execute("UPDATE outbox SET status = ? WHERE entity_id = ?",
                    [status, entity_id])
        assert enqueue(con, system, entity_id, person_id, moved, now) is None
    assert con.execute("SELECT count(*) FROM outbox").fetchone()[0] == 260
    # A different 'after' is a different change.
    assert idempotency_key(system, entity_id, {"email": "x@y.example"}) != \
        idempotency_key(system, entity_id, {f: c["after"] for f, c in changes.items()})
