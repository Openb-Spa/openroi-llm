"""Sample steps for the tests of the call: each method does what a test gives it."""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence

from openroi_llm.core.steps import (
    Answer,
    CallView,
    DeploymentView,
    Pass,
    ReadyChains,
    ready_step,
)
from openroi_llm.usage.counters import Counters

Behaviour = Callable[..., Awaitable[object]]


async def passes(*_: object) -> object:
    return Pass()


class Sample:
    """A step for any point. Each method does what the test gives it, and passes otherwise."""

    def __init__(self, mode: str = "closed", budget: float = 1.0, **behaviours: Behaviour) -> None:
        self.failure_mode = mode
        self.budget_seconds = budget
        self.behaviours = dict(behaviours)
        self.seen: list[tuple[object, ...]] = []

    async def _do(self, method: str, *arguments: object) -> object:
        self.seen.append((method, *arguments))
        return await self.behaviours.get(method, passes)(*arguments)

    async def before_call(self, call: CallView, body: dict[str, object]) -> object:
        return await self._do("before_call", call, body)

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> object:
        return await self._do("deployment_chosen", call, deployment)

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> object:
        return await self._do("after_call", call, body, usage)

    async def stream(self, call: CallView, event: dict[str, object]) -> object:
        return await self._do("stream", call, event)

    async def stream_end(self, call: CallView) -> object:
        return await self._do("stream_end", call)

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> object:
        self.seen.append(("call_end", call, event))
        behaviour = self.behaviours.get("call_end")
        return None if behaviour is None else await behaviour(call, event)


class TenantCache:
    """An exact cache of plain answers, keyed by the tenant and the body (spec 005).

    ``before_call`` answers a body this tenant has asked before; ``after_call``
    keeps the provider's answer. The tenant is part of the key: one tenant's
    answer is never another's (Constitution §1.12).
    """

    failure_mode = "closed"
    budget_seconds = 1.0

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], dict[str, object]] = {}

    @staticmethod
    def _key(call: CallView, body: dict[str, object]) -> tuple[str, str]:
        return call.tenant.tenant, json.dumps(body, sort_keys=True)

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass | Answer:
        key = self._key(call, body)
        found = self.answers.get(key)
        if found is None:
            call.scope["cache_key"] = key
            return Pass()
        return Answer(found)

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass:
        key = call.scope.get("cache_key")
        if isinstance(key, tuple):
            self.answers[key] = body
        return Pass()


def doing(method: str, behaviour: Behaviour, mode: str = "closed", budget: float = 1.0) -> Sample:
    step = Sample(mode, budget)
    step.behaviours[method] = behaviour
    return step


def chains(**by_point: Sequence[object]) -> ReadyChains:
    ready = {
        point: tuple(
            ready_step(step, point, position, f"steps.{point}[{position}]")  # type: ignore[arg-type]
            for position, step in enumerate(steps)
        )
        for point, steps in by_point.items()
    }
    return ReadyChains(**ready)


def at(point: str, *steps: Sample) -> ReadyChains:
    return chains(**{point: list(steps)})


def passing_everywhere() -> ReadyChains:
    """A step that passes, at every point of a call."""
    return chains(
        before_call=[Sample()],
        deployment_chosen=[Sample()],
        after_call=[Sample()],
        stream=[Sample()],
        call_end=[Sample("open")],
    )
