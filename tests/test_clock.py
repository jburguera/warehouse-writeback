import time
from datetime import timedelta

import pytest

from writeback.clock import DEFAULT_START, SimulatedClock


def test_sleep_moves_time_without_waiting():
    clock = SimulatedClock()
    started = time.monotonic()
    clock.sleep(3600)
    clock.sleep(0.5)
    assert clock.now() == DEFAULT_START + timedelta(seconds=3600.5)
    assert time.monotonic() - started < 0.1


def test_negative_sleep_is_rejected():
    with pytest.raises(ValueError):
        SimulatedClock().sleep(-1)
