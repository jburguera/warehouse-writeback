from datetime import timedelta

import duckdb
import pytest

from writeback.clock import SimulatedClock
from writeback.outbox import claim_batch, create_outbox, enqueue, utc_naive


@pytest.fixture
def queue():
    """A fresh outbox with 120 changes, created one second apart."""
    clock = SimulatedClock()
    with duckdb.connect() as con:
        create_outbox(con)
        for i in range(120):
            enqueue(con, "erp", f"CT-{i:05d}", f"P-{i:04d}",
                    {"email": {"before": "a@old.example",
                               "after": f"p{i}@new.example"}}, clock.now())
            clock.sleep(1)
        yield con, clock


def test_enqueue_is_idempotent(queue):
    con, clock = queue
    again = enqueue(con, "erp", "CT-00000", "P-0000",
                    {"email": {"before": "a@old.example",
                               "after": "p0@new.example"}}, clock.now())
    assert again is None
    assert con.execute("SELECT count(*) FROM outbox").fetchone()[0] == 120


def test_claim_takes_50_oldest_first(queue):
    con, clock = queue
    first = claim_batch(con, "w1", clock.now())
    second = claim_batch(con, "w2", clock.now())
    third = claim_batch(con, "w3", clock.now())
    assert [len(first), len(second), len(third)] == [50, 50, 20]
    assert [r["entity_id"] for r in first] == [f"CT-{i:05d}" for i in range(50)]
    assert {r["status"] for r in first} == {"processing"}
    assert {r["claimed_by"] for r in second} == {"w2"}
    assert first[0]["claim_expires_at"] == utc_naive(clock.now() + timedelta(minutes=5))
    assert claim_batch(con, "w4", clock.now()) == []


def test_not_due_yet_is_not_claimed(queue):
    con, clock = queue
    con.execute("UPDATE outbox SET next_attempt_at = ? WHERE entity_id = 'CT-00000'",
                [utc_naive(clock.now() + timedelta(seconds=30))])
    ids = [r["entity_id"] for r in claim_batch(con, "w1", clock.now())]
    assert "CT-00000" not in ids
    clock.sleep(30)
    later = [r["entity_id"] for r in claim_batch(con, "w1", clock.now(), limit=200)]
    assert "CT-00000" in later


def test_expired_claim_is_recovered(queue):
    """A worker claims a batch and dies: after 5 minutes another one can take it."""
    con, clock = queue
    claimed = claim_batch(con, "dead", clock.now(), limit=200)
    assert len(claimed) == 120

    clock.sleep(4 * 60 + 59)
    assert claim_batch(con, "w2", clock.now(), limit=200) == []

    clock.sleep(1)
    recovered = claim_batch(con, "w2", clock.now(), limit=200)
    assert len(recovered) == 120
    assert {r["claimed_by"] for r in recovered} == {"w2"}


def test_finished_changes_are_never_claimed(queue):
    con, clock = queue
    con.execute("UPDATE outbox SET status = 'done'")
    clock.sleep(3600)
    assert claim_batch(con, "w1", clock.now(), limit=200) == []
