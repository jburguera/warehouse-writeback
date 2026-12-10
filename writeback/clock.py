"""Simulated clock: waits move time forward instantly instead of sleeping."""

from datetime import datetime, timedelta, timezone

DEFAULT_START = datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)


class SimulatedClock:
    def __init__(self, start: datetime = DEFAULT_START):
        self._now = start

    def now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("cannot sleep a negative amount of time")
        self._now += timedelta(seconds=seconds)
