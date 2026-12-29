"""``simple-shuffle`` (spec 006, ADR-032): the order a group's deployments are tried in.

The deployments are put in tiers by ``order``, lowest first. Within a tier they
are drawn one by one, each with a chance proportional to its ``weight``, without
putting back. No other call is read: the order depends on the configuration and
on the random source alone.
"""

from bisect import bisect_right
from collections.abc import Sequence
from itertools import accumulate, groupby
from typing import Protocol

__all__ = ["RandomSource", "Ranked", "simple_shuffle"]


class RandomSource(Protocol):
    """Where the draws come from: ``random.SystemRandom`` at run time, a seeded one in tests."""

    def random(self) -> float:
        """A number from 0 up to, not including, 1."""
        ...


class Ranked(Protocol):
    """What the strategy reads of a deployment."""

    @property
    def id(self) -> str: ...

    @property
    def weight(self) -> int: ...

    @property
    def order(self) -> int: ...


def simple_shuffle[D: Ranked](deployments: Sequence[D], source: RandomSource) -> list[D]:
    """``deployments`` in the order they are tried: tier by tier, weighted within each."""
    for deployment in deployments:
        if type(deployment.weight) is not int or deployment.weight < 1:
            raise ValueError("a deployment's weight must be a whole number of 1 or more")
        if type(deployment.order) is not int or deployment.order < 1:
            raise ValueError("a deployment's order must be a whole number of 1 or more")
    ordered: list[D] = []
    tiers = sorted(deployments, key=lambda deployment: deployment.order)
    for _, tier in groupby(tiers, key=lambda deployment: deployment.order):
        ordered.extend(_weighted(list(tier), source))
    return ordered


def _weighted[D: Ranked](tier: list[D], source: RandomSource) -> list[D]:
    left = list(tier)
    drawn: list[D] = []
    while len(left) > 1:
        reached = list(accumulate(deployment.weight for deployment in left))
        point = source.random() * reached[-1]
        # ``min`` keeps a draw that rounds up to the total on the last deployment.
        drawn.append(left.pop(min(bisect_right(reached, point), len(left) - 1)))
    drawn.extend(left)
    return drawn
