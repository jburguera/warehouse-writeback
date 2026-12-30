"""The worker: empties the outbox, one change at a time.

For each change: read the live record, check nobody touched it since the
export, write only the changed fields, and read again to confirm.
Waits use the simulated clock, so nothing ever really sleeps.
"""

import csv
import json
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from writeback import audit
from writeback.clock import DEFAULT_START, SimulatedClock
from writeback.diff import create_diff_tables
from writeback.outbox import claim_batch, utc_naive
from writeback.targets import TARGETS, SimulatedApi, from_record, to_payload

MAX_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 10      # then 20, 40, 80
REQUESTS_PER_MINUTE = 60
WINDOW = timedelta(seconds=60)

WORKER_DDL = """
CREATE SEQUENCE IF NOT EXISTS worker_run_seq;
CREATE TABLE IF NOT EXISTS worker_runs (
    run_id      BIGINT PRIMARY KEY DEFAULT nextval('worker_run_seq'),
    mode        VARCHAR NOT NULL,   -- run | dry_run
    started_at  TIMESTAMP NOT NULL,
    finished_at TIMESTAMP
);
-- Every request the worker sent, as the simulated API logged it.
CREATE TABLE IF NOT EXISTS api_requests (
    run_id        BIGINT NOT NULL,
    requested_at  TIMESTAMP NOT NULL,
    target_system VARCHAR NOT NULL,
    method        VARCHAR NOT NULL,
    entity_id     VARCHAR NOT NULL,
    http_status   INTEGER NOT NULL
);
-- What each dry run would do (also written to build/dry_run_plan.csv).
CREATE TABLE IF NOT EXISTS dry_run_plan (
    run_id            BIGINT NOT NULL,
    intent_id         BIGINT NOT NULL,
    target_system     VARCHAR NOT NULL,
    entity_id         VARCHAR NOT NULL,
    planned_action    VARCHAR NOT NULL,
    fields            VARCHAR NOT NULL,
    changed_in_target VARCHAR NOT NULL
);
"""


class RateLimiter:
    """At most `limit` requests per system in any 60-second window.
    Before a request, if the window is full, wait until its oldest request
    leaves it."""

    def __init__(self, clock: SimulatedClock, limit: int = REQUESTS_PER_MINUTE):
        self.clock = clock
        self.limit = limit
        self.sent: dict[str, deque[datetime]] = defaultdict(deque)

    def wait(self, system: str) -> None:
        sent = self.sent[system]
        while sent and self.clock.now() - sent[0] >= WINDOW:
            sent.popleft()
        if len(sent) >= self.limit:
            self.clock.sleep((sent[0] + WINDOW - self.clock.now()).total_seconds())
            sent.popleft()
        sent.append(self.clock.now())


def retryable(status: int) -> bool:
    return status == 429 or status >= 500


def backoff_seconds(attempts: int) -> float:
    return BASE_BACKOFF_SECONDS * 2 ** (attempts - 1)


def wait_seconds(response: httpx.Response, attempts: int) -> float:
    """What Retry-After says in seconds. Without it, or if it comes as a date
    (also allowed by HTTP), the usual 10-20-40-80."""
    retry_after = response.headers.get("Retry-After", "")
    return float(retry_after) if retry_after.isdecimal() else backoff_seconds(attempts)


def request_sha256(response: httpx.Response) -> str:
    req = response.request
    return audit.sha256_hex(f"{req.method} {req.url}\n".encode() + req.content)


class Worker:
    def __init__(self, con, apis: dict[str, SimulatedApi], clock: SimulatedClock,
                 worker_id: str = "worker-1"):
        self.con = con
        self.apis = apis
        self.clock = clock
        self.worker_id = worker_id
        self.limiter = RateLimiter(clock)
        self.clients = {name: api.client() for name, api in apis.items()}
        create_diff_tables(con)   # norm_value(), shared with diff
        audit.create_audit(con)
        con.execute(WORKER_DDL)

    # -- requests ---------------------------------------------------------
    def _send(self, system: str, method: str, entity_id: str,
              body: dict | None = None) -> httpx.Response:
        self.limiter.wait(system)
        path = f"/{TARGETS[system].resource}/{entity_id}"
        return self.clients[system].request(method, path, json=body)

    def _same(self, field: str, a, b) -> bool:
        """Equal once normalised exactly as diff does: a format-only
        difference (case, spaces, phone separators) is not a change."""
        return self.con.execute(
            "SELECT norm_value(?, ?) IS NOT DISTINCT FROM norm_value(?, ?)",
            [field, a, field, b]).fetchone()[0]

    # -- steps 1 and 2: shared by the real run and the dry run --------------
    def inspect(self, intent: dict) -> tuple[str, httpx.Response, list[str]]:
        """Returns (action, GET response, fields moved since the export).
        action is put | skip_not_found | skip_conflict | skip_already_applied
        | get_retry (429/5xx, try later) | get_error (other answers)."""
        system = intent["target_system"]
        got = self._send(system, "GET", intent["entity_id"])
        if got.status_code == 404:
            return "skip_not_found", got, []
        if retryable(got.status_code):
            return "get_retry", got, []
        if got.status_code != 200:
            return "get_error", got, []
        live = from_record(TARGETS[system], got.json())
        changes = sorted(intent["changes"].items())
        # A PUT that was stored but whose answer got lost: already done.
        if all(self._same(f, live[f], c["after"]) for f, c in changes):
            return "skip_already_applied", got, []
        moved = [f for f, c in changes if not self._same(f, live[f], c["before"])]
        return ("skip_conflict" if moved else "put"), got, moved

    # -- one change ---------------------------------------------------------
    def process(self, intent: dict) -> None:
        system, entity_id = intent["target_system"], intent["entity_id"]
        action, got, moved = self.inspect(intent)
        if action == "skip_not_found":
            self._audit(intent, action, got, "not_found")
            return self._close(intent, "failed", intent["attempts"], "not_found")
        if action == "skip_conflict":
            self._audit(intent, action, got, "conflict")
            return self._close(intent, "conflict", intent["attempts"],
                               "changed_in_target:" + "|".join(moved))
        if action == "skip_already_applied":
            self._audit(intent, action, got, "done")
            return self._close(intent, "done", intent["attempts"], None)
        if action == "get_retry":
            return self._retry_later(intent, "get", got)
        if action == "get_error":
            self._audit(intent, "get", got, "failed")
            return self._close(intent, "failed", intent["attempts"],
                               f"get_http_{got.status_code}")

        after = {f: c["after"] for f, c in intent["changes"].items()}
        put = self._send(system, "PUT", entity_id, to_payload(TARGETS[system], after))
        attempts = intent["attempts"] + 1

        if retryable(put.status_code):
            return self._retry_later(intent, "put", put)

        if put.is_success:
            # Read back: a 200 does not prove the value was stored.
            check = self._send(system, "GET", entity_id)
            if retryable(check.status_code):
                # Stored or not, we cannot tell yet: try again later. The
                # next inspect() finds `after` live and closes it as done.
                self._audit(intent, "put", put, "unverified")
                return self._retry_later({**intent, "attempts": attempts},
                                         "get", check)
            stored = check.status_code == 200 and all(
                from_record(TARGETS[system], check.json())[f] == v
                for f, v in after.items())
            outcome = "done" if stored else "verification_failed"
            self._audit(intent, "put", put, outcome)
            return self._close(intent, outcome, attempts,
                               None if stored else "read_back_mismatch")

        # Any other 4xx: retrying would give the same answer.
        self._audit(intent, "put", put, "failed")
        return self._close(intent, "failed", attempts, f"http_{put.status_code}")

    def _retry_later(self, intent, action: str, response: httpx.Response) -> None:
        """429/5xx on a GET or a PUT: both count in the same `attempts`.
        Wait what Retry-After says, else 10-20-40-80 s; give up on the 5th."""
        attempts = intent["attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            self._audit(intent, action, response, "retries_exhausted")
            return self._close(intent, "failed", attempts, "retries_exhausted")
        wait = wait_seconds(response, attempts)
        self._audit(intent, action, response, "retry_scheduled")
        prefix = "get_http_" if action == "get" else "http_"
        return self._close(intent, "pending", attempts,
                           f"{prefix}{response.status_code}", wait=wait)

    def _audit(self, intent, action, response, outcome) -> None:
        audit.append(
            self.con, at=self.clock.now(), intent_id=intent["intent_id"],
            target_system=intent["target_system"], entity_id=intent["entity_id"],
            action=action, http_status=response.status_code, outcome=outcome,
            request_sha256=request_sha256(response),
            response_sha256=audit.sha256_hex(response.content))

    def _close(self, intent, status, attempts, error, wait: float = 0) -> None:
        now = self.clock.now()
        self.con.execute(
            """
            UPDATE outbox
            SET status = ?, attempts = ?, last_error = ?, next_attempt_at = ?,
                claim_expires_at = NULL, updated_at = ?
            WHERE intent_id = ?
            """,
            [status, attempts, error, utc_naive(now + timedelta(seconds=wait)),
             utc_naive(now), intent["intent_id"]])

    # -- whole runs ---------------------------------------------------------
    def run(self) -> None:
        """Claim batches until nothing is left; when everything left is
        waiting, move the clock to the next due time."""
        while True:
            batch = claim_batch(self.con, self.worker_id, self.clock.now())
            for intent in batch:
                self.process(intent)
            if batch:
                continue
            due = self.con.execute(
                """
                SELECT min(CASE WHEN status = 'pending' THEN next_attempt_at
                                ELSE claim_expires_at END)
                FROM outbox WHERE status IN ('pending', 'processing')
                """).fetchone()[0]
            if due is None:
                return
            wait = (due - utc_naive(self.clock.now())).total_seconds()
            self.clock.sleep(max(wait, 0))

    def dry_run(self) -> list[dict]:
        """Steps 1 and 2 for every open change. No PUT, no queue change."""
        cur = self.con.execute(
            "SELECT * FROM outbox WHERE status IN ('pending', 'processing') "
            "ORDER BY created_at, intent_id")
        columns = [d[0] for d in cur.description]
        plan = []
        for row in cur.fetchall():
            intent = dict(zip(columns, row))
            intent["changes"] = json.loads(intent["changes"])
            action, _, moved = self.inspect(intent)
            plan.append({"intent_id": intent["intent_id"],
                         "target_system": intent["target_system"],
                         "entity_id": intent["entity_id"],
                         "planned_action": action,
                         "fields": "|".join(sorted(intent["changes"])),
                         "changed_in_target": "|".join(moved)})
        return plan


def insert_many(con, sql: str, rows: list[list]) -> None:
    """executemany, but DuckDB refuses an empty list: a run with nothing
    to send (the second run) has no requests to log."""
    if rows:
        con.executemany(sql, rows)


def load_apis(data_dir: Path, state_dir: Path,
              clock: SimulatedClock) -> dict[str, SimulatedApi]:
    """Start from the state saved by the last real run, if there is one."""
    apis = {}
    for name, spec in TARGETS.items():
        api = SimulatedApi.from_data(spec, data_dir, clock)
        api.state = load_state(name, data_dir, state_dir)
        apis[name] = api
    return apis


def load_state(name: str, data_dir: Path, state_dir: Path) -> dict:
    """Live state of one API: the last saved one, else the initial one."""
    saved = Path(state_dir) / f"{name}_live.json"
    if not saved.exists():
        saved = Path(data_dir) / "targets" / f"{name}_live.json"
    return json.loads(saved.read_text("utf-8"))


def start_clock(con) -> SimulatedClock:
    """Each run starts where the last one finished, so time never goes back."""
    con.execute(WORKER_DDL)
    last = con.execute("SELECT max(finished_at) FROM worker_runs").fetchone()[0]
    start = DEFAULT_START
    if last is not None:
        start = max(start, last.replace(tzinfo=DEFAULT_START.tzinfo))
    return SimulatedClock(start)


def execute(con, apis: dict[str, SimulatedApi], clock: SimulatedClock, *,
            dry_run: bool = False, plan_path: Path | None = None) -> int:
    """One `writeback run`. Logs the run and its requests; returns run_id."""
    worker = Worker(con, apis, clock)
    # Requests from a previous run in the last minute still count.
    for system, at in con.execute(
            "SELECT target_system, requested_at FROM api_requests "
            "WHERE requested_at > ? ORDER BY requested_at",
            [utc_naive(clock.now() - WINDOW)]).fetchall():
        worker.limiter.sent[system].append(at.replace(tzinfo=DEFAULT_START.tzinfo))
    logged = {name: len(api.requests) for name, api in apis.items()}
    run_id = con.execute(
        "INSERT INTO worker_runs (mode, started_at) VALUES (?, ?) RETURNING run_id",
        ["dry_run" if dry_run else "run", utc_naive(clock.now())]).fetchone()[0]

    if dry_run:
        plan = worker.dry_run()
        insert_many(
            con, f"INSERT INTO dry_run_plan VALUES (?, {', '.join('?' * len(PLAN_COLUMNS))})",
            [[run_id, *(row[c] for c in PLAN_COLUMNS)] for row in plan])
        if plan_path is not None:
            write_plan(plan_path, plan)
    else:
        worker.run()

    for name, api in apis.items():
        insert_many(con, "INSERT INTO api_requests VALUES (?, ?, ?, ?, ?, ?)",
                    [[run_id, utc_naive(r.at), name, r.method, r.entity_id,
                      r.status] for r in api.requests[logged[name]:]])
    con.execute("UPDATE worker_runs SET finished_at = ? WHERE run_id = ?",
                [utc_naive(clock.now()), run_id])
    return run_id


PLAN_COLUMNS = ["intent_id", "target_system", "entity_id", "planned_action",
                "fields", "changed_in_target"]


def write_plan(path: Path, plan: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=PLAN_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(plan)


MAX_PER_MINUTE_SQL = """
-- Most requests to one system inside any 60-second window [t, t + 60s).
SELECT target_system, max(n) FROM (
    SELECT target_system, count(*) OVER (
        PARTITION BY target_system ORDER BY requested_at
        RANGE BETWEEN CURRENT ROW AND INTERVAL 59999999 MICROSECONDS FOLLOWING) AS n
    FROM api_requests
) GROUP BY target_system ORDER BY target_system
"""


def max_requests_per_minute(con) -> dict[str, int]:
    return dict(con.execute(MAX_PER_MINUTE_SQL).fetchall())

