import random

import pytest


class FakeClock:
    """A clock that only moves when something sleeps.

    Lets the backoff and throttle tests assert on exact sleep durations and run
    in microseconds instead of actually waiting out a 60-second cap.
    """

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def rng() -> random.Random:
    # Seeded so jitter is reproducible; tests assert on bounds, not exact values.
    return random.Random(1606)
