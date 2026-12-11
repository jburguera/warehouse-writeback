"""The outbox: one row per change to send, stored in DuckDB.

Writing the change down first, and sending it later, means nothing is lost
if the worker stops halfway, and the same change is never queued twice.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone

import duckdb

BATCH_SIZE = 50
CLAIM_TTL = timedelta(minutes=5)

OUTBOX_DDL = """
CREATE SEQUENCE IF NOT EXISTS intent_seq;
CREATE TABLE IF NOT EXISTS outbox (
    intent_id        BIGINT PRIMARY KEY DEFAULT nextval('intent_seq'),
    idempotency_key  VARCHAR NOT NULL UNIQUE,
    target_system    VARCHAR NOT NULL,
    entity_id        VARCHAR NOT NULL,
    person_id        VARCHAR NOT NULL,
    changes          JSON NOT NULL,
    status           VARCHAR NOT NULL DEFAULT 'pending' CHECK (status IN
        ('pending', 'processing', 'done', 'failed',
         'verification_failed', 'conflict')),
    attempts         INTEGER NOT NULL DEFAULT 0,
    next_attempt_at  TIMESTAMP NOT NULL,
    claimed_by       VARCHAR,
    claim_expires_at TIMESTAMP,
    last_error       VARCHAR,
    created_at       TIMESTAMP NOT NULL,
    updated_at       TIMESTAMP NOT NULL
);
"""


def utc_naive(moment: datetime) -> datetime:
    """DuckDB TIMESTAMP has no time zone: we always store UTC."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def create_outbox(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(OUTBOX_DDL)


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def idempotency_key(target_system: str, entity_id: str,
                    after: dict[str, str]) -> str:
    # 'before' is left out on purpose: the same proposed change must get the
    # same key even if the target moved in between.
    text = f"{target_system}|{entity_id}|{canonical_json(after)}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def enqueue(con, target_system: str, entity_id: str, person_id: str,
            changes: dict[str, dict[str, str]], now: datetime) -> int | None:
    """Queue one change. Returns its intent_id, or None if its key already
    exists in any status (then nothing is written)."""
    after = {field: c["after"] for field, c in changes.items()}
    ts = utc_naive(now)
    row = con.execute(
        """
        INSERT INTO outbox (idempotency_key, target_system, entity_id,
                            person_id, changes, next_attempt_at,
                            created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT DO NOTHING
        RETURNING intent_id
        """,
        [idempotency_key(target_system, entity_id, after), target_system,
         entity_id, person_id, canonical_json(changes), ts, ts, ts],
    ).fetchone()
    return row[0] if row else None


def claim_batch(con, worker: str, now: datetime,
                limit: int = BATCH_SIZE) -> list[dict]:
    """Move up to `limit` due changes to 'processing' in a single statement.

    Due means pending with next_attempt_at reached, or processing with an
    expired claim (its worker died): that is how nothing gets stuck.
    """
    ts = utc_naive(now)
    cur = con.execute(
        """
        UPDATE outbox
        SET status = 'processing', claimed_by = ?,
            claim_expires_at = ?, updated_at = ?
        WHERE intent_id IN (
            SELECT intent_id FROM outbox
            WHERE (status = 'pending' AND next_attempt_at <= ?)
               OR (status = 'processing' AND claim_expires_at <= ?)
            ORDER BY created_at, intent_id
            LIMIT ?
        )
        RETURNING *
        """,
        [worker, ts + CLAIM_TTL, ts, ts, ts, limit],
    )
    columns = [d[0] for d in cur.description]
    rows = [dict(zip(columns, r)) for r in cur.fetchall()]
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return sorted(rows, key=lambda r: (r["created_at"], r["intent_id"]))
