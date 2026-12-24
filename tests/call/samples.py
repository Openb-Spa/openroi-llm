"""Sample steps for the tests of the call: each method does what a test gives it."""

from collections.abc import Awaitable, Callable, Mapping

from openroi_llm.core.steps import CallView, DeploymentView, Pass, ReadyChains, ready_step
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


def doing(method: str, behaviour: Behaviour, mode: str = "closed", budget: float = 1.0) -> Sample:
    step = Sample(mode, budget)
    step.behaviours[method] = behaviour
    return step


def chains(**by_point: list[Sample]) -> ReadyChains:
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
