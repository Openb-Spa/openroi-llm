"""Shared pieces of the router's tests: a deployment shape and fixed sources."""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Dep:
    """A deployment as the router reads it."""

    id: str
    weight: int = 1
    order: int = 1


class FixedSource:
    """Gives the numbers it was given, in order, then repeats the last one."""

    def __init__(self, values: Iterable[float]) -> None:
        self._values = list(values)
        self.draws = 0

    def random(self) -> float:
        value = self._values[min(self.draws, len(self._values) - 1)]
        self.draws += 1
        return value


class FakeClock:
    """Monotonic seconds that move only when a test moves them."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
