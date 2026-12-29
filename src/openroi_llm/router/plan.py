"""The attempt plan of one call (spec 006, ADR-032).

For a call of client model ``M``, the groups are ``M``, then the fallbacks of
``M`` in order; the fallbacks of a fallback are not followed. Each group gets
``1 + num_retries`` attempts over its deployments in ``simple-shuffle``'s order,
wrapping around when it has fewer deployments than attempts.

The call function drives it: ``next`` gives the next attempt, or ``None`` when
there is none; then ``skip`` says that its deployment is paused, which is not an
attempt and uses none of the group's, or ``ended`` says how the request ended.
A skipped deployment stays skipped for the rest of the call, and so does one
whose ``retry-after`` was over 2 s. A group whose every deployment is left out
is done.

The plan never waits by itself: an attempt carries the seconds to wait before
it. None before another deployment; before the deployment just tried, its
``retry-after`` when it is at most 2 s, else 0.5 s.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from openroi_llm.router.classify import Verdict
from openroi_llm.router.shuffle import RandomSource, Ranked, simple_shuffle

__all__ = [
    "MAX_ATTEMPTS",
    "MAX_NUM_RETRIES",
    "MAX_RETRY_AFTER_SECONDS",
    "RETRY_WAIT_SECONDS",
    "Attempt",
    "AttemptPlan",
    "plan_size",
]

MAX_ATTEMPTS: Final = 8
"""At most this many requests per call: the configuration is refused beyond it."""
MAX_NUM_RETRIES: Final = 3
RETRY_WAIT_SECONDS: Final = 0.5
"""The wait before the deployment just tried, when it gave no usable ``retry-after``."""
MAX_RETRY_AFTER_SECONDS: Final = 2.0
"""The longest ``retry-after`` waited for; a longer one leaves the deployment out."""


def plan_size(num_retries: int, fallbacks: int) -> int:
    """The most attempts a group's plan may make.

    ``(1 + num_retries)`` times ``(1 + fallbacks)``, its number of fallback groups.
    """
    return (1 + num_retries) * (1 + fallbacks)


@dataclass(frozen=True, slots=True)
class Attempt[D: Ranked]:
    """The next request of a call."""

    deployment: D
    group: str
    """The client model of the deployment's group: the call's, or one of its fallbacks."""
    wait_seconds: float
    """How long to wait before sending it."""


@dataclass(slots=True)
class _Tried:
    deployment: str
    retry_after: float | None


class AttemptPlan[D: Ranked]:
    """The attempts of one call, in order. One plan per call; it is not shared."""

    def __init__(
        self,
        groups: Mapping[str, Sequence[D]],
        model: str,
        *,
        source: RandomSource,
        num_retries: int = 0,
        fallbacks: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        if model not in groups:
            raise ValueError("the call's model is not a configured group")
        if type(num_retries) is not int or not 0 <= num_retries <= MAX_NUM_RETRIES:
            raise ValueError(f"num_retries must be a whole number from 0 to {MAX_NUM_RETRIES}")
        then = tuple((fallbacks or {}).get(model, ()))
        if model in then or len(set(then)) != len(then):
            raise ValueError("a group's fallbacks list neither itself nor a group twice")
        if any(name not in groups for name in then):
            raise ValueError("a fallback is not a configured group")
        if plan_size(num_retries, len(then)) > MAX_ATTEMPTS:
            raise ValueError(f"the plan would make more than {MAX_ATTEMPTS} attempts")
        self._groups = groups
        self._names = (model, *then)
        self._source = source
        self._per_group = 1 + num_retries
        self._index = 0
        self._order: list[D] | None = None
        self._cursor = 0
        self._left = 0
        self._left_out: set[str] = set()
        self._skipped: list[str] = []
        self._pending: Attempt[D] | None = None
        self._last: _Tried | None = None
        self._attempts = 0
        self._done = False

    @property
    def attempts(self) -> int:
        """The requests the call has made so far."""
        return self._attempts

    @property
    def skipped(self) -> tuple[str, ...]:
        """The ids of the deployments skipped because of a pause, in the plan's order."""
        return tuple(self._skipped)

    def next(self) -> Attempt[D] | None:
        """The next attempt, or ``None`` when the call has none left."""
        if self._pending is not None:
            raise RuntimeError("the last attempt was neither skipped nor ended")
        while not self._done and self._index < len(self._names):
            if self._order is None:
                name = self._names[self._index]
                self._order = simple_shuffle(self._groups[name], self._source)
                self._cursor = 0
                self._left = self._per_group
            chosen = self._choose(self._order) if self._left > 0 else None
            if chosen is not None:
                self._pending = Attempt(chosen, self._names[self._index], self._wait(chosen))
                return self._pending
            self._index += 1
            self._order = None
        self._done = True
        return None

    def skip(self) -> None:
        """The last attempt's deployment is paused: no request was sent."""
        pending = self._take()
        self._left_out.add(pending.deployment.id)
        self._skipped.append(pending.deployment.id)

    def ended(self, verdict: Verdict, retry_after: float | None = None) -> None:
        """The last attempt's request ended with ``verdict``, and the provider's ``retry-after``."""
        pending = self._take()
        self._attempts += 1
        self._left -= 1
        self._last = _Tried(pending.deployment.id, retry_after)
        if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
            self._left_out.add(pending.deployment.id)
        if not verdict.retried:
            self._done = True

    def _take(self) -> Attempt[D]:
        pending = self._pending
        if pending is None:
            raise RuntimeError("there is no attempt to end or skip")
        self._pending = None
        return pending

    def _choose(self, order: list[D]) -> D | None:
        for step in range(len(order)):
            position = (self._cursor + step) % len(order)
            if order[position].id not in self._left_out:
                self._cursor = position + 1
                return order[position]
        return None

    def _wait(self, deployment: D) -> float:
        last = self._last
        if last is None or last.deployment != deployment.id:
            return 0.0
        if last.retry_after is not None and 0 <= last.retry_after <= MAX_RETRY_AFTER_SECONDS:
            return last.retry_after
        return RETRY_WAIT_SECONDS
