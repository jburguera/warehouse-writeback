# warehouse-writeback

*[Versión en español](README.md)*

> **Notice:** demo project. All data is synthetic, generated from a fixed seed by this repository, and both target systems are simulations running inside the process itself. No person, company or API is real, and no request ever reaches the network.

**What it does:** takes the corrections in each customer's clean record, held in the data warehouse, to the systems people use every day (billing and online shop), without overwriting anybody's work and leaving a trace of everything. This is called *reverse ETL*.

**Built with:** Python, DuckDB, SQL, httpx, pytest and GitHub Actions.

**What it shows:** outbox with no duplicates, retries with growing waits, rate limiting, conflict detection, dry run and a hash-chained audit log.

## The problem

The warehouse already holds a clean record for every person: the right email, a well-formed phone number, the full surname. The day-to-day systems still have the old values. Simply copying the record over them is risky:

- the target API sometimes fails, limits the request rate, or says it stored something it did not;
- the warehouse works from yesterday's export, and someone may have edited the record by hand since then;
- if the process stops halfway, it must neither lose changes nor send them twice;
- and afterwards you must be able to prove what was written, when, and what the answer was.

## The journey of one change

```mermaid
flowchart TD
    A[Golden record] --> C{Compare with<br/>yesterday's export}
    B[Yesterday's export] --> C
    C -->|no differences| Z[Nothing to do]
    C -->|protected field differs| P[Report only]
    C -->|differences| Q[(Outbox<br/>one row per record)]
    Q --> G[GET: read the live record]
    G -->|404| F1[failed: not_found]
    G -->|429 / 5xx| R[Retry later]
    G -->|already has the new value| D[done without writing]
    G -->|someone changed it| K[conflict: not overwritten]
    G -->|as in the export| W[PUT: only the changed fields]
    W -->|429 / 5xx| R
    R -->|fifth failure| F2[failed: retries_exhausted]
    R -->|wait is over| G
    W -->|other 4xx| F3[failed: http_code]
    W -->|2xx| V[GET: read it back]
    V -->|matches| D2[done]
    V -->|does not match| VF[verification_failed:<br/>a person reviews it]
```

Every attempt goes to an audit log chained by sha256 hashes: if someone edits a row, `writeback verify-audit` says which one.

More detail, in Spanish, in [docs/como_funciona.md](docs/como_funciona.md) (one page, no jargon) and [docs/decisions.md](docs/decisions.md) (the reason behind each rule).

## How to run it

You need Python 3.11 or later, `make` and `git`. No account or network connection is needed.

```bash
make setup    # virtual environment with the pinned versions
make all      # data, tests, full demo and docs/results.md
```

`make demo` tells the whole story on a fresh database:

| Step | Command | What happens |
|---|---|---|
| 1 | `writeback diff` | Compares the golden record with yesterday's export and queues the changes |
| 2 | `writeback run --dry-run` | Dry run: reads and checks, writes nothing. Leaves `build/dry_run_plan.csv` |
| 3 | `writeback run` | Empties the outbox against both simulated APIs |
| 4 | `writeback export-live` | Exports today's live state in the format of yesterday's export |
| 5 | `writeback diff --exports build/exports` | Second diff: only the cases that need a person are left |
| 6 | `writeback run` | Second run: nothing new to send |
| 7 | `writeback verify-audit` | Walks the audit chain |
| 8 | `writeback report` | Every figure |

Other commands: `make data` (rebuilds `data/`), `make test` (pytest), `make clean` (removes `build/`).

## Results

Of the 260 changes to make, 230 are written and verified. The other 30 are set aside, each with its reason, and a second run writes nothing.

Taken from [docs/results.md](docs/results.md), written by a script from the database after the demo. Billing is the `erp` system and the shop is `webshop`. The last column compares with the figures expected by design.

<!-- results:start -->
| Figure | Billing | Webshop | Total | As expected |
|---|---|---|---|---|
| `target_records` | 440 | 440 | 880 | ✓ |
| `intents_created` | 130 | 130 | 260 | ✓ |
| `protected_differences` | 10 | 0 | 10 | ✓ |
| `dry_run_planned` | 130 | 130 | 260 | ✓ |
| `dry_run_puts` | 0 | 0 | 0 | ✓ |
| `status_done` | 115 | 115 | 230 | ✓ |
| `status_failed_not_found` | 5 | 5 | 10 | ✓ |
| `status_failed_retries_exhausted` | 3 | 3 | 6 | ✓ |
| `status_verification_failed` | 2 | 2 | 4 | ✓ |
| `status_conflict` | 5 | 5 | 10 | ✓ |
| `fields_written` | 145 | 145 | 290 | ✓ |
| `put_attempts` | 147 | 147 | 294 | ✓ |
| `audit_rows` | 157 | 157 | 314 | ✓ |
| `second_diff_open_differences` | 10 | 10 | 20 | ✓ |
| `second_diff_missing_in_target` | 5 | 5 | 10 | ✓ |
| `second_diff_new_intents` | 0 | 0 | 0 | ✓ |
| `second_run_puts` | 0 | 0 | 0 | ✓ |
| `max_requests_per_minute` | 60 | 60 | — | ✓ |
<!-- results:end -->

How to read the table:

- `intents_created` is the number of changes to make; `status_done`, those written and verified.
- The rest are not written, or not taken as good, each with its reason:
  - `status_conflict`: someone changed the value by hand and it is not overwritten.
  - `status_failed_not_found`: the record was deleted in the target.
  - `status_failed_retries_exhausted`: the error did not go away in 5 attempts.
  - `status_verification_failed`: the API said it stored the value and did not.
- `protected_differences`: the tax ID differs but is never written.
- `dry_run_puts` and `second_run_puts` at zero: the dry run writes nothing, and neither does the second run, because no new change is left to send.

## The three projects

They form a series about the same made-up company, Ciclos Ejemplo. Each one brings its own synthetic data and runs on its own, without the others.

| | Project | What it does |
|---|---|---|
| 1 | [customer-identity-resolution](https://github.com/jburguera/customer-identity-resolution) | Joins duplicate accounts and builds one record per person |
| 2 | **warehouse-writeback** (this project) | Sends the corrected data back to the source systems |
| 3 | [customer-360-page](https://github.com/jburguera/customer-360-page) | Shows each customer's record, if the night's data can be trusted |

## Limits

- **The audit log has no external anchor.** It detects a row that was changed, removed from the middle or moved, but **not the removal of the last row** (or the last few): what is left is still a valid chain. Nor does it detect someone with database access rewriting the whole chain and recomputing the hashes. That would need the latest hash to be kept outside the database, in another system.
- **One worker.** Batch claiming with expiry is designed for several workers, but DuckDB allows a single writing process and real concurrency has not been tested.
- **What needs a person stays there.** `conflict` and `verification_failed` are left for someone to review. There is no tool to resolve them.
- **A closed change does not go back to the outbox by itself,** not even one that failed because the API was down. The next diff shows the difference but does not send it again.
- **The APIs are simple simulations:** no authentication, no timeouts, and faults scripted per record.
- **The 60 requests per minute limit** applies within one process, on the simulated clock.

## Layout

```
writeback/   package: diff, outbox, worker, audit, export, report and CLI
generator/   synthetic data and scenarios
sql/         diff and report queries
data/        golden record, exports and initial target state
tests/       pytest and expected figures
scripts/     writes docs/results.md
docs/        decisions, how it works, and results
```
