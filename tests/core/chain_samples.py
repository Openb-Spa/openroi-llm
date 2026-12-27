"""Sample steps for the points of version 2, for the step loading tests."""

from collections.abc import Mapping

from openroi_llm.steps import CallView, Counters, DeploymentView, Pass

CANARY = "sk-conf-canary-chains-3c8e"


class _Guard:
    """A step for ``before_call`` and ``deployment_chosen``."""

    def __init__(self, mode: str, budget: float = 0.25) -> None:
        self.failure_mode = mode
        self.budget_seconds = budget

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        return Pass()

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> Pass:
        return Pass()


class _Meter:
    """One object for three points: ``before_call``, ``stream`` and ``call_end``."""

    failure_mode = "open"
    budget_seconds = 2

    async def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        return Pass()

    async def stream(self, call: CallView, event: dict[str, object]) -> Pass:
        return Pass()

    async def stream_end(self, call: CallView) -> Pass:
        return Pass()

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None:
        return None


class _Everywhere(_Meter):
    """A step with the methods of every point."""

    async def deployment_chosen(self, call: CallView, deployment: DeploymentView) -> Pass:
        return Pass()

    async def after_call(
        self, call: CallView, body: dict[str, object], usage: Counters | None
    ) -> Pass:
        return Pass()


class _HalfStream:
    """``stream`` without ``stream_end``."""

    failure_mode = "open"
    budget_seconds = 1.0

    async def stream(self, call: CallView, event: dict[str, object]) -> Pass:
        return Pass()


class _SyncGuard:
    failure_mode = "closed"
    budget_seconds = 1.0

    def before_call(self, call: CallView, body: dict[str, object]) -> Pass:
        return Pass()


class _ClosedEnd:
    """A ``call_end`` step that declares itself closed, which the point does not allow."""

    failure_mode = "closed"
    budget_seconds = 1.0

    async def call_end(self, call: CallView, event: Mapping[str, object]) -> None:
        return None


class _RaisingAttribute:
    failure_mode = "open"

    @property
    def budget_seconds(self) -> float:
        raise RuntimeError(CANARY)


CLOSED_GUARD = _Guard("closed")
OPEN_GUARD = _Guard("open")
NO_MODE = _Guard("sometimes")
NO_BUDGET = _Guard("open", 0)
METER = _Meter()
EVERYWHERE = _Everywhere()
HALF_STREAM = _HalfStream()
SYNC_GUARD = _SyncGuard()
CLOSED_END = _ClosedEnd()
RAISING_ATTRIBUTE = _RaisingAttribute()
Guard = _Guard
