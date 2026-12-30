import copy
import csv
import json
import shutil
from datetime import timedelta

import duckdb
import httpx
import pytest

from tests.conftest import DATA, read_csv
from writeback.audit import first_broken, read_chain
from writeback.cli import main
from writeback.clock import SimulatedClock
from writeback.diff import run_diff
from writeback.targets import TARGETS, SimulatedApi, from_record, write_json
from writeback.worker import (RateLimiter, execute, max_requests_per_minute,
                              start_clock, wait_seconds)

GOLDEN = DATA / "golden" / "golden_person.csv"
EXPORTS = DATA / "exports"

# Expected figures per system: erp, webshop.
EXPECTED = {
    "status_done": (115, 115),
    "status_failed_not_found": (5, 5),
    "status_failed_retries_exhausted": (3, 3),
    "status_verification_failed": (2, 2),
    "status_conflict": (5, 5),
    "fields_written": (145, 145),
    "put_attempts": (147, 147),
    "audit_rows": (157, 157),
    "dry_run_planned": (130, 130),
    "dry_run_puts": (0, 0),
}

FIGURES_SQL = """
SELECT 'status_done', target_system, count(*) FROM outbox
    WHERE status = 'done' GROUP BY ALL
UNION ALL SELECT 'status_failed_' || last_error, target_system, count(*) FROM outbox
    WHERE status = 'failed' GROUP BY ALL
UNION ALL SELECT 'status_' || status, target_system, count(*) FROM outbox
    WHERE status IN ('verification_failed', 'conflict') GROUP BY ALL
UNION ALL SELECT 'fields_written', target_system, sum(len(json_keys(changes)))
    FROM outbox WHERE status = 'done' AND intent_id NOT IN (
        SELECT intent_id FROM audit_log WHERE action = 'skip_already_applied')
    GROUP BY ALL
UNION ALL SELECT 'put_attempts', target_system, count(*) FROM api_requests
    JOIN worker_runs USING (run_id) WHERE mode = 'run' AND method = 'PUT' GROUP BY ALL
UNION ALL SELECT 'audit_rows', target_system, count(*) FROM audit_log GROUP BY ALL
UNION ALL SELECT 'dry_run_puts', target_system, count(*) FILTER (WHERE method = 'PUT')
    FROM api_requests JOIN worker_runs USING (run_id) WHERE mode = 'dry_run' GROUP BY ALL
"""


def fresh_apis(clock):
    return {n: SimulatedApi.from_data(s, DATA, clock) for n, s in TARGETS.items()}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """diff -> dry run -> real run, on a fresh database. Returns what the
    tests need; they only open the database read-only."""
    tmp = tmp_path_factory.mktemp("worker")
    db = tmp / "w.duckdb"
    initial = {n: json.loads((DATA / "targets" / f"{n}_live.json").read_text("utf-8"))
               for n in TARGETS}
    with duckdb.connect(str(db)) as con:
        run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
        outbox_before = con.execute("SELECT * FROM outbox ORDER BY intent_id").fetchall()

        clock = start_clock(con)
        apis = fresh_apis(clock)
        execute(con, apis, clock, dry_run=True, plan_path=tmp / "plan.csv")
        outbox_after_dry = con.execute("SELECT * FROM outbox ORDER BY intent_id").fetchall()
        for name, api in apis.items():
            api.save(tmp / "after_dry" / f"{name}_live.json")

        clock = start_clock(con)
        apis = fresh_apis(clock)
        execute(con, apis, clock)
    return {"db": db, "tmp": tmp, "apis": apis, "initial": initial,
            "outbox_before": outbox_before, "outbox_after_dry": outbox_after_dry}


@pytest.fixture
def ro(world):
    with duckdb.connect(str(world["db"]), read_only=True) as con:
        yield con


def intents(con):
    cur = con.execute("SELECT target_system, entity_id, status, last_error, "
                      "attempts, changes FROM outbox")
    return {(s, e): {"status": st, "error": er, "attempts": a,
                     "changes": json.loads(c)}
            for s, e, st, er, a, c in cur.fetchall()}


def puts(con, system, entity_id):
    return [r[0] for r in con.execute(
        "SELECT requested_at FROM api_requests JOIN worker_runs USING (run_id) "
        "WHERE mode = 'run' AND method = 'PUT' AND target_system = ? "
        "AND entity_id = ? ORDER BY requested_at", [system, entity_id]).fetchall()]


def entities(truth, system, scenario):
    return [t["entity_id"] for t in truth
            if t["target_system"] == system and t["scenario"] == scenario]


def test_figures(world, ro):
    got = {(name, system): n for name, system, n in ro.execute(FIGURES_SQL).fetchall()}
    plan = read_csv(world["tmp"] / "plan.csv")
    for system in ("erp", "webshop"):
        got[("dry_run_planned", system)] = sum(r["target_system"] == system for r in plan)
    for name, (erp, webshop) in EXPECTED.items():
        assert (got.get((name, "erp"), 0), got.get((name, "webshop"), 0)) == \
            (erp, webshop), name


def test_each_change_ends_as_truth_says(ro, truth):
    got = intents(ro)
    for t in truth:
        if t["expected_status"] == "no_intent":
            continue
        row = got[(t["target_system"], t["entity_id"])]
        assert row["status"] == t["expected_status"], t
        assert row["attempts"] == int(t["put_attempts"]), t
        if t["expected_reason"]:
            assert row["error"] == t["expected_reason"], t
        assert len(puts(ro, t["target_system"], t["entity_id"])) == \
            int(t["put_attempts"]), t


def test_dry_run_touches_nothing(world, ro):
    assert world["outbox_after_dry"] == world["outbox_before"]
    for name in TARGETS:
        saved = world["tmp"] / "after_dry" / f"{name}_live.json"
        assert saved.read_bytes() == (DATA / "targets" / f"{name}_live.json").read_bytes()
    plan = read_csv(world["tmp"] / "plan.csv")
    for system in TARGETS:
        actions = [r["planned_action"] for r in plan if r["target_system"] == system]
        assert {a: actions.count(a) for a in set(actions)} == \
            {"put": 120, "skip_not_found": 5, "skip_conflict": 5}
    # A dry run writes nothing to the audit log either.
    assert ro.execute('SELECT min("at") FROM audit_log').fetchone()[0] >= \
        ro.execute("SELECT finished_at FROM worker_runs WHERE mode = 'dry_run'"
                   ).fetchone()[0]


def test_done_changes_are_live_exactly(world, ro):
    for (system, entity_id), row in intents(ro).items():
        if row["status"] != "done":
            continue
        live = from_record(TARGETS[system], world["apis"][system].state[entity_id])
        for field, change in row["changes"].items():
            assert live[field] == change["after"]


def test_c1_keeps_the_persons_email(world, truth):
    for system, spec in TARGETS.items():
        for eid in entities(truth, system, "C1"):
            final = from_record(spec, world["apis"][system].state[eid])["email"]
            assert final == from_record(spec, world["initial"][system][eid])["email"]


def test_d5_tax_id_never_changes(world, truth):
    for eid in entities(truth, "erp", "D5"):
        assert world["apis"]["erp"].state[eid]["nif"] == world["initial"]["erp"][eid]["nif"]


def test_d6_and_f3_f4_state(world, truth):
    for system in TARGETS:
        api = world["apis"][system]
        assert not set(entities(truth, system, "D6")) & set(api.state)
        for eid in entities(truth, system, "F4"):  # 200 on PUT, nothing stored
            assert api.state[eid] == world["initial"][system][eid]


def test_waits_between_attempts(ro, truth):
    for system in TARGETS:
        for eid in entities(truth, system, "F2"):
            first, second = puts(ro, system, eid)
            assert second - first >= timedelta(seconds=30)
        for scenario, waits in (("F1", [10, 20]), ("F3", [10, 20, 40, 80])):
            for eid in entities(truth, system, scenario):
                times = puts(ro, system, eid)
                gaps = [b - a for a, b in zip(times, times[1:])]
                assert all(g >= timedelta(seconds=w) for g, w in zip(gaps, waits))
                assert len(gaps) == len(waits)


def test_rate_limit(ro):
    assert all(n <= 60 for n in max_requests_per_minute(ro).values())


def test_rate_limiter_waits_for_the_window():
    clock = SimulatedClock()
    limiter = RateLimiter(clock)
    start = clock.now()
    for _ in range(60):
        limiter.wait("erp")
    limiter.wait("webshop")   # other system, own window
    assert clock.now() == start
    limiter.wait("erp")
    assert clock.now() == start + timedelta(seconds=60)


def test_audit_chain_and_any_tampering(ro):
    rows = read_chain(ro)
    assert len(rows) == 314 and first_broken(rows) is None
    for i, row in enumerate(rows):
        tampered = copy.deepcopy(rows)
        tampered[i]["outcome"] = "done" if row["outcome"] != "done" else "failed"
        assert first_broken(tampered) == row["audit_seq"]
    assert first_broken(rows[:10] + rows[11:]) == 12   # a row removed


def test_verify_audit_cli_on_a_copy(world, tmp_path, capsys):
    db = tmp_path / "copy.duckdb"
    shutil.copy(world["db"], db)
    assert main(["--db", str(db), "verify-audit"]) == 0
    with duckdb.connect(str(db)) as con:
        con.execute("UPDATE audit_log SET http_status = http_status + 1 "
                    "WHERE audit_seq = 100")
    assert main(["--db", str(db), "verify-audit"]) == 1
    assert "audit_seq=100" in capsys.readouterr().out


def _set_live(api, entity_id, field, value):
    *parents, leaf = api.spec.fields[field].split(".")
    node = api.state[entity_id]
    for key in parents:
        node = node[key]
    node[leaf] = value


def test_format_only_change_in_target_is_not_a_conflict(tmp_path, truth):
    """Someone re-typed the value in the target with another format (case,
    spaces, phone separators). Normalised as diff does, it still equals
    'before': the change goes ahead. A real change is still a conflict."""
    reformat = {"email": lambda v: f"  {v.upper()} ",
                "phone": lambda v: f"{v[:3]} {v[3:6]}-{v[6:]}",
                "family_name": lambda v: f" {v.replace(' ', '   ')} "}
    with duckdb.connect(str(tmp_path / "w.duckdb")) as con:
        run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
        clock = start_clock(con)
        apis = fresh_apis(clock)
        rows = intents(con)
        touched, real = [], []
        for system, api in apis.items():
            d4 = entities(truth, system, "D4")
            for eid in d4[:3]:   # email, phone and surname all re-formatted
                for field, change in rows[(system, eid)]["changes"].items():
                    _set_live(api, eid, field, reformat[field](change["before"]))
                touched.append((system, eid))
            real.append((system, d4[3]))
            _set_live(api, d4[3], "phone", "011111111")   # a genuine edit
        execute(con, apis, clock)
        final = intents(con)
    assert all(final[k]["status"] == "done" for k in touched)
    assert all(final[k]["status"] == "conflict" for k in real)
    assert all(final[k]["error"] == "changed_in_target:phone" for k in real)


class FlakyGetApi(SimulatedApi):
    """Test-only API: the first two GETs of one record answer 500."""

    def __init__(self, base: SimulatedApi, entity_id: str):
        super().__init__(base.spec, base.state, base.faults, base.clock)
        self.flaky, self.gets = entity_id, 0

    def _respond(self, request, entity_id):
        if request.method == "GET" and entity_id == self.flaky:
            self.gets += 1
            if self.gets <= 2:
                return httpx.Response(500, json={"error": "internal_error"})
        return super()._respond(request, entity_id)


def audit_actions(con, system, entity_id):
    return [r for r in con.execute(
        "SELECT action, http_status, outcome FROM audit_log "
        "WHERE target_system = ? AND entity_id = ? ORDER BY audit_seq",
        [system, entity_id]).fetchall()]


def test_transient_get_failure_is_retried(tmp_path, truth):
    eid = entities(truth, "erp", "D1")[0]
    with duckdb.connect(str(tmp_path / "w.duckdb")) as con:
        run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
        clock = start_clock(con)
        apis = fresh_apis(clock)
        apis["erp"] = FlakyGetApi(apis["erp"], eid)
        execute(con, apis, clock)
        row = intents(con)[("erp", eid)]
        actions = audit_actions(con, "erp", eid)
        assert len(puts(con, "erp", eid)) == 1
    assert (row["status"], row["attempts"], row["error"]) == ("done", 3, None)
    assert actions == [("get", 500, "retry_scheduled"),
                       ("get", 500, "retry_scheduled"),
                       ("put", 200, "done")]


class FlakyReadBackApi(SimulatedApi):
    """Test-only API: accepts the PUT of one record, then answers 500 to
    the read-back GET that follows it, once."""

    def __init__(self, base: SimulatedApi, entity_id: str):
        super().__init__(base.spec, base.state, base.faults, base.clock)
        self.flaky, self.put_seen, self.failed = entity_id, False, False

    def _respond(self, request, entity_id):
        if entity_id == self.flaky:
            if request.method == "PUT":
                self.put_seen = True
            elif self.put_seen and not self.failed:
                self.failed = True
                return httpx.Response(500, json={"error": "internal_error"})
        return super()._respond(request, entity_id)


def test_transient_read_back_failure_is_retried(tmp_path, truth):
    eid = entities(truth, "erp", "D1")[0]
    with duckdb.connect(str(tmp_path / "w.duckdb")) as con:
        run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
        clock = start_clock(con)
        apis = fresh_apis(clock)
        apis["erp"] = FlakyReadBackApi(apis["erp"], eid)
        execute(con, apis, clock)
        row = intents(con)[("erp", eid)]
        actions = audit_actions(con, "erp", eid)
        assert len(puts(con, "erp", eid)) == 1
    assert (row["status"], row["attempts"], row["error"]) == ("done", 2, None)
    assert actions == [("put", 200, "unverified"),
                       ("get", 500, "retry_scheduled"),
                       ("skip_already_applied", 200, "done")]


class ForbiddenGetApi(SimulatedApi):
    """Test-only API: every GET of one record answers 403."""

    def __init__(self, base: SimulatedApi, entity_id: str):
        super().__init__(base.spec, base.state, base.faults, base.clock)
        self.forbidden = entity_id

    def _respond(self, request, entity_id):
        if request.method == "GET" and entity_id == self.forbidden:
            return httpx.Response(403, json={"error": "forbidden"})
        return super()._respond(request, entity_id)


def test_get_4xx_fails_without_retry_and_is_audited(tmp_path, truth):
    eid = entities(truth, "erp", "D1")[0]
    with duckdb.connect(str(tmp_path / "w.duckdb")) as con:
        run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
        clock = start_clock(con)
        apis = fresh_apis(clock)
        apis["erp"] = ForbiddenGetApi(apis["erp"], eid)
        execute(con, apis, clock)
        row = intents(con)[("erp", eid)]
        actions = audit_actions(con, "erp", eid)
        assert puts(con, "erp", eid) == []
    assert (row["status"], row["error"]) == ("failed", "get_http_403")
    assert actions == [("get", 403, "failed")]


@pytest.mark.parametrize("header, attempts, seconds", [
    ({"Retry-After": "30"}, 1, 30),
    ({}, 1, 10),
    ({}, 4, 80),
    ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, 2, 20),  # a date: usual wait
])
def test_wait_seconds(header, attempts, seconds):
    assert wait_seconds(httpx.Response(429, headers=header), attempts) == seconds


def test_already_applied_change_is_done_without_put(tmp_path, truth):
    eid = entities(truth, "webshop", "D2")[0]
    with duckdb.connect(str(tmp_path / "w.duckdb")) as con:
        run_diff(con, GOLDEN, EXPORTS, SimulatedClock().now())
        clock = start_clock(con)
        apis = fresh_apis(clock)
        for field, change in intents(con)[("webshop", eid)]["changes"].items():
            _set_live(apis["webshop"], eid, field, change["after"])
        execute(con, apis, clock)
        row = intents(con)[("webshop", eid)]
        actions = audit_actions(con, "webshop", eid)
        assert puts(con, "webshop", eid) == []
        figures = {(n, sys): v for n, sys, v in con.execute(FIGURES_SQL).fetchall()}
    # Not counted as written: one change fewer than the usual 145 fields.
    n_fields = len(row["changes"])
    assert figures[("fields_written", "webshop")] == 145 - n_fields
    assert figures[("put_attempts", "webshop")] == 147 - 1
    assert (row["status"], row["attempts"], row["error"]) == ("done", 0, None)
    assert actions == [("skip_already_applied", 200, "done")]
