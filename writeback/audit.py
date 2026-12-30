"""Append-only audit log, chained by hashes.

Each row stores the hash of the previous one, so changing or
reordering a row, or removing one from the middle, breaks the chain from
there on (removing the last rows does not: see docs/decisions.md). Bodies are never
stored, only their sha256: the log does not copy personal data.
"""

import hashlib
from datetime import datetime

from writeback.outbox import canonical_json, utc_naive

GENESIS = "0" * 64

AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS audit_log (
    audit_seq       BIGINT PRIMARY KEY,
    "at"            TIMESTAMP NOT NULL,  -- quoted: reserved word
    intent_id       BIGINT NOT NULL,
    target_system   VARCHAR NOT NULL,
    entity_id       VARCHAR NOT NULL,
    action          VARCHAR NOT NULL CHECK (action IN
        ('put', 'get', 'skip_not_found', 'skip_conflict',
         'skip_already_applied')),
    http_status     INTEGER,
    outcome         VARCHAR NOT NULL,
    request_sha256  VARCHAR NOT NULL,
    response_sha256 VARCHAR NOT NULL,
    prev_hash       VARCHAR NOT NULL,
    row_hash        VARCHAR NOT NULL
);
"""

# Every column except the two hashes goes into row_hash.
HASHED_COLUMNS = ["audit_seq", "at", "intent_id", "target_system", "entity_id",
                  "action", "http_status", "outcome", "request_sha256",
                  "response_sha256"]


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def create_audit(con) -> None:
    con.execute(AUDIT_DDL)


def row_hash(prev_hash: str, row: dict) -> str:
    body = {c: row[c] for c in HASHED_COLUMNS}
    body["at"] = body["at"].isoformat()
    return sha256_hex(f"{prev_hash}|{canonical_json(body)}")


def append(con, *, at: datetime, intent_id: int, target_system: str,
           entity_id: str, action: str, http_status: int | None, outcome: str,
           request_sha256: str, response_sha256: str) -> None:
    last = con.execute("SELECT audit_seq, row_hash FROM audit_log "
                       "ORDER BY audit_seq DESC LIMIT 1").fetchone()
    seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
    row = {"audit_seq": seq, "at": utc_naive(at), "intent_id": intent_id,
           "target_system": target_system, "entity_id": entity_id,
           "action": action, "http_status": http_status, "outcome": outcome,
           "request_sha256": request_sha256, "response_sha256": response_sha256}
    row["prev_hash"] = prev
    row["row_hash"] = row_hash(prev, row)
    columns = [f'"{c}"' for c in row]
    con.execute(f"INSERT INTO audit_log ({', '.join(columns)}) "
                f"VALUES ({', '.join('?' * len(columns))})", list(row.values()))


def first_broken(rows: list[dict]) -> int | None:
    """Walk the chain in order. Returns the audit_seq of the first row that
    does not fit (altered, missing before it, or out of place), else None."""
    prev = GENESIS
    for expected_seq, row in enumerate(rows, start=1):
        if (row["audit_seq"] != expected_seq or row["prev_hash"] != prev
                or row["row_hash"] != row_hash(prev, row)):
            return row["audit_seq"]
        prev = row["row_hash"]
    return None


def read_chain(con) -> list[dict]:
    cur = con.execute("SELECT * FROM audit_log ORDER BY audit_seq")
    columns = [d[0] for d in cur.description]
    return [dict(zip(columns, r)) for r in cur.fetchall()]
